"""
Tests de recover_lost_rows.py, sur de vrais imports touchés par le bug #4583 (``fake_imports``) :
chaque test génère le ou les imports de ses scénarios (lots d'insertion de 2.15.3 à 2.17), puis
lance la détection ou la reprise. Tout est annulé à la fin de chaque test.

Lancement, depuis ce dossier, avec le venv de GeoNature :

    GEONATURE_CONFIG_FILE=~/workspace/GeoNature/config/test_config.toml \\
        pytest -p no:cacheprovider test_recover_lost_rows.py
"""

from collections import Counter
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from geonature.core.imports.models import TImports
from geonature.utils.env import db

import recover_lost_rows as script
from fake_imports import (
    ERRONEOUS_COUNTS_BYTES,
    SCENARIOS,
    VALID_COUNTS_BYTES,
    destination_count,
    generate,
    get_destination,
)

BATCH_SIZE = 5
SCENARIOS_BY_CODE = {scenario.code: scenario for scenario in SCENARIOS}

# Scénario -> (statut de check, lignes reprises par apply --yes) ; None : import non listé
EXPECTED = {
    "01_uuid_ok": (script.OK, [10]),
    "02_sans_uuid": (script.OK, [10]),
    "03_deux_lignes": (script.OK, [10, 11]),
    "04_devenue_erronee": (script.ERROR, None),
    "05_jdd_inactif": (script.OK, [10]),
    "06_ca_ferme": (script.OK, [10]),
    "07_erreur_a_l_import": (script.OK, [11]),
    "08_complet_temoin": None,
    "09_occhab_nouvelle_station": (script.OK, [10]),
    "10_occhab_station_existante": (script.OK, [10]),
    "11_occhab_habitat_seul": (script.OK, [10]),
}


@pytest.fixture()
def fake_import(client, users, celery_eager, monkeypatch, tmp_path):
    """Génère l'import d'un scénario et le renvoie (``fake_import("01_uuid_ok")``)."""

    def make(code):
        scenario = SCENARIOS_BY_CODE[code]
        if scenario.destination == "occhab" and get_destination("occhab") is None:
            pytest.skip("destination occhab absente")
        (result,) = generate(client, users["user"], BATCH_SIZE, [scenario], tmp_path, monkeypatch)
        return result.imprt

    return make


def args(*argv):
    return script.parse_args([*argv, "--batch-size", str(BATCH_SIZE)])


def process(imprt, *argv):
    """Traite un import comme ``run`` (``check`` ou ``apply``), sans valider la transaction."""
    (affected,) = [
        (found, missing)
        for found, missing in script.find_affected_imports(id_import=imprt.id_import)
    ]
    result = script.process(*affected, args(*argv, "--id-import", str(imprt.id_import)))
    assert result.apply_status != script.FAILED, result.reasons
    return result


def run(*argv):
    """``run`` complet, dans un SAVEPOINT : son rollback final (check, --dry-run) n'annule
    pas les imports générés par le test (``TestSession.rollback``)."""
    db.session.begin_nested()
    return script.run(args(*argv))


def max_id_import():
    return db.session.scalar(sa.select(sa.func.max(TImports.id_import)))


def transient_count(imprt):
    table = imprt.destination.get_transient_table()
    return db.session.scalar(
        sa.select(sa.func.count()).select_from(table).where(table.c.id_import == imprt.id_import)
    )


# ##################################################################################################
# Détection
# ##################################################################################################


@pytest.mark.parametrize(
    "source_count,batch_size,lines",
    [(9, 5, [10]), (10, 5, [10, 11]), (11, 5, []), (12, 5, []), (1, 1, [2]), (3, 2, [4])],
)
def test_lost_lines_from_batch_size(source_count, batch_size, lines):
    assert script.lost_lines_from_batch_size(source_count, batch_size) == lines


@pytest.mark.parametrize("code", list(EXPECTED))
def test_check(fake_import, code):
    imprt = fake_import(code)
    before = (destination_count(imprt), max_id_import())

    affected = [found for found, _ in script.find_affected_imports(id_import=imprt.id_import)]
    if EXPECTED[code] is None:
        assert affected == []
        return
    result = process(imprt, "check")

    assert result.status == EXPECTED[code][0], result.reasons
    assert result.lines == script.lost_lines_from_batch_size(imprt.source_count, BATCH_SIZE)
    # rien n'est écrit : l'import temporaire et ses lignes sont annulés
    assert (destination_count(imprt), max_id_import()) == before
    assert transient_count(imprt) == 0


def test_check_entity_statuses(fake_import):
    result = process(fake_import("10_occhab_station_existante"), "check")
    assert result.details == ["ligne 10 : station déjà présente · habitat perdue"]

    result = process(fake_import("07_erreur_a_l_import"), "check")
    assert result.details == [
        "ligne 10 : observation en erreur à l'import d'origine (ignorée)",
        "ligne 11 : observation perdue",
    ]


