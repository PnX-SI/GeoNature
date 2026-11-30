from typing import Mapping, Optional
from geonature.core.imports.checks.errors import ImportCodeError
from sqlalchemy.sql.expression import select, update
from sqlalchemy.sql import column
from sqlalchemy.dialects.postgresql import ARRAY, JSON, JSONB
import sqlalchemy as sa

from geonature.core.gn_meta.models import TDatasets

from geonature.utils.env import db

from geonature.core.imports.models import BibFields, Entity, TImports
from geonature.core.imports.checks.sql.utils import report_erroneous_rows

from pypnnomenclature.models import TNomenclatures, BibNomenclaturesTypes

__all__ = [
    "do_nomenclatures_mapping",
    "check_nomenclature_exist_proof",
    "check_nomenclature_blurring",
    "check_nomenclature_source_status",
    "check_nomenclature_technique_collect",
    "is_multiple_nomenclature_field",
    "multiple_nomenclature_source_values",
    "is_source_empty",
    "is_empty_value_mapped_to_no_value",
]

MULTIPLE_VALUES_SEPARATOR = ","


def is_multiple_nomenclature_field(transient_table: sa.Table, field: BibFields) -> bool:
    """
    Tell whether a nomenclature field accepts several values per cell.

    Parameters
    ----------
    transient_table : sqlalchemy.Table
        The transient table of the import destination.
    field : BibFields
        The field to check.

    Returns
    -------
    bool
        True if the field is a nomenclature field whose destination column in the transient
        table is an array (e.g. ``integer[]``).
    """
    return (
        field.mnemonique is not None
        and field.dest_field is not None
        and field.dest_field in transient_table.c
        and isinstance(transient_table.c[field.dest_field].type, ARRAY)
    )


def is_source_empty(source_col):
    """
    Build the SQL condition telling whether a source column is empty.

    Parameters
    ----------
    source_col : sqlalchemy.Column
        A source column of the transient table.

    Returns
    -------
    sqlalchemy.sql.elements.ColumnElement
        The condition. For JSON(B) columns, a JSON ``null`` (how empty cells are stored in
        these columns) is also considered as empty, in addition to SQL ``NULL``.
    """
    if isinstance(source_col.type, (JSON, JSONB, sa.JSON)):
        return sa.or_(
            source_col.is_(None), sa.func.jsonb_typeof(sa.cast(source_col, JSONB)) == "null"
        )
    return source_col.is_(None)


EMPTY_VALUE_KEYS = ("", "null")


def is_empty_value_mapped_to_no_value(imprt: TImports, field: BibFields) -> bool:
    """
    Tell whether the user chose to leave the empty cells of a nomenclature field empty.

    Parameters
    ----------
    imprt : TImports
        The import whose content mapping is read.
    field : BibFields
        A nomenclature field.

    Returns
    -------
    bool
        True if the destination of the import allows it
        (``Destination.allow_nomenclature_no_value``) and the empty value (``""`` key, or
        ``"null"`` in former mappings) is explicitly mapped to ``null`` ("no value") in the
        content mapping of the import. False otherwise (mapped to a nomenclature, or not
        mapped at all).
    """
    if not imprt.destination.allow_nomenclature_no_value:
        return False
    values = (imprt.contentmapping or {}).get(field.mnemonique) or {}
    for key in EMPTY_VALUE_KEYS:
        if key in values:
            return values[key] is None
    return False


