#!/usr/bin/env python
"""
Reprise des lignes non importées par GeoNature 2.15.3 à 2.17 (GeoNature #4583) — prototype allégé.

Entre 2.15.3 et 2.17, l'insertion par lots (``IMPORT.INSERT_BATCH_SIZE``, ``bs``) couvrait les
lignes ``[0, ceil(sc / bs) * bs)`` alors que les lignes de données du fichier vont de 2 à
``sc + 1`` (``sc`` = ``t_imports.source_count``) : les lignes ``sc`` et ``sc + 1`` étaient perdues
quand ``sc % bs == 0``, la ligne ``sc + 1`` quand ``sc % bs == bs - 1``.

Principe, pour chaque import terminé dont la destination compte moins d'entités que
``statistics["import_count"]`` (calculé avant l'insertion, il inclut les entités perdues) :

1. les lignes perdues (d'après la taille de lot, ou ``--lines``) sont relues dans le fichier
   source de l'import O et chargées dans un import temporaire T, copie des paramètres de O ;
2. elles sont recontrôlées par la destination, contrôles de disponibilité des JDD levés
   (``allow_unavailable_datasets``) et entités déjà insérées par O reconnues par leur
   identifiant source (``match_existing_entities_in_imports``, ex. stations Occhab) ;
3. si les entités valides de ces lignes expliquent exactement les entités manquantes (statut
   « ok »), ``apply`` les insère via T (``import_data_to_destination``), les rattache à O avec
   la date de création des autres lignes de O, complète ``cor_import_datasets`` de O, met à jour
   ses statistiques (``recovered_line_no``) et supprime T.

T est nécessaire : ``import_data_to_destination`` agit sur *toutes* les lignes de destination de
l'import qu'on lui donne (rattachement des observateurs de la Synthèse, statistiques…), pas
seulement sur celles qu'il vient d'insérer.

Chaque import est traité dans un SAVEPOINT (annulé en ``check``, ou si l'import n'est pas « ok »),
et le tout dans une seule transaction, validée seulement par ``apply`` sans ``--dry-run``.

Usage (venv GeoNature activé, depuis ~/workspace/GeoNature) :

    python scripts/recover_lost_rows/recover_lost_rows.py check [-v]
    python scripts/recover_lost_rows/recover_lost_rows.py apply [--dry-run] [--yes]
    python scripts/recover_lost_rows/recover_lost_rows.py export-source --id-import N [--output f.csv]
    python scripts/recover_lost_rows/recover_lost_rows.py apply --id-import N --source-file corrige.csv

Voir README.md.
"""

import argparse
import copy
import logging
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import List, Optional

log = logging.getLogger("recover_lost_rows")
# Journal des contrôles de la destination (étapes « Check types… ») : affiché avec -v seulement
checks_log = logging.getLogger("recover_lost_rows.checks")

RECOVERED_LINES_STATISTIC = "recovered_line_no"
PRESENT_ERROR_CODES = {"EXISTING_UUID", "SKIP_EXISTING_UUID", "SKIP_EXISTING_ENTITY"}
CREATION_DATE_COLUMN = "meta_create_date"

OK, TO_CHECK, ERROR = "ok", "à vérifier", "en erreur"
RECOVERED, REFUSED, FAILED = "repris", "refusé", "échec"


@dataclass
class Result:
    imprt: object  # import d'origine O
    missing: int
    lines: List[int]
    status: str = TO_CHECK
    reasons: List[str] = field(default_factory=list)
    # entité -> nombre d'entités perdues (valides, absentes de la destination)
    lost: Counter = field(default_factory=Counter)
    lost_lines: List[int] = field(default_factory=list)  # lignes ayant une entité perdue
    errors: int = 0
    details: List[str] = field(default_factory=list)
    unavailable_datasets: List[str] = field(default_factory=list)
    apply_status: Optional[str] = None
    recovery_import: object = None  # import temporaire T
    source_file: Optional[bytes] = None  # fichier corrigé (--source-file), remplace celui de O