def test_check_unavailable_datasets(fake_import):
    result = process(fake_import("05_jdd_inactif"), "check")
    assert len(result.unavailable_datasets) == 1 and "inactif" in result.unavailable_datasets[0]
    result = process(fake_import("06_ca_ferme"), "check")
    assert len(result.unavailable_datasets) == 1 and "fermé" in result.unavailable_datasets[0]


def test_check_lines_option(fake_import):
    """Lignes imposées qui n'expliquent pas les manquants : à vérifier, rien de repris."""
    imprt = fake_import("01_uuid_ok")
    result = process(imprt, "apply", "--yes", "--lines", "9")
    assert result.status == script.TO_CHECK
    assert result.apply_status == script.REFUSED
    assert result.details == ["ligne 9 : observation déjà présente"]


# ##################################################################################################
# Reprise
# ##################################################################################################


@pytest.mark.parametrize(
    "lost,errors,status,hint",
    [
        ({"station": 1, "habitat": 1}, 0, script.TO_CHECK, True),  # parent répété non reconnu
        ({"habitat": 1}, 0, script.OK, False),
        ({}, 1, script.ERROR, False),
        ({}, 0, script.TO_CHECK, False),  # données supprimées après l'import
    ],
)
def test_decide(lost, errors, status, hint):
    result = script.Result(
        imprt=SimpleNamespace(id_import=42, full_file_name="obs.csv"),
        missing=1,
        lines=[10],
        lost=Counter(lost),
        errors=errors,
    )
    script.decide(result)
    assert result.status == status
    reasons = " ".join(result.reasons)
    assert ("plus d'entités perdues que de manquantes" in reasons) is hint
    actions = " ".join(result.actions)
    assert ("--id-import 42 --lines 10 --source-file import_42_obs.csv" in actions) is (
        status == script.ERROR or hint
    )


@pytest.mark.parametrize("code", [code for code, expected in EXPECTED.items() if expected])
def test_apply(fake_import, code):
    imprt = fake_import(code)
    import_count = imprt.statistics["import_count"]
    last_id = max_id_import()
    status, recovered_lines = EXPECTED[code]

    result = process(imprt, "apply", "--yes")

    db.session.refresh(imprt)
    if recovered_lines is None:
        assert result.apply_status == script.REFUSED
        assert script.RECOVERED_LINES_STATISTIC not in imprt.statistics
        assert destination_count(imprt) < import_count
    else:
        assert result.apply_status == script.RECOVERED, result.reasons
        assert destination_count(imprt) == import_count
        assert imprt.statistics[script.RECOVERED_LINES_STATISTIC] == recovered_lines
        assert imprt.statistics["import_count"] == import_count
        # idempotent : l'import n'est plus listé
        assert script.find_affected_imports(id_import=imprt.id_import) == []
    # import temporaire supprimé, table transitoire vide
    assert max_id_import() == last_id
    assert db.session.get(TImports, last_id + 1) is None
    assert transient_count(imprt) == 0


def test_apply_synthese_details(fake_import):
    """Date de création, observateurs, statistiques et JDD d'une reprise dans la Synthèse."""
    from geonature.core.gn_synthese.models import CorObserverSynthese, Synthese

    imprt = fake_import("03_deux_lignes")
    date_update = imprt.date_update_import
    process(imprt, "apply", "--yes")

    rows = db.session.scalars(
        sa.select(Synthese).where(Synthese.id_import == imprt.id_import)
    ).all()
    assert len({row.meta_create_date for row in rows}) == 1
    observers = db.session.scalar(
        sa.select(sa.func.count())
        .select_from(CorObserverSynthese)
        .where(CorObserverSynthese.id_synthese.in_([row.id_synthese for row in rows]))
    )
    assert observers == len(rows)  # un observateur par observation, rattaché une seule fois
    db.session.refresh(imprt)
    assert imprt.statistics["taxa_count"] == 1
    assert imprt.date_update_import == date_update
    assert [dataset.id_dataset for dataset in imprt.datasets] == [rows[0].id_dataset]


def test_apply_unavailable_dataset_needs_confirmation(fake_import):
    imprt = fake_import("05_jdd_inactif")
    count = destination_count(imprt)
    result = process(imprt, "apply")  # sans --yes et sans terminal : refusé
    assert result.apply_status == script.REFUSED
    assert "JDD indisponibles non confirmés" in result.reasons
    assert destination_count(imprt) == count


def test_apply_occhab_new_station(fake_import):
    from gn_module_occhab.models import Station

    imprt = fake_import("09_occhab_nouvelle_station")
    process(imprt, "apply", "--yes")
    stations = db.session.scalars(
        sa.select(Station).where(Station.id_import == imprt.id_import)
    ).unique()
    station_c = [station for station in stations if station.id_station_source == "Station C"]
    assert len(station_c) == 1 and len(station_c[0].habitats) == 1


def corrected_file(imprt, tmp_path, edit=lambda lines: None):
    """Fichier source de l'import, ligne perdue corrigée (effectifs valides), puis ``edit``."""
    lines = imprt.source_file.split(b"\n")
    lines[imprt.source_count] = lines[imprt.source_count].replace(
        ERRONEOUS_COUNTS_BYTES, VALID_COUNTS_BYTES
    )
    edit(lines)
    path = tmp_path / "corrige.csv"
    path.write_bytes(b"\n".join(lines))
    return path