def multiple_nomenclature_source_values(transient_table: sa.Table, field: BibFields):
    """
    Split the multi-valued source column of a nomenclature field into one row per value.

    Parameters
    ----------
    transient_table : sqlalchemy.Table
        The transient table of the import destination.
    field : BibFields
        A multi-valued nomenclature field (see ``is_multiple_nomenclature_field``).

    Returns
    -------
    sqlalchemy.Select
        A select statement exposing the ``id_import``, ``line_no`` and ``value`` columns,
        with one row per trimmed, non-empty value of each cell. Callers are expected to filter
        it on ``id_import``.

    Notes
    -----
    Supported source formats:

    - text column: comma separated values, e.g. ``"value1, value2"``;
    - JSON(B) column: a JSON array (e.g. constant values) or a JSON string containing comma
      separated values (values read from the imported file).
    """
    source_col = transient_table.c[field.source_column]
    if isinstance(source_col.type, (JSON, JSONB, sa.JSON)):
        as_jsonb = sa.cast(source_col, JSONB)
        values_array = sa.case(
            (
                sa.func.jsonb_typeof(as_jsonb) == "array",
                sa.func.array(
                    sa.select(sa.func.jsonb_array_elements_text(as_jsonb))
                    .correlate(transient_table)
                    .scalar_subquery()
                ),
            ),
            else_=sa.func.string_to_array(
                as_jsonb.op("#>>")(sa.literal_column("'{}'")),  # JSON string as text
                MULTIPLE_VALUES_SEPARATOR,
            ),
        )
    else:
        values_array = sa.func.string_to_array(
            sa.cast(source_col, sa.Text), MULTIPLE_VALUES_SEPARATOR
        )
    raw_values = (
        sa.func.unnest(values_array)
        .table_valued("value")
        .render_derived(name="raw_values")
        .lateral()
    )
    value = sa.func.btrim(raw_values.c.value)
    return (
        sa.select(transient_table.c.id_import, transient_table.c.line_no, value.label("value"))
        .select_from(transient_table.join(raw_values, sa.true()))
        .where(value != "")
    )


def _do_multiple_nomenclatures_mapping(
    imprt: TImports, transient_table: sa.Table, field: BibFields
) -> None:
    """
    Fill the array destination column of a multi-valued nomenclature field.

    Parameters
    ----------
    imprt : TImports
        The import to process.
    transient_table : sqlalchemy.Table
        The transient table of the import destination.
    field : BibFields
        A multi-valued nomenclature field (see ``is_multiple_nomenclature_field``).

    Notes
    -----
    - A row is only filled when *every* value of its cell is mapped to an existing
      nomenclature, so that rows with at least one unknown value remain empty and are
      reported as erroneous by the caller.
    - Empty cells mean "no value" (e.g. no marking on a tree): they are not content mapped
      and are left empty. Whether an empty value is allowed is checked by the required values
      check (``check_required_values``), from the ``mandatory`` property of the field.
    """
    mapping = (
        select(
            column("key").label("value"),
            TNomenclatures.id_nomenclature,
        )
        .select_from(TImports, sa.func.JSON_EACH_TEXT(TImports.contentmapping[field.mnemonique]))
        .where(
            TImports.id_import == imprt.id_import,
            TNomenclatures.cd_nomenclature == column("value"),
            TNomenclatures.id_type == BibNomenclaturesTypes.id_type,
            BibNomenclaturesTypes.mnemonique == field.mnemonique,
        )
        .cte("mapping")
        .prefix_with("MATERIALIZED")
    )
    # CTEs are MATERIALIZED (computed once): otherwise PostgreSQL may inline them and, depending
    # on the statistics of the transient table, evaluate the split of the source values once
    # per row of the updated table (quadratic time on real-size files).
    source_values = (
        multiple_nomenclature_source_values(transient_table, field)
        .where(transient_table.c.id_import == imprt.id_import)
        .cte("source_values")
        .prefix_with("MATERIALIZED")
    )
    mapped = (
        select(
            source_values.c.line_no,
            sa.func.array_agg(sa.distinct(mapping.c.id_nomenclature)).label("ids"),
        )
        .select_from(source_values.outerjoin(mapping, mapping.c.value == source_values.c.value))
        .group_by(source_values.c.line_no)
        # every value must be mapped
        .having(sa.func.bool_and(mapping.c.id_nomenclature.isnot(None)))
        .cte("mapped")
        .prefix_with("MATERIALIZED")
    )
    db.session.execute(
        update(transient_table)
        .where(
            transient_table.c.id_import == imprt.id_import,
            transient_table.c.line_no == mapped.c.line_no,
        )
        .values({field.dest_field: mapped.c.ids})
    )


