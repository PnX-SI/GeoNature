"""
Imports « fake » touchés par le bug #4583, utilisés par les tests du script
(``test_recover_lost_rows.py``).

Le bug est reproduit fidèlement : la formule de lots de l'insertion (``get_line_no_batches``) est
remplacée par celle de 2.15.3 à 2.17 (``InsertBatches.buggy``) le temps de l'import, qui passe
par les vraies routes de l'import (upload, décodage, contrôles, insertion). L'import perd donc
vraiment sa ou ses dernières lignes, avec un ``statistics["import_count"]`` calculé normalement.

Prérequis : un contexte de requête Flask, les tâches Celery exécutées en synchrone, une session
``TestSession`` (les ``commit`` des routes ne font qu'un flush), et pytest installé (utilitaires
de test de GeoNature). Rien ici ne dépend de la commande ``recover-lost-rows`` de la branche.
"""

import copy
import csv
import io
from dataclasses import dataclass, field
from math import ceil
from pathlib import Path
from typing import Callable, Dict, List, Optional
from uuid import uuid4

from recover_lost_rows import lost_lines_from_batch_size

TAG = "[recovery-test]"
FILE_PREFIX = "recovery_test_"
DEFAULT_BATCH_SIZE = 5


class ScriptError(Exception):
    """Erreur à afficher telle quelle (en français) à l'utilisateur."""


# ##################################################################################################
# Contenu des fichiers
# ##################################################################################################

# Ligne valide de tests/imports/files/synthese/few_lines.csv (colonnes du mapping « Synthese
# GeoNature »), avec une preuve existante cohérente avec la preuve non numérique donnée
# (cf. ``few_lines_override``). UUID, identifiants et commentaires sont remplacés ligne par ligne.
SYNTHESE_TEMPLATE = {
    "date_debut": "2017-01-01",
    "date_fin": "2017-01-01",
    "heure_debut": "12:05:02",
    "heure_fin": "12:05:02",
    "cd_nom": "60612",
    "cd_ref": "60612",
    "nom_valide": "Lynx lynx (Linnaeus, 1758)",
    "nom_vernaculaire": "",
    "nom_cite": "Lynx Boréal",
    "regne": "Animalia",
    "group1_inpn": "Chordés",
    "group2_inpn": "Mammifères",
    "classe": "Mammalia",
    "ordre": "Carnivora",
    "famille": "Felidae",
    "rang_taxo": "ES",
    "nombre_min": "1",
    "nombre_max": "1",
    "alti_min": "1500",
    "alti_max": "1565",
    "prof_min": "",
    "prof_max": "",
    "observateurs": "Administrateur test",
    "determinateur": "Gil",
    "communes": "Vallouise-Pelvoux",
    "geometrie_wkt_4326": "POINT(6.5 44.85)",
    "x_centroid_4326": "6.5",
    "y_centroid_4326": "44.85",
    "nom_lieu": "",
    "comment_releve": "",
    "comment_occurrence": "",
    "validateur": "",
    "niveau_validation": "En attente de validation",
    "date_validation": "",
    "comment_validation": "",
    "preuve_numerique_url": "",
    "preuve_non_numerique": "Poil",
    "cd_habref": "",
    "cd_habitat": "",
    "nom_habitat": "",
    "precision_geographique": "10",
    "nature_objet_geo": "Inventoriel",
    "type_regroupement": "OBS",
    "methode_regroupement": "",
    "technique_observation": "Galerie/terrier",
    "biologique_statut": "Non renseigné",
    "etat_biologique": "Non renseigné",
    "biogeographique_statut": "Non renseigné",
    "naturalite": "Sauvage",
    "preuve_existante": "Oui",
    "niveau_precision_diffusion": "Précise",
    "stade_vie": "Adulte",
    "sexe": "Femelle",
    "objet_denombrement": "Individu",
    "type_denombrement": "Compté",
    "niveau_sensibilite": "Non sensible - Diffusion précise",
    "statut_observation": "Présent",
    "floutage_dee": "Non",
    "statut_source": "Terrain",
    "type_info_geo": "Géoréférencement",
    "methode_determination": "Autre méthode de détermination",
    "comportement": "",
    "reference_biblio": "",
    "id_synthese": "",
    "id_origine": "",
    "uuid_perm_sinp": "",
    "uuid_perm_grp_sinp": "",
    "date_creation": "2021-01-11 14:20:46.492497",
    "date_modification": "2021-01-11 14:20:46.492497",
}

