"""
Referential checks (cd_nom in Taxref, cd_hab in Habref) on scalar and multi-valued
(array destination column) fields.

No core destination has a multi-valued cd_nom/cd_hab field (they come from the Monitoring
module, e.g. an observation field ``liste_cd_nom`` with ``multiple: true``), so these tests use a
temporary transient table, created in the test transaction.
"""

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from apptax.taxonomie.models import BibListes, Taxref
from pypn_habref_api.models import Habref

from geonature.core.imports.checks.errors import ImportCodeError
from geonature.core.imports.checks.sql.extra import check_cd_hab, check_cd_nom
from geonature.core.imports.checks.sql.utils import is_array_field
from geonature.core.imports.models import BibFields, ImportUserError, ImportUserErrorType
from geonature.utils.env import db

# Values which can not exist in Taxref / Habref
INVALID = -1
INVALID_2 = -2


def _field(name):
    # not added to the session; dest_field is the column of the test transient table
    return BibFields(name_field=name, source_field=f"src_{name}", dest_field=name)


@pytest.fixture()
def cd_noms():
    """Two distinct cd_nom existing in Taxref."""
    cd_noms = db.session.scalars(sa.select(Taxref.cd_nom).order_by(Taxref.cd_nom).limit(2)).all()
    assert len(cd_noms) == 2, "Taxref is empty in the test database"
    return cd_noms


@pytest.fixture()
def taxa_list(cd_noms):
    """A taxhub list containing only the first cd_nom of ``cd_noms``."""
    nom = db.session.get(Taxref, cd_noms[0])
    with db.session.begin_nested():
        taxa_list = BibListes(
            nom_liste="test referential checks", code_liste="test_ref_checks", noms=[nom]
        )
        db.session.add(taxa_list)
    return taxa_list


@pytest.fixture()
def cd_hab():
    """A cd_hab existing in Habref (test skipped if Habref is not populated)."""
    cd_hab = db.session.scalar(sa.select(Habref.cd_hab).order_by(Habref.cd_hab).limit(1))
    if cd_hab is None:
        pytest.skip("Habref is empty in the test database")
    return cd_hab


@pytest.fixture()
def transient_table(monkeypatch, synthese_import, synthese_entity):
    """An empty transient table with scalar and array referential columns."""
    table = sa.Table(
        "t_imports_test_referential_checks",
        sa.MetaData(),
        sa.Column("id_import", sa.Integer),
        sa.Column("line_no", sa.Integer),
        sa.Column(synthese_entity.validity_column, sa.Boolean),
        sa.Column("cd_nom", sa.Integer),
        sa.Column("cd_nom_multi", ARRAY(sa.Integer)),
        sa.Column("cd_hab_multi", ARRAY(sa.Integer)),
        schema="gn_imports",
    )
    table.create(db.session.connection())
    monkeypatch.setattr(synthese_import.destination, "get_transient_table", lambda: table)
    return table


@pytest.fixture()
def insert_rows(synthese_import, synthese_entity, transient_table):
    """Insert ``{line_no: value}`` in ``column`` of the transient table, all rows valid."""

    def _insert_rows(column, rows):
        db.session.execute(
            sa.insert(transient_table),
            [
                {
                    "id_import": synthese_import.id_import,
                    "line_no": line_no,
                    synthese_entity.validity_column: True,
                    column: value,
                }
                for line_no, value in rows.items()
            ],
        )

    return _insert_rows


def _errors(imprt):
    """Errors reported for the import, as a set of (error type, column, rows)."""
    return {
        (error_type, column, tuple(rows))
        for error_type, column, rows in db.session.execute(
            sa.select(ImportUserErrorType.name, ImportUserError.column, ImportUserError.rows)
            .select_from(ImportUserError)
            .join(ImportUserError.type)
            .where(ImportUserError.id_import == imprt.id_import)
        ).all()
    }


def _invalid_lines(imprt, entity, transient_table):
    return set(
        db.session.scalars(
            sa.select(transient_table.c.line_no)
            .where(transient_table.c.id_import == imprt.id_import)
            .where(transient_table.c[entity.validity_column].is_(False))
        ).all()
    )


def _resolve(value, cd_noms):
    """Replace the "valid_N" placeholders (parametrize ids can't use DB values) by cd_noms[N]."""
    if isinstance(value, list):
        return [_resolve(v, cd_noms) for v in value]
    if isinstance(value, str):
        return cd_noms[int(value.removeprefix("valid_"))]
    return value