def do_nomenclatures_mapping(
    imprt: TImports,
    entity: Entity,
    fields: Mapping[str, BibFields],
    fill_with_defaults: bool = False,
) -> None:
    """
    Set nomenclatures using content mapping.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    fields : Mapping[str, BibFields]
        Mapping of field names to BibFields objects.
    fill_with_defaults : bool, optional
        If True, fill empty user fields with default nomenclatures.

    Notes
    -----
    See the following link for explanation on empty fields and default nomenclature handling:
    https://github.com/PnX-SI/gn_module_import/issues/68#issuecomment-1384267087
    """

    transient_table = imprt.destination.get_transient_table()
    # Set nomenclatures using content mapping
    for field in filter(lambda field: field.mnemonique != None, fields.values()):
        source_col = transient_table.c[field.source_field]
        dest_col = transient_table.c[field.dest_field]
        if is_multiple_nomenclature_field(transient_table, field):
            # Several values per cell (e.g. "value1, value2"), no default nomenclature:
            # every value must be mapped. Empty cells mean "no value" and are left empty
            # (mandatory fields are checked by check_required_values).
            _do_multiple_nomenclatures_mapping(imprt, transient_table, field)
            report_erroneous_rows(
                imprt,
                entity,
                error_type=ImportCodeError.INVALID_NOMENCLATURE,
                error_column=field.name_field,
                whereclause=sa.and_(
                    transient_table.c[entity.validity_column].isnot(None),
                    dest_col == None,
                    ~is_source_empty(source_col),
                ),
            )
            continue
        # This CTE return the list of source value / cd_nomenclature for a given nomenclature type
        cte = (
            select(
                # Empty cells are mapped with the key "" (or "null", as sent by the frontend
                # for the empty value): replace them by NULL
                sa.func.nullif(sa.func.nullif(column("key"), ""), "null").label("value"),
                column("value").label("cd_nomenclature"),
            )
            .select_from(
                TImports, sa.func.JSON_EACH_TEXT(TImports.contentmapping[field.mnemonique])
            )
            .where(TImports.id_import == imprt.id_import)
            .cte("cte")
        )
        # This statement join the cte results with nomenclatures
        # in order to set the id_nomenclature
        stmt = (
            update(transient_table)
            .where(
                transient_table.c.id_import == imprt.id_import,
                source_col.isnot_distinct_from(cte.c.value),  # to ensure NULL == NULL is True
                TNomenclatures.cd_nomenclature == cte.c.cd_nomenclature,
                BibNomenclaturesTypes.mnemonique == field.mnemonique,
                TNomenclatures.id_type == BibNomenclaturesTypes.id_type,
            )
            .values({field.dest_field: TNomenclatures.id_nomenclature})
        )
        db.session.execute(stmt)
        # Rows which do not hold this entity (validity NULL, e.g. rows only referencing an
        # existing parent by its UUID) are not checked, as for multi-valued fields
        erroneous_conds = [
            transient_table.c[entity.validity_column].isnot(None),
            dest_col == None,
        ]
        if is_empty_value_mapped_to_no_value(imprt, field):
            # The user chose "no value" for empty cells: they are left empty (mandatory
            # fields are checked by check_required_values)
            erroneous_conds.append(~is_source_empty(source_col))
        if fill_with_defaults:
            # Set default nomenclature for empty user fields
            stmt = (
                update(transient_table)
                .where(
                    transient_table.c.id_import == imprt.id_import,
                    source_col == None,
                    dest_col == None,
                )  # empty source_col may be have been completed by mapping
                .values(
                    {
                        field.dest_field: getattr(
                            sa.func, entity.destination_table_schema
                        ).get_default_nomenclature_value(
                            field.mnemonique,
                        )
                    }
                )
            )
            db.session.execute(stmt)
            # Do not report invalid nomenclature when source_col is NULL: if dest_col is NULL,
            # it is because there are no default nomenclature. This is the same as server
            # default value getting default nomenclature which may be NULL (unexisting).
            erroneous_conds.append(source_col != None)
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.INVALID_NOMENCLATURE,
            error_column=field.name_field,
            whereclause=sa.and_(*erroneous_conds),
        )