class NoOpTask:
    """Tâche celery factice attendue par ``check_transient_data`` (progression ignorée)."""

    def update_state(self, *args, **kwargs) -> None:
        pass


def valid_dataset_ids(imprt) -> List[int]:
    """JDD des lignes transitoires de l'import ayant au moins une entité valide."""
    import sqlalchemy as sa

    from geonature.utils.env import db

    destination = imprt.destination
    transient = destination.get_transient_table()
    dataset = transient.c[destination.actions.get_dataset_transient_column_name()]
    return list(
        db.session.scalars(
            sa.select(dataset)
            .where(
                transient.c.id_import == imprt.id_import,
                dataset.isnot(None),
                sa.or_(
                    *[transient.c[column] == sa.true() for column in destination.validity_columns]
                ),
            )
            .distinct()
        )
    )


def lost_lines_from_batch_size(source_count: int, batch_size: int) -> List[int]:
    remainder = source_count % batch_size
    if remainder == 0:
        lines = [source_count, source_count + 1]
    elif remainder == batch_size - 1:
        lines = [source_count + 1]
    else:
        lines = []
    return [line_no for line_no in lines if line_no >= 2]


def lines_text(lines) -> str:
    return "{" + ", ".join(map(str, sorted(lines))) + "}"


# ##################################################################################################
# Détection
# ##################################################################################################


def find_affected_imports(destination_code=None, id_import=None):
    """[(import, entités manquantes)] des imports terminés, non encore repris, avec manquants."""
    import sqlalchemy as sa
    from sqlalchemy.dialects.postgresql import JSONB

    from geonature.core.imports.models import Destination, TImports
    from geonature.core.imports.utils import count_destination_rows
    from geonature.utils.env import db

    statistics = sa.cast(TImports.statistics, JSONB)
    import_count = statistics["import_count"].astext.cast(sa.Integer)
    query = (
        sa.select(TImports, import_count)
        .where(
            TImports.date_end_import.isnot(None),
            TImports.source_count.isnot(None),
            import_count.isnot(None),
            sa.not_(statistics.has_key(RECOVERED_LINES_STATISTIC)),
        )
        .order_by(TImports.id_import)
    )
    if destination_code:
        query = query.where(TImports.destination.has(Destination.code == destination_code))
    if id_import:
        query = query.where(TImports.id_import == id_import)

    affected = []
    for imprt, count in db.session.execute(query).unique().all():
        try:
            counts = count_destination_rows(imprt.destination, [imprt.id_import])
        except sa.exc.NoSuchTableError:
            log.warning(
                "Import %s ignoré : destination %s absente", imprt.id_import, imprt.destination.code
            )
            continue
        missing = count - sum(counts[imprt.id_import].values())
        if missing > 0:
            affected.append((imprt, missing))
    return affected


def with_source_file(imprt, content: bytes):
    """L'import ``imprt`` vu par ``read_import_file``, avec ``content`` comme fichier source."""
    return SimpleNamespace(
        source_file=content,
        encoding=imprt.encoding,
        separator=imprt.separator,
        columns=imprt.columns,
    )


