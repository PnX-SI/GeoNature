"""
Multi-valued nomenclature fields (array destination column).

No core destination has such a field (they are used by the Monitoring module), so these tests
use a temporary transient table, created in the test transaction.
"""

import pandas as pd
import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from geonature.core.imports.checks.errors import ImportCodeError
from geonature.core.imports.checks.sql.nomenclature import (
    do_nomenclatures_mapping,
    is_multiple_nomenclature_field,
    multiple_nomenclature_source_values,
)
from geonature.core.imports.models import BibFields, Destination, Entity, TImports
from geonature.core.imports.utils import preprocess_value
from geonature.utils.env import db
from pypnnomenclature.models import TNomenclatures, BibNomenclaturesTypes

MNEMONIQUE = "NAT_OBJ_GEO"  # cd_nomenclature: "In", "St", "NSP"

# line_no: (text cell, JSON cell, expected cd_nomenclature, error expected)
# JSON cells: array (constant values), string (values read from the file) or JSON null
ROWS = {
    2: ("In, St", ["In", "St"], ["In", "St"], False),
    3: (None, None, None, False),  # empty cell: no value, no error
    4: ("In, XX", "In, XX", None, True),  # unknown value: the whole cell is invalid
    5: (" St ,, ", " St ,, ", ["St"], False),  # values are trimmed, empty values ignored
}


def _field(name, source_field, dest_field, mnemonique=MNEMONIQUE):
    # not added to the session
    return BibFields(
        name_field=name, source_field=source_field, dest_field=dest_field, mnemonique=mnemonique
    )


@pytest.fixture()
def entity():
    return db.session.scalars(
        sa.select(Entity).where(Entity.destination.has(Destination.code == "synthese"))
    ).first()


@pytest.fixture()
def imprt(users):
    destination = db.session.scalars(sa.select(Destination).filter_by(code="synthese")).one()
    with db.session.begin_nested():
        imprt = TImports(destination=destination, authors=[users["user"]], fieldmapping={})
        db.session.add(imprt)
    return imprt


@pytest.fixture()
def transient_table(monkeypatch, imprt, entity):
    """A transient table with multi-valued nomenclature columns (text and JSON sources)."""
    table = sa.Table(
        "t_imports_test_multiple_nomenclatures",
        sa.MetaData(),
        sa.Column("id_import", sa.Integer),
        sa.Column("line_no", sa.Integer),
        sa.Column(entity.validity_column, sa.Boolean),
        sa.Column("src_multi", sa.Unicode),
        sa.Column("multi", ARRAY(sa.Integer)),
        sa.Column("src_multi_json", JSONB),
        sa.Column("multi_json", ARRAY(sa.Integer)),
        sa.Column("src_single", sa.Unicode),
        sa.Column("single", sa.Integer),
        schema="gn_imports",
    )
    table.create(db.session.connection())
    db.session.execute(
        sa.insert(table),
        [
            {
                "id_import": imprt.id_import,
                "line_no": line_no,
                entity.validity_column: True,
                "src_multi": text,
                "src_multi_json": json_value,
            }
            for line_no, (text, json_value, _, _) in ROWS.items()
        ],
    )
    monkeypatch.setattr(imprt.destination, "get_transient_table", lambda: table)
    return table


@pytest.mark.usefixtures("client_class", "temporary_transaction")
class TestMultipleNomenclatures:
    def test_is_multiple_nomenclature_field(self, transient_table):
        assert is_multiple_nomenclature_field(
            transient_table, _field("multi", "src_multi", "multi")
        )
        assert not is_multiple_nomenclature_field(
            transient_table, _field("single", "src_single", "single")
        )
        # not a nomenclature field
        assert not is_multiple_nomenclature_field(
            transient_table, _field("multi", "src_multi", "multi", mnemonique=None)
        )

    @pytest.mark.parametrize("source_field", ["src_multi", "src_multi_json"])
    def test_multiple_nomenclature_source_values(self, imprt, transient_table, source_field):
        field = _field("multi", source_field, "multi")
        values = multiple_nomenclature_source_values(transient_table, field).subquery()
        rows = db.session.execute(
            sa.select(values.c.line_no, values.c.value)
            .where(values.c.id_import == imprt.id_import)
            .order_by(values.c.line_no, values.c.value)
        ).all()
        assert rows == [(2, "In"), (2, "St"), (4, "In"), (4, "XX"), (5, "St")]

    def test_do_nomenclatures_mapping(self, imprt, entity, transient_table):
        with db.session.begin_nested():
            imprt.contentmapping = {MNEMONIQUE: {"In": "In", "St": "St"}}
        fields = {
            "multi": _field("multi", "src_multi", "multi"),
            "multi_json": _field("multi_json", "src_multi_json", "multi_json"),
        }
        do_nomenclatures_mapping(imprt, entity, fields)

        ids = dict(
            db.session.execute(
                sa.select(TNomenclatures.id_nomenclature, TNomenclatures.cd_nomenclature).where(
                    TNomenclatures.nomenclature_type.has(
                        BibNomenclaturesTypes.mnemonique == MNEMONIQUE
                    )
                )
            ).all()
        )
        rows = db.session.execute(
            sa.select(
                transient_table.c.line_no,
                transient_table.c.multi,
                transient_table.c.multi_json,
                transient_table.c[entity.validity_column],
            ).where(transient_table.c.id_import == imprt.id_import)
        ).all()
        for line_no, multi, multi_json, valid in rows:
            _, _, expected, error = ROWS[line_no]
            for value in (multi, multi_json):
                assert (sorted(ids[i] for i in value) if value else None) == expected, line_no
            assert valid is (not error), line_no

        errors = {(error.type.name, error.column, frozenset(error.rows)) for error in imprt.errors}
        assert errors == {
            (ImportCodeError.INVALID_NOMENCLATURE, "multi", frozenset({4})),
            (ImportCodeError.INVALID_NOMENCLATURE, "multi_json", frozenset({4})),
        }

    @pytest.mark.parametrize(
        "source_field,expected",
        [("src_multi", "In, St"), ("src_multi_json", ["In", "St"])],
        ids=["text_source", "json_source"],
    )
    def test_preprocess_constant_multiple_values(
        self, imprt, transient_table, source_field, expected
    ):
        """Multiple constant values: JSON array in a JSON column, comma separated otherwise."""
        field = _field("multi", source_field, "multi")
        dataframe = pd.DataFrame({"line_no": [2, 3]})
        _, values = preprocess_value(imprt, dataframe, field, None, ["In", "St"])
        assert values.tolist() == [expected, expected]