# Effectifs : valides, ou en erreur (min > max, COUNT_MIN_SUP_COUNT_MAX, niveau ERROR)
VALID_COUNTS = {"nombre_min": "1", "nombre_max": "1"}
ERRONEOUS_COUNTS = {"nombre_min": "20", "nombre_max": "5"}
# Remplacement dans le fichier source de l'import (``edit_source_line``) rendant une ligne
# valide (effectifs VALID_COUNTS) erronée : rang_taxo;nombre_min;nombre_max;alti_min
VALID_COUNTS_BYTES = b";ES;1;1;1500;"
ERRONEOUS_COUNTS_BYTES = b";ES;20;5;1500;"

# Colonnes de tests/imports/files/occhab/recovery*.csv (noms des champs Occhab)
OCCHAB_COLUMNS = [
    "objectif",
    "id_station_source",
    "unique_id_sinp_station",
    "unique_dataset_id",
    "date_min",
    "date_max",
    "observers",
    "WKT",
    "id_nomenclature_geographic_object",
    "unique_id_sinp_habitat",
    "nom_cite",
    "cd_hab",
]
OCCHAB_COORD = "POINT(3.634 44.399)"
# Observateurs des fichiers (Synthèse, Occhab)
OBSERVERS = ("Administrateur test", "import user")


def synthese_row(scenario: str, line_no: int, uuid: bool = True, erroneous: bool = False) -> dict:
    """Une observation (ligne ``line_no`` du fichier), avec UUID neuf sauf ``uuid=False``."""
    row = dict(SYNTHESE_TEMPLATE)
    row.update(ERRONEOUS_COUNTS if erroneous else VALID_COUNTS)
    row.update(
        id_synthese=str(line_no - 1),
        id_origine=str(line_no - 1),
        comment_releve=f"{TAG} {scenario}",
        comment_occurrence=f"{TAG} {scenario} ligne {line_no}"
        + (" (effectif min > max)" if erroneous else ""),
        uuid_perm_sinp=str(uuid4()) if uuid else "",
        uuid_perm_grp_sinp=str(uuid4()) if uuid else "",
    )
    return row


def occhab_row(
    objective: str,
    station: str,
    dataset_uuid: str,
    habitat_uuid: bool = False,
    habitat_only: bool = False,
    nom_cite: str = "prairie",
) -> dict:
    """Une station + habitat, ou un habitat seul dans une station définie sur une autre ligne."""
    row = dict.fromkeys(OCCHAB_COLUMNS, "")
    row.update(
        objectif=f"{TAG} {objective}",
        id_station_source=station,
        unique_id_sinp_habitat=str(uuid4()) if habitat_uuid else "",
        nom_cite=nom_cite,
        cd_hab="24",
    )
    if not habitat_only:
        row.update(
            unique_dataset_id=dataset_uuid,
            date_min="17/11/2023",
            date_max="17/11/2023",
            observers="import user",
            WKT=OCCHAB_COORD,
            id_nomenclature_geographic_object="St",
        )
    return row


def write_csv(path: Path, columns: List[str], rows: List[dict]) -> None:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=columns, delimiter=";", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    path.write_bytes(buffer.getvalue().encode("utf-8"))


# ##################################################################################################
# Scénarios
# ##################################################################################################


@dataclass
class Scenario:
    code: str
    destination: str
    description: str
    expected: str
    # nombre de lignes de données (source_count), selon la taille de lot
    source_count: Callable[[int], int]
    # lignes du fichier : (bs, sc, jeu de données) -> liste de dict
    rows: Callable[[int, int, object], List[dict]]
    dataset: str = "principal"
    # action après l'import (avec la taille de lot) : rendre une ligne erronée, désactiver le JDD…
    after_import: Optional[Callable] = None
    columns: List[str] = field(default_factory=lambda: list(SYNTHESE_TEMPLATE))

    @property
    def file_name(self) -> str:
        return f"{FILE_PREFIX}{self.code}.csv"