def load_corrected_file(imprt, path: Path, lines) -> bytes:
    """
    Contenu du fichier corrigé ``path`` de l'import O. Il doit avoir l'encodage, le séparateur et
    l'en-tête du fichier d'origine, le même nombre de lignes, et ne différer de lui que sur les
    lignes à reprendre ``lines`` (les autres lignes sont déjà importées).
    """
    import pandas as pd

    from geonature.core.imports.utils import read_import_file

    content = path.read_bytes()
    expected = f"encodage {imprt.encoding}, séparateur « {imprt.separator} »"
    try:
        header = content.decode(imprt.encoding).splitlines()[0] if content else ""
        corrected = pd.concat(list(read_import_file(with_source_file(imprt, content))))
    except (UnicodeDecodeError, pd.errors.ParserError, ValueError) as exc:
        raise ValueError(f"fichier {path} illisible ({expected}) : {exc}") from exc
    header_columns = [column.strip('"') for column in header.split(imprt.separator)]
    if header_columns != list(imprt.columns):
        raise ValueError(
            f"l'en-tête de {path} diffère de celui du fichier d'origine ({expected}) : "
            f"{imprt.separator.join(imprt.columns)}"
        )
    original = pd.concat(list(read_import_file(imprt)))
    if len(corrected) != len(original):
        raise ValueError(
            f"{path} a {len(corrected)} lignes de données au lieu de {len(original)} : "
            "ne pas ajouter ni supprimer de ligne (les numéros de ligne doivent rester les mêmes)"
        )
    kept = ~original.index.isin(lines)
    changed = original.index[kept & (original != corrected).any(axis=1)]
    if len(changed):
        raise ValueError(
            f"{path} modifie les lignes {lines_text(changed)} déjà importées : "
            f"ne corriger que les lignes {lines_text(lines)}"
        )
    return content


# Colonnes de t_imports non copiées de O vers T : identité, dates, état et résultats, fichier.
NOT_COPIED_COLUMNS = {
    "id_import",
    "id_destination",
    "date_create_import",
    "date_update_import",
    "date_end_import",
    "erroneous_rows",
    "statistics",
    "date_min_data",
    "date_max_data",
    "loaded",
    "processed",
    "source_file",
    "task_id",
}


def create_recovery_import(original):
    """Import temporaire T avec les paramètres (fichier, mappings, source_count…) de O."""
    import sqlalchemy as sa

    from geonature.core.imports.models import TImports
    from geonature.utils.env import db

    mapper = sa.inspect(TImports)
    settings = {
        mapper.get_property_by_column(column).key: copy.deepcopy(
            getattr(original, mapper.get_property_by_column(column).key)
        )
        for column in TImports.__table__.columns
        if column.key not in NOT_COPIED_COLUMNS
    }
    recovery_import = TImports(
        **settings,
        destination=original.destination,
        authors=list(original.authors),
        statistics={},
        loaded=True,
        processed=False,
    )
    db.session.add(recovery_import)
    db.session.flush()
    return recovery_import