def check_nomenclature_exist_proof(
    imprt: TImports,
    entity: Entity,
    nomenclature_field: BibFields,
    digital_proof_field: Optional[BibFields],
    non_digital_proof_field: Optional[BibFields],
) -> None:
    """
    Check the existence of a nomenclature proof in the transient table.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    nomenclature_field : BibFields
        The field representing the nomenclature to check.
    digital_proof_field : Optional[BibFields]
        The field for digital proof, if any.
    non_digital_proof_field : Optional[BibFields]
        The field for non-digital proof, if any.
    """
    transient_table = imprt.destination.get_transient_table()

    if digital_proof_field is None and non_digital_proof_field is None:
        return

    oui_nomenclature = db.session.execute(
        sa.select(TNomenclatures).where(
            TNomenclatures.mnemonique == "Oui",
            TNomenclatures.nomenclature_type.has(
                BibNomenclaturesTypes.mnemonique == nomenclature_field.mnemonique
            ),
        )
    ).scalar_one()

    oui_filter = (
        transient_table.c[nomenclature_field.dest_field] == oui_nomenclature.id_nomenclature
    )
    proof_set_filters = []
    if digital_proof_field is not None:
        proof_set_filters.append(
            transient_table.c[digital_proof_field.dest_field] != None,
        )
    if non_digital_proof_field is not None:
        proof_set_filters.append(
            transient_table.c[non_digital_proof_field.dest_field] != None,
        )

    proof_set_filter = sa.or_(*proof_set_filters) if proof_set_filters else sa.false()

    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.INVALID_EXISTING_PROOF_VALUE,
        error_column=nomenclature_field.name_field,
        whereclause=sa.or_(
            sa.and_(oui_filter, ~proof_set_filter),
            sa.and_(~oui_filter, proof_set_filter),
        ),
    )


def check_nomenclature_blurring(imprt, entity, blurring_field, id_dataset_field):
    """
    Raise an error if blurring not set.
    Required if the dataset is private.
    """
    transient_table = imprt.destination.get_transient_table()
    id_nomenclature_private = db.session.scalar(
        select(TNomenclatures.id_nomenclature).where(
            TNomenclatures.nomenclature_type.has(BibNomenclaturesTypes.mnemonique == "DS_PUBLIQUE"),
            TNomenclatures.mnemonique == "Privée",
        )
    )
    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.CONDITIONAL_MANDATORY_FIELD_ERROR,
        error_column=blurring_field.name_field,
        whereclause=sa.and_(
            transient_table.c[id_dataset_field.name_field] == TDatasets.id_dataset,
            TDatasets.id_nomenclature_data_origin == id_nomenclature_private,
            transient_table.c[blurring_field.dest_field] == None,
        ),
    )


def check_nomenclature_source_status(
    imprt: TImports, entity: Entity, source_status_field: BibFields, ref_biblio_field: BibFields
) -> None:
    """
    Check the nomenclature source status and raise an error if the status is "Lit" (Literature)
    whereas the reference biblio field is empty.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    source_status_field : BibFields
        The field representing the source status.
    ref_biblio_field : BibFields
        The field representing the reference bibliography.

    Notes
    -----
    The error codes are:
        - CONDITIONAL_MANDATORY_FIELD_ERROR: the field is mandatory and not set.
    """
    transient_table = imprt.destination.get_transient_table()

    litterature_nomenclature = db.session.execute(
        sa.select(TNomenclatures).where(
            TNomenclatures.nomenclature_type.has(
                BibNomenclaturesTypes.mnemonique == "STATUT_SOURCE"
            ),
            TNomenclatures.cd_nomenclature == "Li",
        )
    ).scalar_one()

    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.CONDITIONAL_MANDATORY_FIELD_ERROR,
        error_column=source_status_field.name_field,
        whereclause=sa.and_(
            transient_table.c[source_status_field.dest_field]
            == litterature_nomenclature.id_nomenclature,
            transient_table.c[ref_biblio_field.dest_field] == None,
        ),
    )


def check_nomenclature_technique_collect(
    imprt: TImports,
    entity: Entity,
    source_status_field: BibFields,
    technical_precision_field: BibFields,
) -> None:
    """
    Check the nomenclature source status and raise an error if the status is "Autre, préciser"
    whereas technical precision field is empty.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    source_status_field : BibFields
        The field representing the source status.
    technical_precision_field : BibFields
        The field representing the technical precision.

    Notes
    -----
    The error codes are:
        - CONDITIONAL_MANDATORY_FIELD_ERROR: the field is mandatory and not set.
    """
    transient_table = imprt.destination.get_transient_table()
    other = db.session.execute(
        sa.select(TNomenclatures).where(
            TNomenclatures.nomenclature_type.has(
                BibNomenclaturesTypes.mnemonique == "TECHNIQUE_COLLECT_HAB"
            ),
            TNomenclatures.cd_nomenclature == "10",
        )
    ).scalar_one()

    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.CONDITIONAL_MANDATORY_FIELD_ERROR,
        error_column=source_status_field.name_field,
        whereclause=sa.and_(
            transient_table.c[source_status_field.dest_field] == other.id_nomenclature,
            transient_table.c[technical_precision_field.dest_field] == None,
        ),
    )