def _synthese_rows(code, uuid=True, erroneous_lines=()):
    def rows(bs, sc, dataset):
        return [
            synthese_row(code, line_no, uuid=uuid, erroneous=line_no in erroneous_lines)
            for line_no in range(2, sc + 2)
        ]

    return rows


def _one_lost_line(bs):  # sc % bs == bs - 1 : ligne sc + 1 perdue
    return 2 * bs - 1


def _two_lost_lines(bs):  # sc % bs == 0 : lignes sc et sc + 1 perdues
    return 2 * bs


def _no_lost_line(bs):  # sc % bs == 1 (bs >= 3) : rien de perdu
    return 2 * bs + 1


def _occhab_new_station_rows(bs, sc, dataset):
    uuid = str(dataset.unique_dataset_id)
    rows = [occhab_row(f"Station {i} + habitat", f"Station {i}", uuid) for i in range(1, sc)]
    rows.append(
        occhab_row(
            "Station C, définie seulement sur la dernière ligne (perdue), + habitat",
            "Station C",
            uuid,
            nom_cite="pelouse",
        )
    )
    return rows


def _occhab_existing_station_rows(habitat_only):
    """
    Station B (+ habitat) sur la ligne 2, puis des stations de remplissage ; la dernière ligne
    (perdue) ajoute un habitat (avec UUID) à la station B, en la répétant (identique, la station
    est alors trouvée dans la destination : SKIP_EXISTING_ENTITY) ou seul (``habitat_only``,
    station vide sur la ligne).
    """

    def rows(bs, sc, dataset):
        uuid = str(dataset.unique_dataset_id)
        rows = [occhab_row("Station B + habitat", "Station B", uuid, habitat_uuid=True)]
        rows += [
            occhab_row(f"Station {i} + habitat", f"Station {i}", uuid, habitat_uuid=True)
            for i in range(1, sc - 1)
        ]
        objective = (
            "Habitat seul dans la station B, déjà importée"
            if habitat_only
            else "Station B répétée, déjà importée, + nouvel habitat"
        )
        rows.append(
            occhab_row(
                f"{objective} (dernière ligne, perdue)",
                "Station B",
                uuid,
                habitat_uuid=True,
                habitat_only=habitat_only,
                nom_cite="pelouse",
            )
        )
        return rows

    return rows


def _make_last_line_erroneous(imprt, bs, datasets, edit_source_line):
    """La ligne perdue (sc + 1), valide à l'import, est désormais en erreur (min > max)."""
    edit_source_line(imprt, imprt.source_count + 1, VALID_COUNTS_BYTES, ERRONEOUS_COUNTS_BYTES)


def _scenario_07_rows(bs, sc, dataset):
    """La ligne sc, non insérée, était déjà en erreur à l'import (effectif min > max)."""
    return _synthese_rows("07_erreur_a_l_import", erroneous_lines={sc})(bs, sc, dataset)


def _deactivate_dataset(imprt, bs, datasets, edit_source_line):
    datasets["inactif"].active = False


def _close_acquisition_framework(imprt, bs, datasets, edit_source_line):
    datasets["ca-ferme"].acquisition_framework.opened = False