def recheck(result: Result) -> None:
    """
    Charge les lignes perdues de O dans un import temporaire T, les contrôle, puis classe chaque
    entité de chaque ligne. À appeler dans un SAVEPOINT.
    """
    import sqlalchemy as sa

    from geonature.core.imports.checks.dataframe.core import allow_unavailable_datasets
    from geonature.core.imports.checks.sql.parent import match_existing_entities_in_imports
    from geonature.core.imports.models import ImportUserError, ImportUserErrorType
    from geonature.core.imports.utils import (
        get_destination_entities,
        insert_import_data_in_transient_table,
        read_import_file,
    )
    from geonature.utils.env import db

    imprt = result.imprt
    destination = imprt.destination
    transient = destination.get_transient_table()

    source = imprt if result.source_file is None else with_source_file(imprt, result.source_file)
    chunks = [chunk[chunk.index.isin(result.lines)] for chunk in read_import_file(source)]
    chunks = [chunk for chunk in chunks if not chunk.empty]
    db.session.expire(imprt, ["source_file"])  # ne pas garder le fichier en mémoire
    absent = set(result.lines) - {int(n) for chunk in chunks for n in chunk.index}
    if absent:
        result.reasons.append(f"lignes {lines_text(absent)} absentes du fichier source")

    def errors_of_import(id_import):
        return db.session.execute(
            sa.select(ImportUserError, ImportUserErrorType)
            .join(ImportUserErrorType, ImportUserErrorType.pk == ImportUserError.id_type)
            .where(ImportUserError.id_import == id_import)
        ).all()

    recovery_import = result.recovery_import = create_recovery_import(imprt)
    insert_import_data_in_transient_table(recovery_import, chunks=chunks)
    with allow_unavailable_datasets(), match_existing_entities_in_imports([imprt.id_import]):
        destination.actions.check_transient_data(NoOpTask(), checks_log, recovery_import)
    original_errors = errors_of_import(imprt.id_import)
    new_errors = errors_of_import(recovery_import.id_import)

    def errors_of(errors, line_no, entity, level=None):
        return [
            (error, error_type)
            for error, error_type in errors
            if line_no in (error.rows or [])
            and error.id_entity in (None, entity.id_entity)
            and (level is None or error_type.level == level)
        ]

    entities = get_destination_entities(destination)
    rows = db.session.execute(
        sa.select(transient.c.line_no, *[transient.c[e.validity_column] for e in entities])
        .where(transient.c.id_import == recovery_import.id_import)
        .order_by(transient.c.line_no)
    ).all()
    for row in rows:
        line_no, validities = row[0], row[1:]
        statuses = []
        for entity, validity in zip(entities, validities):
            errors = errors_of(new_errors, line_no, entity)
            if {error_type.name for _, error_type in errors} & PRESENT_ERROR_CODES:
                status = "déjà présente"
            elif errors_of(original_errors, line_no, entity, level="ERROR"):
                # Invalide à l'import d'origine : jamais comptée dans import_count.
                status = "en erreur à l'import d'origine (ignorée)"
                db.session.execute(
                    sa.update(transient)
                    .where(
                        transient.c.id_import == recovery_import.id_import,
                        transient.c.line_no == line_no,
                    )
                    .values({entity.validity_column: None})
                )
            elif validity is True:
                status = "perdue"
                result.lost[entity.code] += 1
                if line_no not in result.lost_lines:
                    result.lost_lines.append(line_no)
            elif validity is None:
                status = "vide"
            else:
                status = "en erreur"
                result.errors += 1
                status += (
                    " ("
                    + ", ".join(
                        f"{error_type.name}" + (f" [{error.column}]" if error.column else "")
                        for error, error_type in errors
                        if error_type.level == "ERROR"
                    )
                    + ")"
                )
            statuses.append(f"{entity.code} {status}")
        result.details.append(f"ligne {line_no} : " + ", ".join(statuses))


def decide(result: Result) -> None:
    lost = sum(result.lost.values())
    if not result.lines:
        result.reasons.append(
            "aucune ligne perdue attendue d'après la taille de lot "
            "(indiquer les lignes avec --id-import et --lines)"
        )
    elif lost == result.missing:
        result.status = OK
        result.reasons.append(
            f"les {lost} entité(s) perdue(s) des lignes {lines_text(result.lines)} expliquent "
            "les entités manquantes"
        )
    elif lost < result.missing <= lost + result.errors:
        result.status = ERROR
        result.reasons.append(
            f"{lost} entité(s) perdue(s) et {result.errors} en erreur sur les lignes "
            f"{lines_text(result.lines)} : corriger les données en erreur dans le fichier "
            f"source (export-source --id-import {result.imprt.id_import}), seulement sur ces "
            "lignes, puis relancer avec --id-import "
            f"{result.imprt.id_import} --source-file <fichier corrigé>"
        )
    else:
        result.reasons.append(
            f"{lost} entité(s) perdue(s) et {result.errors} en erreur sur les lignes "
            f"{lines_text(result.lines)} pour {result.missing} manquante(s) (données "
            "supprimées après l'import, taille de lot différente ?)"
        )
        if lost > result.missing:
            result.reasons.append(
                "plus d'entités perdues que de manquantes : une ligne perdue répète peut-être une "
                "entité déjà importée (site, visite, station…) que rien ne permet de reconnaître. "
                "Si le fichier source (export-source --id-import "
                f"{result.imprt.id_import}) a une colonne UUID mappée pour cette entité, y "
                "renseigner l'UUID de l'entité existante sur la ligne perdue et relancer avec "
                f"--id-import {result.imprt.id_import} --source-file <fichier corrigé> ; sinon, "
                "reprendre ces données à la main"
            )