def test_apply_source_file(fake_import, tmp_path):
    """Ligne perdue en erreur corrigée dans un fichier : reprise, et fichier de O remplacé."""
    imprt = fake_import("04_devenue_erronee")
    path = corrected_file(imprt, tmp_path)

    result = process(imprt, "check", "--source-file", str(path))
    assert result.status == script.OK, result.reasons
    assert db.session.get(TImports, imprt.id_import).source_file != path.read_bytes()

    result = process(imprt, "apply", "--source-file", str(path))
    assert result.apply_status == script.RECOVERED, result.reasons
    db.session.refresh(imprt)
    assert destination_count(imprt) == imprt.statistics["import_count"]
    assert imprt.statistics[script.RECOVERED_LINES_STATISTIC] == [10]
    assert imprt.source_file == path.read_bytes()


def test_export_source(fake_import, tmp_path, capsys):
    imprt = fake_import("04_devenue_erronee")
    output = tmp_path / "source.csv"

    assert (
        script.export_source(
            args("export-source", "--id-import", str(imprt.id_import), "--output", str(output))
        )
        == 0
    )
    assert output.read_bytes() == imprt.source_file
    out = capsys.readouterr().out
    assert "ligne 10 (taille de lot 5)" in out
    assert f"--id-import {imprt.id_import} --lines 10 --source-file {output}" in out

    # fichier existant : jamais écrasé
    assert (
        script.export_source(
            args("export-source", "--id-import", str(imprt.id_import), "--output", str(output))
        )
        == 1
    )


@pytest.mark.parametrize(
    "edit,message",
    [
        (lambda lines: lines.__setitem__(0, lines[0].replace(b"nom_cite", b"nom")), "en-tête"),
        (lambda lines: lines.pop(2), "lignes de données au lieu de"),
        (
            lambda lines: lines.__setitem__(2, lines[2].replace(b";ES;1;1;", b";ES;2;2;")),
            "modifie des lignes déjà importées (ligne 3)",
        ),
    ],
    ids=["en-tete", "ligne-supprimee", "autre-ligne-modifiee"],
)
def test_source_file_rejected(fake_import, tmp_path, edit, message):
    imprt = fake_import("04_devenue_erronee")
    source_file = imprt.source_file
    path = corrected_file(imprt, tmp_path, edit)
    (affected,) = script.find_affected_imports(id_import=imprt.id_import)

    result = script.process(
        *affected, args("apply", "--id-import", str(imprt.id_import), "--source-file", str(path))
    )

    assert result.apply_status == script.FAILED
    assert message in " ".join(result.reasons)
    db.session.refresh(imprt)
    assert imprt.source_file == source_file
    assert script.RECOVERED_LINES_STATISTIC not in imprt.statistics


# ##################################################################################################
# Commande
# ##################################################################################################


def test_run_check_then_apply(fake_import, capsys):
    ok, erroneous = fake_import("01_uuid_ok"), fake_import("04_devenue_erronee")

    assert run("check") == 0
    out = capsys.readouterr().out
    assert f"Import {ok.id_import} · synthese · recovery_test_01_uuid_ok.csv (9 lignes)" in out
    assert "✔ ok" in out and "✖ en erreur" in out and "\033[" not in out  # pas un terminal
    assert f"export-source --id-import {erroneous.id_import}" in out
    assert "Rien n'a été écrit en base (check)." in out
    assert destination_count(ok) == ok.statistics["import_count"] - 1

    assert run("apply", "--dry-run", "--yes") == 0
    assert "Transaction annulée (--dry-run)" in capsys.readouterr().out
    assert destination_count(ok) == ok.statistics["import_count"] - 1

    assert run("apply", "--yes") == 0
    out = capsys.readouterr().out
    assert "ok → ✔ repris" in out and "en erreur → ⊘ refusé" in out
    assert destination_count(ok) == ok.statistics["import_count"]


def test_run_failure_exit_code(fake_import, monkeypatch, capsys):
    """Un import en échec est annulé seul, et la commande sort en 1."""
    imprt = fake_import("01_uuid_ok")

    def fail(result):
        raise RuntimeError("panne simulée")

    monkeypatch.setattr(script, "recover", fail)
    assert run("apply", "--yes") == 1
    out = capsys.readouterr().out
    assert "échec" in out and "panne simulée" in out
    assert destination_count(imprt) == imprt.statistics["import_count"] - 1


@pytest.mark.parametrize(
    "argv",
    [
        ["apply", "--lines", "3"],
        ["check", "--batch-size", "0"],
        ["nope"],
        ["apply", "--source-file", __file__],
        ["export-source"],
        ["apply", "--id-import", "1", "--source-file", "/introuvable.csv"],
    ],
)
def test_parse_args_errors(argv):
    with pytest.raises(SystemExit) as exc:
        script.parse_args(argv)
    assert exc.value.code == 2