SCENARIOS = [
    Scenario(
        "01_uuid_ok",
        "synthese",
        "1 ligne perdue (sc+1), identifiée par son UUID",
        "ok : ligne sc+1 reprise",
        _one_lost_line,
        _synthese_rows("01_uuid_ok"),
    ),
    Scenario(
        "02_sans_uuid",
        "synthese",
        "1 ligne perdue (sc+1), fichier sans UUID : détectable seulement par comptage",
        "ok : ligne sc+1 reprise (comptes seuls, sans UUID)",
        _one_lost_line,
        _synthese_rows("02_sans_uuid", uuid=False),
    ),
    Scenario(
        "03_deux_lignes",
        "synthese",
        "2 lignes perdues (sc et sc+1, sc multiple de la taille de lot), avec UUID",
        "ok : lignes sc et sc+1 reprises",
        _two_lost_lines,
        _synthese_rows("03_deux_lignes"),
    ),
    Scenario(
        "04_devenue_erronee",
        "synthese",
        "1 ligne perdue (sc+1), valide à l'import, rendue erronée après coup (effectif "
        "min > max dans t_imports.source_file)",
        "en erreur : ligne sc+1 refusée",
        _one_lost_line,
        _synthese_rows("04_devenue_erronee"),
        after_import=_make_last_line_erroneous,
    ),
    Scenario(
        "05_jdd_inactif",
        "synthese",
        "1 ligne perdue (sc+1), JDD désactivé après l'import",
        "ok + confirmation (JDD inactif)",
        _one_lost_line,
        _synthese_rows("05_jdd_inactif"),
        dataset="inactif",
        after_import=_deactivate_dataset,
    ),
    Scenario(
        "06_ca_ferme",
        "synthese",
        "1 ligne perdue (sc+1), cadre d'acquisition fermé après l'import",
        "ok + confirmation (CA fermé)",
        _one_lost_line,
        _synthese_rows("06_ca_ferme"),
        dataset="ca-ferme",
        after_import=_close_acquisition_framework,
    ),
    Scenario(
        "07_erreur_a_l_import",
        "synthese",
        "lignes sc et sc+1 non insérées, mais sc était déjà en erreur à l'import (min > max)",
        "ok : sc+1 reprise, sc ignorée (en erreur à l'import)",
        _two_lost_lines,
        _scenario_07_rows,
    ),
    Scenario(
        "08_complet_temoin",
        "synthese",
        "import complet (sc % taille de lot ni 0 ni taille - 1) : témoin",
        "non listé (rien à reprendre)",
        _no_lost_line,
        _synthese_rows("08_complet_temoin"),
    ),
    Scenario(
        "09_occhab_nouvelle_station",
        "occhab",
        "habitat perdu sur sa station C, nouvelle, définie seulement sur la ligne perdue",
        "ok : station et habitat de sc+1 repris",
        _one_lost_line,
        _occhab_new_station_rows,
        dataset="occhab",
        columns=OCCHAB_COLUMNS,
    ),
    Scenario(
        "10_occhab_station_existante",
        "occhab",
        "habitat (avec UUID) perdu sur la station B, déjà importée et répétée sur la ligne "
        "perdue (SKIP_EXISTING_ENTITY)",
        "ok : habitat de sc+1 repris (station déjà présente)",
        _one_lost_line,
        _occhab_existing_station_rows(habitat_only=False),
        dataset="occhab",
        columns=OCCHAB_COLUMNS,
    ),
    Scenario(
        "11_occhab_habitat_seul",
        "occhab",
        "habitat seul (avec UUID) perdu, rattaché par id_station_source à la station B déjà "
        "importée",
        "ok : habitat de sc+1 repris (station vide sur la ligne)",
        _one_lost_line,
        _occhab_existing_station_rows(habitat_only=True),
        dataset="occhab",
        columns=OCCHAB_COLUMNS,
    ),
]

# Jeux de données créés : code -> (module, libellé)
DATASETS = {
    "principal": ("SYNTHESE", "Synthèse"),
    "inactif": ("SYNTHESE", "Synthèse, désactivé après l'import"),
    "ca-ferme": ("SYNTHESE", "Synthèse, CA fermé après l'import"),
    "occhab": ("OCCHAB", "Occhab"),
}


# ##################################################################################################
# Reproduction du bug
# ##################################################################################################


def buggy_get_line_no_batches(imprt, batch_size):
    """Lots d'insertion de GeoNature 2.15.3 à 2.17, qui laissent de côté la ou les dernières
    lignes."""
    batch_count = ceil(imprt.source_count / batch_size)
    return [(batch * batch_size, (batch + 1) * batch_size) for batch in range(batch_count)]


class InsertBatches:
    """
    Bascule les lots d'insertion des destinations entre ceux, buggés, de 2.15.3 à 2.17
    (``buggy``) et ceux d'aujourd'hui (``restore``), via ``monkeypatch``.
    """

    def __init__(self, monkeypatch):
        from flask import current_app

        self.monkeypatch = monkeypatch
        self.config = current_app.config["IMPORT"]
        self.current_batch_size = self.config["INSERT_BATCH_SIZE"]

    def _set(self, batch_size, batches):
        self.monkeypatch.setitem(self.config, "INSERT_BATCH_SIZE", batch_size)
        from geonature.core.gn_synthese.imports import actions as synthese_actions

        self.monkeypatch.setattr(synthese_actions, "get_line_no_batches", batches)
        try:
            from gn_module_occhab.imports import actions as occhab_actions
        except ImportError:
            pass
        else:
            self.monkeypatch.setattr(occhab_actions, "get_line_no_batches", batches)

    def buggy(self, batch_size):
        self._set(batch_size, buggy_get_line_no_batches)

    def restore(self):
        from geonature.core.imports.utils import get_line_no_batches

        self._set(self.current_batch_size, get_line_no_batches)