def unavailable_datasets(recovery_import) -> List[str]:
    """JDD des lignes valides rechargées qui sont inactifs ou dont le CA est fermé."""
    import sqlalchemy as sa

    from geonature.core.gn_meta.models import TAcquisitionFramework, TDatasets
    from geonature.utils.env import db

    rows = db.session.execute(
        sa.select(TDatasets, TAcquisitionFramework)
        .join(TAcquisitionFramework, TDatasets.acquisition_framework)
        .where(TDatasets.id_dataset.in_(valid_dataset_ids(recovery_import)))
    ).all()
    return [
        f"JDD {dataset.id_dataset} « {dataset.dataset_name} »"
        + ("" if dataset.active else " inactif")
        + ("" if af.opened else f", CA « {af.acquisition_framework_name} » fermé")
        for dataset, af in rows
        if not dataset.active or not af.opened
    ]


# ##################################################################################################
# Reprise
# ##################################################################################################


def recover(result: Result) -> None:
    """Insère les lignes contrôlées de T et les rattache à O (dans le SAVEPOINT de l'import)."""
    import sqlalchemy as sa

    from geonature.core.imports.models import CorImportDataset, TImports
    from geonature.core.imports.utils import count_destination_rows, get_destination_entities
    from geonature.utils.env import db

    imprt, recovery_import = result.imprt, result.recovery_import
    destination = imprt.destination
    tables = [entity.get_destination_table() for entity in get_destination_entities(destination)]

    for _ in destination.actions.import_data_to_destination(recovery_import):
        pass
    inserted = count_destination_rows(destination, [recovery_import.id_import])
    inserted = +Counter(inserted[recovery_import.id_import])
    if inserted != +result.lost:
        raise RuntimeError(f"entités insérées {dict(inserted)} ≠ perdues {dict(+result.lost)}")

    # Rattachement à O, avec la date de création des autres lignes de O (le trigger d'insertion
    # l'a mise à now()) ; à défaut (toutes perdues), la date de fin de l'import.
    dated_tables = [table for table in tables if CREATION_DATE_COLUMN in table.c]
    dates = [
        db.session.scalar(
            sa.select(sa.func.min(table.c[CREATION_DATE_COLUMN])).where(
                table.c.id_import == imprt.id_import
            )
        )
        for table in dated_tables
    ]
    creation_date = min([date for date in dates if date], default=imprt.date_end_import)
    for table in tables:
        values = {"id_import": imprt.id_import}
        if table in dated_tables:
            values[CREATION_DATE_COLUMN] = creation_date
        db.session.execute(
            sa.update(table).where(table.c.id_import == recovery_import.id_import).values(values)
        )

    known = set(
        db.session.scalars(
            sa.select(CorImportDataset.id_dataset).where(
                CorImportDataset.id_import == imprt.id_import
            )
        )
    )
    new_datasets = [
        id_dataset for id_dataset in valid_dataset_ids(recovery_import) if id_dataset not in known
    ]
    if new_datasets:
        db.session.execute(
            sa.insert(CorImportDataset),
            [{"id_import": imprt.id_import, "id_dataset": i} for i in new_datasets],
        )

    # Suppression de T : erreurs, table transitoire, JDD et auteurs partent en cascade. Plus
    # aucune ligne de destination ne doit le référencer (synthese.id_import est ON DELETE SET NULL).
    if any(
        count_destination_rows(destination, [recovery_import.id_import])[
            recovery_import.id_import
        ].values()
    ):
        raise RuntimeError(f"l'import temporaire {recovery_import.id_import} est encore référencé")
    db.session.expunge(recovery_import)
    db.session.execute(sa.delete(TImports).where(TImports.id_import == recovery_import.id_import))

    # import_count comptait déjà les entités perdues : seules les statistiques calculées depuis
    # la destination sont mises à jour.
    statistics = copy.deepcopy(dict(imprt.statistics or {}))
    statistics.update(destination.actions.compute_statistics(imprt))
    statistics[RECOVERED_LINES_STATISTIC] = sorted(result.lost_lines)
    table = TImports.__table__
    # valeur explicite : pas de onupdate sur date_update_import
    values = dict(statistics=statistics, date_update_import=table.c.date_update_import)
    if result.source_file is not None:
        values["source_file"] = result.source_file  # O garde le fichier des données importées
    db.session.execute(sa.update(table).where(table.c.id_import == imprt.id_import).values(values))
    db.session.expire(imprt, ["statistics", "date_update_import", "source_file"])
    result.details.append(
        f"inséré : {dict(inserted)}, date de création {creation_date}"
        + (f", JDD ajoutés à l'import : {new_datasets}" if new_datasets else "")
        + (
            ", fichier source de l'import remplacé par le fichier corrigé"
            if result.source_file
            else ""
        )
    )