@pytest.mark.usefixtures("client_class", "temporary_transaction")
class TestReferentialChecks:
    def test_is_array_field(self, transient_table):
        assert is_array_field(transient_table, _field("cd_nom_multi"))
        assert not is_array_field(transient_table, _field("cd_nom"))
        # no destination column
        assert not is_array_field(
            transient_table, BibFields(name_field="no_dest", source_field="src", dest_field=None)
        )
        # destination column not in the transient table
        assert not is_array_field(transient_table, _field("not_in_table"))

    @pytest.mark.parametrize(
        "rows,expected_error_lines",
        [
            pytest.param({2: ["valid_0", "valid_1"], 3: ["valid_1"]}, None, id="all_valid"),
            pytest.param(
                {2: ["valid_0", "valid_1"], 3: ["valid_0", INVALID]}, (3,), id="one_invalid"
            ),
            pytest.param(
                {2: ["valid_0"], 3: [INVALID, INVALID_2, "valid_1"]},
                (3,),
                id="two_invalid_same_line",
            ),
            pytest.param({2: None, 3: []}, None, id="null_and_empty_arrays"),
            pytest.param(
                {
                    2: ["valid_0", "valid_1"],
                    3: ["valid_0", INVALID],
                    4: [INVALID, INVALID_2],
                    5: None,
                    6: [],
                },
                (3, 4),
                id="mixed",
            ),
        ],
    )
    def test_check_cd_nom_array(
        self,
        synthese_import,
        synthese_entity,
        transient_table,
        insert_rows,
        cd_noms,
        rows,
        expected_error_lines,
    ):
        insert_rows("cd_nom_multi", {line: _resolve(v, cd_noms) for line, v in rows.items()})

        check_cd_nom(synthese_import, synthese_entity, _field("cd_nom_multi"))

        if expected_error_lines is None:
            assert _errors(synthese_import) == set()
        else:
            # each erroneous line is reported once, even with several invalid elements
            assert _errors(synthese_import) == {
                (ImportCodeError.CD_NOM_NOT_FOUND, "cd_nom_multi", expected_error_lines)
            }
        assert _invalid_lines(synthese_import, synthese_entity, transient_table) == set(
            expected_error_lines or ()
        )

    @pytest.mark.parametrize(
        "column,value_in_list,value_not_in_list",
        [
            ("cd_nom", "valid_0", "valid_1"),
            ("cd_nom_multi", ["valid_0"], ["valid_0", "valid_1"]),
        ],
        ids=["scalar", "array"],
    )
    def test_check_cd_nom_with_list(
        self,
        synthese_import,
        synthese_entity,
        transient_table,
        insert_rows,
        cd_noms,
        taxa_list,
        column,
        value_in_list,
        value_not_in_list,
    ):
        """A cd_nom existing in Taxref but not in the taxhub list is reported."""
        insert_rows(
            column,
            {
                2: _resolve(value_in_list, cd_noms),
                3: _resolve(value_not_in_list, cd_noms),
                4: None,
            },
        )

        check_cd_nom(synthese_import, synthese_entity, _field(column), list_id=taxa_list.id_liste)

        assert _errors(synthese_import) == {(ImportCodeError.CD_NOM_NOT_FOUND, column, (3,))}
        assert _invalid_lines(synthese_import, synthese_entity, transient_table) == {3}

    def test_check_cd_nom_without_list_accepts_any_taxref_cd_nom(
        self, synthese_import, synthese_entity, insert_rows, cd_noms, taxa_list
    ):
        """Same data as above, without list_id: the cd_nom out of the list is valid."""
        insert_rows("cd_nom_multi", {2: [cd_noms[0]], 3: [cd_noms[0], cd_noms[1]]})

        check_cd_nom(synthese_import, synthese_entity, _field("cd_nom_multi"))

        assert _errors(synthese_import) == set()

    def test_check_cd_nom_scalar(
        self, synthese_import, synthese_entity, transient_table, insert_rows, cd_noms
    ):
        """Non-regression: scalar (non-array) cd_nom column."""
        insert_rows("cd_nom", {2: cd_noms[0], 3: INVALID, 4: None, 5: cd_noms[1], 6: INVALID_2})

        check_cd_nom(synthese_import, synthese_entity, _field("cd_nom"))

        assert _errors(synthese_import) == {(ImportCodeError.CD_NOM_NOT_FOUND, "cd_nom", (3, 6))}
        assert _invalid_lines(synthese_import, synthese_entity, transient_table) == {3, 6}

    def test_check_cd_hab_array(
        self, synthese_import, synthese_entity, transient_table, insert_rows, cd_hab
    ):
        insert_rows(
            "cd_hab_multi",
            {2: [cd_hab], 3: [cd_hab, INVALID], 4: [INVALID, INVALID_2], 5: None, 6: []},
        )

        check_cd_hab(synthese_import, synthese_entity, _field("cd_hab_multi"))

        assert _errors(synthese_import) == {
            (ImportCodeError.CD_HAB_NOT_FOUND, "cd_hab_multi", (3, 4))
        }
        assert _invalid_lines(synthese_import, synthese_entity, transient_table) == {3, 4}