def destination_count(imprt) -> int:
    """Nombre de lignes de l'import dans sa destination (toutes entités)."""
    import sqlalchemy as sa

    from geonature.utils.env import db

    return sum(
        db.session.scalar(
            sa.select(sa.func.count())
            .select_from(table)
            .where(table.c.id_import == imprt.id_import)
        )
        for table in (entity.get_destination_table() for entity in imprt.destination.entities)
    )


def edit_source_line(imprt, line_no, before: bytes, after: bytes):
    """Remplace ``before`` par ``after`` (une seule fois) dans la ligne ``line_no`` du fichier
    source de l'import (l'en-tête est la ligne 1)."""
    from geonature.utils.env import db

    lines = imprt.source_file.split(b"\n")
    assert lines[line_no - 1].count(before) == 1, (before, lines[line_no - 1])
    lines[line_no - 1] = lines[line_no - 1].replace(before, after)
    with db.session.begin_nested():
        imprt.source_file = b"\n".join(lines)


def get_destination(code: str):
    import sqlalchemy as sa

    from geonature.core.imports.models import Destination
    from geonature.utils.env import db

    return db.session.scalar(sa.select(Destination).filter_by(code=code))


def synthese_mappings(dataset):
    """Mappings « Synthese GeoNature » et « Nomenclatures SINP (labels) », données dans
    ``dataset``."""
    import sqlalchemy as sa

    from geonature.core.imports.models import ContentMapping, FieldMapping
    from geonature.utils.env import db

    fieldmapping = copy.deepcopy(
        db.session.execute(sa.select(FieldMapping).filter_by(label="Synthese GeoNature"))
        .unique()
        .scalar_one()
        .values
    )
    fieldmapping["unique_dataset_id"] = {"constant_value": str(dataset.unique_dataset_id)}
    contentmapping = copy.deepcopy(
        db.session.scalars(sa.select(ContentMapping).filter_by(label="Nomenclatures SINP (labels)"))
        .unique()
        .one()
        .values
    )
    return fieldmapping, contentmapping


def occhab_mappings(destination):
    """
    Mappings d'un import Occhab des fichiers des scénarios : chaque champ affiché lu dans la
    colonne de même nom, UUID non générés, nomenclatures par code ou mnémonique.
    """
    import sqlalchemy as sa
    from pypnnomenclature.models import BibNomenclaturesTypes
    from sqlalchemy.orm import joinedload

    from geonature.core.imports.models import BibFields
    from geonature.utils.env import db

    fields = (
        db.session.scalars(
            sa.select(BibFields)
            .filter_by(destination=destination, display=True)
            .options(
                joinedload(BibFields.nomenclature_type).joinedload(
                    BibNomenclaturesTypes.nomenclatures
                )
            )
        )
        .unique()
        .all()
    )
    fieldmapping = {
        f.name_field: (
            {"constant_value": False}
            if f.autogenerated
            else {"column_src": [f.name_field] if f.multi else f.name_field}
        )
        for f in fields
    }
    contentmapping = {
        f.nomenclature_type.mnemonique: {
            **{n.mnemonique: n.cd_nomenclature for n in f.nomenclature_type.nomenclatures},
            **{n.cd_nomenclature: n.cd_nomenclature for n in f.nomenclature_type.nomenclatures},
        }
        for f in fields
        if f.nomenclature_type is not None
    }
    return fieldmapping, contentmapping