# ##################################################################################################
# Commande
# ##################################################################################################


def confirm(question: str, yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        return False
    return input(f"{question} [o/N] ").strip().lower() in ("o", "oui", "y", "yes")


def process(imprt, missing, args) -> Result:
    from geonature.utils.env import db

    lines = args.lines or lost_lines_from_batch_size(imprt.source_count, args.batch_size)
    result = Result(imprt=imprt, missing=missing, lines=sorted(lines))
    savepoint = db.session.begin_nested()
    try:
        if lines and args.source_file:
            result.source_file = load_corrected_file(imprt, args.source_file, result.lines)
        if lines:
            recheck(result)
            result.unavailable_datasets = unavailable_datasets(result.recovery_import)
        decide(result)
        if args.command == "apply":
            if result.status != OK:
                result.apply_status = REFUSED
            elif result.unavailable_datasets and not confirm(
                f"Import {imprt.id_import} : reprendre des lignes de "
                + " ; ".join(result.unavailable_datasets)
                + " ?",
                args.yes,
            ):
                result.apply_status = REFUSED
                result.reasons.append("JDD indisponibles non confirmés")
            else:
                recover(result)
                result.apply_status = RECOVERED
                savepoint.commit()
                return result
    except Exception as exc:
        log.debug("Import %s", imprt.id_import, exc_info=True)
        result.reasons.append(f"{type(exc).__name__} : {exc}")
        result.apply_status = FAILED
    if savepoint.is_active:
        savepoint.rollback()
    return result


def report(result: Result, verbose: bool) -> None:
    imprt = result.imprt
    status = result.status if result.apply_status != FAILED else FAILED
    if result.apply_status and result.apply_status != FAILED:
        status = f"{status} → {result.apply_status}"
    print(
        f"Import {imprt.id_import} ({imprt.destination.code}, {imprt.full_file_name}, "
        f"{imprt.source_count} lignes) : {status} — {result.missing} entité(s) manquante(s), "
        f"lignes {lines_text(result.lines)}"
    )
    for reason in result.reasons:
        print(f"    {reason}")
    if result.unavailable_datasets:
        print("    JDD indisponibles : " + " ; ".join(result.unavailable_datasets))
    if verbose or result.status != OK or result.apply_status in (REFUSED, FAILED):
        for detail in result.details:
            print(f"      {detail}")


def run(args) -> int:
    from geonature.utils.env import db

    results = []
    try:
        for imprt, missing in find_affected_imports(args.destination, args.id_import):
            result = process(imprt, missing, args)
            report(result, args.verbose)
            results.append(result)
    except BaseException:
        db.session.rollback()
        raise
    if args.command == "apply" and not args.dry_run:
        db.session.commit()
    else:
        db.session.rollback()

    print()
    if not results:
        print("Aucun import avec des entités manquantes.")
    counts = Counter(r.apply_status or r.status for r in results)
    print("Bilan : " + ", ".join(f"{n} {status}" for status, n in counts.items()))
    if args.command == "apply":
        print("Transaction annulée (--dry-run)." if args.dry_run else "Transaction validée.")
    return 1 if counts[FAILED] else 0


def export_source(args) -> int:
    """Écrit le fichier source enregistré de l'import ``--id-import`` (``export-source``)."""
    from geonature.core.imports.models import TImports
    from geonature.utils.env import db

    imprt = db.session.get(TImports, args.id_import)
    if imprt is None or imprt.source_file is None:
        print(f"Import {args.id_import} introuvable ou sans fichier source.", file=sys.stderr)
        return 1
    output = args.output or Path(f"import_{imprt.id_import}_{Path(imprt.full_file_name).name}")
    if output.exists():
        print(f"{output} existe déjà : choisir un autre fichier avec --output.", file=sys.stderr)
        return 1
    output.write_bytes(imprt.source_file)
    lines = lost_lines_from_batch_size(imprt.source_count or 0, args.batch_size)
    print(
        f"Fichier source de l'import {imprt.id_import} écrit dans {output} (encodage "
        f"{imprt.encoding}, séparateur « {imprt.separator} », {imprt.source_count} lignes de "
        f"données, en-tête en ligne 1)."
    )
    if lines:
        print(
            f"Lignes perdues attendues pour une taille de lot de {args.batch_size} : "
            f"{lines_text(lines)}."
        )
    print(
        "Corriger seulement les lignes signalées par check, sans changer l'encodage, le "
        "séparateur ni l'en-tête et sans ajouter ni supprimer de ligne, puis relancer check et "
        f"apply avec --id-import {imprt.id_import} --source-file {output}"
    )
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "command",
        choices=["check", "apply", "export-source"],
        help="check : analyser ; apply : reprendre ; export-source : écrire le fichier source "
        "enregistré d'un import (avec --id-import), pour le corriger",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        help="taille de lot à l'époque de l'import (défaut : " "IMPORT.INSERT_BATCH_SIZE actuel)",
    )
    parser.add_argument("--destination", help="code de destination (synthese, occhab…)")
    parser.add_argument("--id-import", type=int)
    parser.add_argument(
        "--lines",
        type=lambda s: [int(n) for n in s.split(",")],
        help="lignes à reprendre (ex. 41,42), avec --id-import",
    )
    parser.add_argument(
        "--source-file",
        type=Path,
        help="fichier source corrigé de l'import (avec --id-import) : copie du fichier d'origine "
        "où seules les lignes perdues en erreur ont été corrigées ; il remplace le fichier "
        "enregistré une fois la reprise faite",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="export-source : fichier à écrire (défaut : import_<id>_<nom du fichier>)",
    )
    parser.add_argument("--dry-run", action="store_true", help="apply : tout annuler à la fin")
    parser.add_argument(
        "--yes", action="store_true", help="apply : confirmer les JDD inactifs / CA fermés"
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "export-source" and not args.id_import:
        parser.error("export-source demande --id-import")
    if args.lines and not args.id_import:
        parser.error("--lines demande --id-import")
    if args.source_file and not args.id_import:
        parser.error("--source-file demande --id-import")
    if args.source_file and not args.source_file.is_file():
        parser.error(f"--source-file : fichier {args.source_file} introuvable")
    if args.batch_size is not None and args.batch_size < 1:
        parser.error("--batch-size doit être positif")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    log.setLevel(logging.DEBUG if args.verbose else logging.WARNING)
    from geonature.app import create_app

    app = create_app()
    with app.app_context():
        if args.batch_size is None:
            args.batch_size = app.config["IMPORT"]["INSERT_BATCH_SIZE"]
        if args.command == "export-source":
            return export_source(args)
        return run(args)


if __name__ == "__main__":
    sys.exit(main())