def run_import(
    client, user, destination_code, file_path, fieldmapping, contentmapping, observermapping=None
):
    """Import complet d'un fichier par les routes (upload, décodage, mappings, chargement,
    contrôles, insertion), avec les lots d'insertion en vigueur (voir ``InsertBatches``)."""
    from flask import url_for
    from werkzeug.datastructures import Headers

    from geonature.core.imports.models import TImports
    from geonature.core.imports.utils import insert_import_data_in_transient_table
    from geonature.tests.utils import set_logged_user, unset_logged_user
    from geonature.utils.env import db

    def check(response, what):
        if response.status_code != 200:
            raise ScriptError(f"{what} : HTTP {response.status_code} : {response.get_data(True)}")

    set_logged_user(client, user)
    with open(file_path, "rb") as file_:
        response = client.post(
            url_for("import.upload_file", destination=destination_code),
            data={"file": (file_, Path(file_path).name)},
            headers=Headers({"Content-Type": "multipart/form-data"}),
        )
    check(response, "upload")
    imprt = db.session.get(TImports, response.get_json()["id_import"])
    response = client.post(
        url_for("import.decode_file", destination=destination_code, import_id=imprt.id_import),
        data={"encoding": "utf-8", "format": "csv", "srid": 4326, "separator": ";"},
    )
    check(response, "décodage")
    db.session.refresh(imprt)
    with db.session.begin_nested():
        imprt.fieldmapping = fieldmapping
        imprt.source_count = insert_import_data_in_transient_table(imprt)
        imprt.loaded = True
    with db.session.begin_nested():
        imprt.contentmapping = contentmapping
        imprt.observermapping = observermapping
    db.session.refresh(imprt)
    for endpoint in ("import.prepare_import", "import.import_valid_data"):
        response = client.post(
            url_for(endpoint, destination=destination_code, import_id=imprt.id_import)
        )
        check(response, endpoint)
        db.session.refresh(imprt)
    unset_logged_user(client)
    if imprt.date_end_import is None:
        raise ScriptError(f"import {imprt.id_import} non terminé")
    return imprt


def create_datasets(client, user, codes) -> Dict[str, object]:
    """Un CA + un JDD par code (routes gn_meta, comme les tests de l'import), nommés avec TAG."""
    from geonature.tests.imports.fixtures import create_dataset
    from geonature.utils.env import db

    datasets = {}
    for code in codes:
        module_code, label = DATASETS[code]
        dataset = create_dataset(client, module_code, user)
        dataset.dataset_name = f"{TAG} JDD {label}"
        dataset.dataset_shortname = f"{TAG} {code}"
        dataset.acquisition_framework.acquisition_framework_name = f"{TAG} CA {label}"
        db.session.flush()
        datasets[code] = dataset
    return datasets


@dataclass
class Result:
    scenario: Scenario
    imprt: object
    destination_rows: int
    lost_lines: List[int]


def generate(client, user, batch_size, scenarios, workdir: Path, monkeypatch) -> List[Result]:
    """
    Crée les JDD puis un import buggé par scénario. ``monkeypatch`` (pytest) remplace les lots
    d'insertion et coupe la notification « import terminé » ; c'est à l'appelant de l'annuler
    (``undo``), ou à pytest.
    """
    from geonature.utils.env import db

    codes = sorted({s.dataset for s in scenarios}, key=list(DATASETS).index)
    datasets = create_datasets(client, user, codes)
    monkeypatch.setattr("geonature.core.imports.tasks.notify_import_done", lambda imprt: None)
    batches = InsertBatches(monkeypatch)
    batches.buggy(batch_size)
    results = []
    for scenario in scenarios:
        dataset = datasets[scenario.dataset]
        sc = scenario.source_count(batch_size)
        path = workdir / scenario.file_name
        write_csv(path, scenario.columns, scenario.rows(batch_size, sc, dataset))
        if scenario.destination == "synthese":
            fieldmapping, contentmapping = synthese_mappings(dataset)
        else:
            fieldmapping, contentmapping = occhab_mappings(get_destination("occhab"))
        imprt = run_import(
            client,
            user,
            scenario.destination,
            path,
            fieldmapping=fieldmapping,
            contentmapping=contentmapping,
            # observateurs du fichier rattachés à l'auteur (sans quoi l'insertion dans la
            # Synthèse échoue)
            observermapping={observer: {"id_role": user.id_role} for observer in OBSERVERS},
        )
        if scenario.after_import is not None:
            scenario.after_import(imprt, batch_size, datasets, edit_source_line)
            db.session.flush()
        results.append(
            Result(
                scenario=scenario,
                imprt=imprt,
                destination_rows=destination_count(imprt),
                lost_lines=lost_lines_from_batch_size(sc, batch_size),
            )
        )
    batches.restore()
    return results
