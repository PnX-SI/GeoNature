from datetime import date
from typing import Any, Collection, Iterable, Optional

from flask import current_app
from geonature.core.imports.checks.errors import ImportCodeError
from geonature.core.imports.models import BibFields, Entity, TImports
from sqlalchemy import func
from sqlalchemy.sql.expression import select, update, join
from sqlalchemy.sql import column
from sqlalchemy.orm import aliased
import sqlalchemy as sa

from geonature.utils.env import db

from geonature.core.imports.checks.sql.utils import (
    get_duplicates_query,
    is_array_field,
    report_erroneous_rows,
)
from geonature.core.imports.checks.sql.parent import get_imports_with_existing_entities

from apptax.taxonomie.models import Taxref, cor_nom_liste
from pypn_habref_api.models import Habref


def check_referential(
    imprt: TImports,
    entity: Entity,
    field: BibFields,
    reference_field: sa.Column,
    error_type: str,
    reference_table: Optional[sa.Table] = None,
) -> None:
    """
    Check the referential integrity of a column in the transient table.

    Lines whose value is not found in the referential are reported with ``error_type``.
    NULL values are ignored (required-ness is checked elsewhere).

    If the destination column is an array (multiple-value field, e.g. ``integer[]``), each
    element of the array is checked: the line is reported (once) if at least one of its
    elements is not found in the referential. NULL or empty arrays are ignored.
    For example, with ``check_cd_nom`` on a ``cd_nom`` array, ``{60612, 67111}`` is valid,
    ``{60612, -1}`` is reported (-1 is not in Taxref) and ``{-1, -2}`` is reported once.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    field : BibFields
        The field to check.
    reference_field : sa.Column
        The column of the referential the values must match.
    error_type : str
        The type of error encountered.
    reference_table : Optional[sa.Table], optional
        The reference table (or join) to check. If not provided, it will be inferred from the
        reference_field.
    """
    transient_table = imprt.destination.get_transient_table()
    dest_field = transient_table.c[field.dest_field]
    if reference_table is None:
        reference_table = reference_field.class_
    if is_array_field(transient_table, field):
        # One row per array element, through a lateral unnest() of the array column
        values = (
            sa.func.unnest(dest_field).table_valued("value").render_derived(name="values").lateral()
        )
        checked_value = values.c.value
        source = join(transient_table, values, sa.true())
    else:
        checked_value = dest_field
        source = transient_table
    # We outerjoin the referential, and select rows where there is a value in synthese field
    # but no value in referential, which means no value in the referential matched synthese field.
    cte = (
        select(transient_table.c.line_no)
        .distinct()
        .select_from(
            join(
                source,
                reference_table,
                checked_value == reference_field,
                isouter=True,
            )
        )
        .where(transient_table.c.id_import == imprt.id_import)
        .where(checked_value != None)
        .where(reference_field == None)
        .cte("invalid_ref")
    )
    report_erroneous_rows(
        imprt,
        entity,
        error_type=error_type,
        error_column=field.name_field,
        whereclause=transient_table.c.line_no == cte.c.line_no,
    )


def check_cd_nom(
    imprt: TImports, entity: Entity, field: BibFields, list_id: Optional[int] = None
) -> None:
    """
    Check the existence of a cd_nom in the Taxref referential.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    field : BibFields
        The field to check.
    list_id : Optional[int], optional
        The list to filter on, by default None.

    """
    # Filter out on a taxhub list if provided
    if list_id is not None:
        reference_table = join(
            Taxref,
            cor_nom_liste,
            sa.and_(cor_nom_liste.c.id_liste == list_id, cor_nom_liste.c.cd_nom == Taxref.cd_nom),
        )
    else:
        reference_table = Taxref
    check_referential(
        imprt,
        entity,
        field,
        Taxref.cd_nom,
        ImportCodeError.CD_NOM_NOT_FOUND,
        reference_table=reference_table,
    )


def check_cd_hab(imprt: TImports, entity: Entity, field: BibFields) -> None:
    """
    Check the existence of a cd_hab in the Habref referential.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    field : BibFields
        The field to check.

    """
    check_referential(imprt, entity, field, Habref.cd_hab, ImportCodeError.CD_HAB_NOT_FOUND)


def generate_altitudes(
    imprt: TImports,
    geom_local_field: BibFields,
    alt_min_field: BibFields,
    alt_max_field: BibFields,
) -> None:
    """
    Generate the altitudes based on geomatries, and given altitues in an import.

    Parameters
    ----------
    imprt : TImports
        The import to generate altitudes for.
    geom_local_field : BibFields
        The field representing the geometry in the destination import's transient table.
    alt_min_field : BibFields
        The field representing the minimum altitude in the destination import's transient table.
    alt_max_field : BibFields
        The field representing the maximum altitude in the destination import's transient table.

    """
    transient_table = imprt.destination.get_transient_table()
    geom_col = geom_local_field.dest_field
    altitudes = (
        select(
            column("altitude_min"),
            column("altitude_max"),
        )
        .select_from(func.ref_geo.fct_get_altitude_intersection(transient_table.c[geom_col]))
        .lateral("altitudes")
    )
    cte = (
        select(
            transient_table.c.id_import,
            transient_table.c.line_no,
            altitudes.c.altitude_min,
            altitudes.c.altitude_max,
        )
        .select_from(transient_table.join(altitudes, sa.true()))
        .where(transient_table.c.id_import == imprt.id_import)
        .where(transient_table.c[geom_col] != None)
        .where(
            sa.or_(
                transient_table.c[alt_min_field.source_field] == None,
                transient_table.c[alt_max_field.source_field] == None,
            )
        )
        .cte("cte")
    )
    stmt = (
        update(transient_table)
        .where(transient_table.c.id_import == cte.c.id_import)
        .where(transient_table.c.line_no == cte.c.line_no)
        .values(
            {
                transient_table.c[alt_min_field.dest_field]: sa.case(
                    (
                        transient_table.c[alt_min_field.source_field] == None,
                        cte.c.altitude_min,
                    ),
                    else_=transient_table.c[alt_min_field.dest_field],
                ),
                transient_table.c[alt_max_field.dest_field]: sa.case(
                    (
                        transient_table.c[alt_max_field.source_field] == None,
                        cte.c.altitude_max,
                    ),
                    else_=transient_table.c[alt_max_field.dest_field],
                ),
            }
        )
    )
    db.session.execute(stmt)


def check_duplicate_uuid(imprt: TImports, entity: Entity, uuid_field: BibFields):
    """
    Check if there is already a record with the same uuid in the transient table. Include an error in the report for each entry with a uuid dupplicated.

    Parameters
    ----------
    imprt : Import
        The import to check.
    entity : Entity
        The entity to check.
    uuid_field : BibFields
        The field to check.
    """
    transient_table = imprt.destination.get_transient_table()
    uuid_col = transient_table.c[uuid_field.dest_field]
    duplicates = get_duplicates_query(
        imprt,
        uuid_col,
        whereclause=sa.and_(
            transient_table.c[entity.validity_column].isnot(None),
            uuid_col != None,
        ),
    )
    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.DUPLICATE_UUID,
        error_column=uuid_field.name_field,
        whereclause=(transient_table.c.line_no == duplicates.c.lines),
    )


def report_existing_entities(
    imprt: TImports,
    entity: Entity,
    field: BibFields,
    error_type: str,
    from_source: bool = False,
    match_fields: Iterable[BibFields] = (),
    id_imports: Optional[Collection[int]] = None,
) -> None:
    """
    Report the rows of an entity whose value of ``field`` already exists in the destination
    table of the entity.

    Only rows whose entity validity is True are reported. With a ``WARNING`` level error type
    (e.g. ``SKIP_EXISTING_UUID``), their validity is set to None (the entity is not imported);
    with an ``ERROR`` level one (e.g. ``EXISTING_UUID``), it is set to False.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    field : BibFields
        The field identifying the entity (e.g. its UUID or its source identifier), compared
        with the same column of the destination table.
    error_type : str
        The error type to report (see ``ImportCodeError``).
    from_source : bool, optional
        Compare the *source* column (raw file value, as text, lower-cased and trimmed) instead
        of the destination column, by default False. It allows to run the check before the
        dataframe checks, while the destination column is not filled yet.
    match_fields : Iterable[BibFields], optional
        Fields whose value must also be equal in the transient and destination tables (e.g.
        the dataset), by default none.
    id_imports : Collection[int], optional
        Restrict the destination rows to those inserted by these imports (``id_import``), by
        default all the rows.
    """
    transient_table = imprt.destination.get_transient_table()
    dest_table = entity.get_destination_table()

    if from_source:
        # Source values are not cast yet: compare them as (normalized) text
        condition = sa.func.lower(sa.func.btrim(transient_table.c[field.source_column])) == sa.cast(
            dest_table.c[field.dest_field], sa.Text
        )
    else:
        condition = transient_table.c[field.dest_column] == dest_table.c[field.dest_field]
    conditions = [condition, transient_table.c[entity.validity_column].is_(True)]
    conditions += [
        transient_table.c[match_field.dest_column] == dest_table.c[match_field.dest_field]
        for match_field in match_fields
    ]
    if id_imports is not None:
        conditions.append(dest_table.c.id_import.in_(id_imports))

    report_erroneous_rows(
        imprt,
        entity,
        error_type=error_type,
        error_column=field.name_field,
        whereclause=sa.and_(*conditions),
        level_validity_mapping={"ERROR": False, "WARNING": None},
    )


def check_existing_uuid(
    imprt: TImports,
    entity: Entity,
    uuid_field: BibFields,
    id_dataset_field: BibFields = None,
    skip=False,
    from_source=False,
):
    """
    Check if there is already a record with the same uuid in the destination table.

    Include an error in the report for each existing uuid in the destination table.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    uuid_field : BibFields
        The field to check.
    id_dataset_field : BibFields, optional
        If defined, the uuid existence is checked for the given dataset. Otherwise, it is
        checked globally. Not supported with ``from_source``.
    skip : bool, optional
        Raise SKIP_EXISTING_UUID instead of EXISTING_UUID and set row validity to None
        (do not import), by default False.
    from_source : bool, optional
        Compare the *source* column (raw file value, as text) instead of the destination
        column, by default False. This allows the check to be run before the dataframe checks,
        while the destination column is not filled yet (e.g. to skip rows that only reference
        an existing parent entity before checking their values).

    Raises
    ------
    ValueError
        If both ``from_source`` and ``id_dataset_field`` are given.
    """
    if from_source and id_dataset_field is not None:
        raise ValueError("id_dataset_field is not supported with from_source")
    report_existing_entities(
        imprt,
        entity,
        uuid_field,
        error_type=(ImportCodeError.SKIP_EXISTING_UUID if skip else ImportCodeError.EXISTING_UUID),
        from_source=from_source,
        match_fields=[id_dataset_field] if id_dataset_field else [],
    )


def skip_existing_entities_from_source_id(imprt: TImports, entity: Entity) -> None:
    """
    Skip (do not import) the entities already inserted in the destination by the imports
    declared with ``match_existing_entities_in_imports``, matched on their source identifier
    (``ImportActions.get_source_identifier_field``, e.g. ``id_station_source``).

    Rows of ``entity`` whose source identifier exists in the destination table among rows of
    those imports get their validity set to None and a ``SKIP_EXISTING_ENTITY`` warning, as
    ``check_existing_uuid(..., skip=True)`` does for UUIDs (with ``SKIP_EXISTING_UUID``).
    Their children on the same line can then be attached to the existing entity by
    ``set_id_parent_from_destination``.

    Outside of ``match_existing_entities_in_imports``, or when the entity has no source
    identifier, this function does nothing: source identifiers are not unique across imports.
    Rows without a source identifier (field not mapped or empty) are never matched: each of
    them was its own entity in the original import.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.

    Notes
    -----
    It must run on cast values (after dataframe checks) and, when UUIDs are generated from
    the source identifier (``generate_missing_uuid_for_id_origin``), before this generation.
    """
    id_imports = get_imports_with_existing_entities()
    if not id_imports:
        return
    source_id_field = imprt.destination.actions.get_source_identifier_field(entity)
    if source_id_field is None:
        return
    report_existing_entities(
        imprt,
        entity,
        source_id_field,
        error_type=ImportCodeError.SKIP_EXISTING_ENTITY,
        id_imports=id_imports,
    )


def generate_missing_uuid_for_id_origin(
    imprt: TImports,
    uuid_field: BibFields,
    id_origin_field: BibFields,
):
    """
    Update records in the transient table where the uuid is None
    with a new UUID.
    Generate UUID in transient table when there are no UUID yet, but
    there are a id_origin.
    Ensure rows with same id_origin get the same UUID.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    uuid_field : BibFields
        The field to check.
    id_origin_field : BibFields
        Field used to generate the UUID
    """
    transient_table = imprt.destination.get_transient_table()
    cte_generated_uuid = (
        sa.select(
            transient_table.c[id_origin_field.source_column].label("id_source"),
            func.uuid_generate_v4().label("uuid"),
        )
        .group_by(transient_table.c[id_origin_field.source_column])
        .cte("cte_generated_uuid")
    )

    stmt = (
        update(transient_table)
        .values(
            {
                transient_table.c[uuid_field.dest_column]: cte_generated_uuid.c.uuid,
            }
        )
        .where(
            transient_table.c.id_import == imprt.id_import,
            transient_table.c[id_origin_field.source_column] == cte_generated_uuid.c.id_source,
            transient_table.c[uuid_field.source_column].is_(None),
        )
    )
    db.session.execute(stmt)


def generate_missing_uuid(
    imprt: TImports,
    entity: Entity,
    uuid_field: BibFields,
    whereclause: Any = None,
):
    """
    Update records in the transient table where the UUID is None
    with a new UUID.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    uuid_field : BibFields
        The field to check.
    """

    transient_table = imprt.destination.get_transient_table()
    stmt = (
        update(transient_table)
        .values(
            {
                transient_table.c[uuid_field.dest_field]: func.uuid_generate_v4(),
            }
        )
        .where(
            transient_table.c.id_import == imprt.id_import,
            transient_table.c[entity.validity_column].is_not(None),
            sa.and_(
                transient_table.c[uuid_field.source_column].is_(None),
                transient_table.c[uuid_field.dest_column].is_(None),
            ),
        )
    )
    if whereclause is not None:
        stmt = stmt.where(whereclause)
    db.session.execute(stmt)


def check_duplicate_source_pk(
    imprt: TImports,
    entity: Entity,
    field: BibFields,
) -> None:
    """
    Check for duplicate source primary keys in the transient table of an import.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    field : BibFields
        The field to check.
    """
    transient_table = imprt.destination.get_transient_table()
    dest_col = transient_table.c[field.dest_column]
    duplicates = get_duplicates_query(
        imprt,
        dest_col,
        whereclause=sa.and_(
            transient_table.c[entity.validity_column].isnot(None),
            dest_col != None,
        ),
    )
    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.DUPLICATE_ENTITY_SOURCE_PK,
        error_column=field.name_field,
        whereclause=(transient_table.c.line_no == duplicates.c.lines),
    )


def check_dates(
    imprt: TImports,
    entity: Entity,
    date_min_field: BibFields = None,
    date_max_field: BibFields = None,
) -> None:
    """
    Check the validity of dates in the transient table of an import.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : TEntity
        The entity to check.
    date_min_field : BibFields, optional
        The field representing the minimum date.
    date_max_field : BibFields, optional
        The field representing the maximum date.

    """
    transient_table = imprt.destination.get_transient_table()
    today = date.today()
    if date_min_field:
        date_min_dest_col = transient_table.c[date_min_field.dest_field]
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DATE_MIN_TOO_HIGH,
            error_column=date_min_field.name_field,
            whereclause=(date_min_dest_col > today),
        )
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DATE_MIN_TOO_LOW,
            error_column=date_min_field.name_field,
            whereclause=(date_min_dest_col < date(1900, 1, 1)),
        )
    if date_max_field:
        date_max_dest_col = transient_table.c[date_max_field.dest_field]
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DATE_MAX_TOO_HIGH,
            error_column=date_max_field.name_field,
            whereclause=sa.and_(
                date_max_dest_col > today,
                date_min_dest_col <= today,
            ),
        )
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DATE_MAX_TOO_LOW,
            error_column=date_max_field.name_field,
            whereclause=(date_max_dest_col < date(1900, 1, 1)),
        )
    if date_min_field and date_max_field:
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DATE_MIN_SUP_DATE_MAX,
            error_column=date_min_field.name_field,
            whereclause=(date_min_dest_col > date_max_dest_col),
        )


def check_altitudes(
    imprt: TImports,
    entity: Entity,
    alti_min_field: BibFields = None,
    alti_max_field: BibFields = None,
) -> None:
    """
    Check the validity of altitudes in the transient table of an import.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : TEntity
        The entity to check.
    alti_min_field : BibFields, optional
        The field representing the minimum altitude.
    alti_max_field : BibFields, optional
        The field representing the maximum altitude.

    """
    transient_table = imprt.destination.get_transient_table()
    if alti_min_field:
        alti_min_name_field = alti_min_field.name_field
        alti_min_dest_col = transient_table.c[alti_min_field.dest_field]

    if alti_max_field:
        alti_max_dest_col = transient_table.c[alti_max_field.dest_field]

    if alti_min_field and alti_max_field:
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.ALTI_MIN_SUP_ALTI_MAX,
            error_column=alti_min_name_field,
            whereclause=(alti_min_dest_col > alti_max_dest_col),
        )


def check_depths(
    imprt: TImports,
    entity: Entity,
    depth_min_field: BibFields = None,
    depth_max_field: BibFields = None,
) -> None:
    """
    Check the validity of depths in the transient table of an import.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : TEntity
        The entity to check.
    depth_min_field : BibFields, optional
        The field representing the minimum depth.
    depth_max_field : BibFields, optional
        The field representing the maximum depth.

    """
    transient_table = imprt.destination.get_transient_table()
    if depth_min_field:
        depth_min_name_field = depth_min_field.name_field
        depth_min_dest_col = transient_table.c[depth_min_field.dest_field]
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.INVALID_INTEGER,
            error_column=depth_min_name_field,
            whereclause=(depth_min_dest_col < 0),
        )

    if depth_max_field:
        depth_max_name_field = depth_max_field.name_field
        depth_max_dest_col = transient_table.c[depth_max_field.dest_field]
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.INVALID_INTEGER,
            error_column=depth_max_name_field,
            whereclause=(depth_max_dest_col < 0),
        )

    if depth_min_field and depth_max_field:
        report_erroneous_rows(
            imprt,
            entity,
            error_type=ImportCodeError.DEPTH_MIN_SUP_ALTI_MAX,  # Yes, there is a typo in db... Should be "DEPTH_MIN_SUP_DEPTH_MAX"
            error_column=depth_min_name_field,
            whereclause=(depth_min_dest_col > depth_max_dest_col),
        )


def check_digital_proof_urls(imprt, entity, digital_proof_field):
    """
    Checks for valid URLs in a given column of a transient table.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : TEntity
        The entity to check.
    digital_proof_field : TField
        The field containing the URLs to check.
    """
    transient_table = imprt.destination.get_transient_table()
    digital_proof_dest_col = transient_table.c[digital_proof_field.dest_field]
    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.INVALID_URL_PROOF,
        error_column=digital_proof_field.name_field,
        whereclause=(
            sa.and_(
                digital_proof_dest_col is not None,
                digital_proof_dest_col.op("!~")(
                    r"^(?:(?:https?|ftp):\/\/)?[\w.-]+(?:\.[\w\.-]+)+[\w\-\._~:/?#[\]@!\$&'\(\)\*\+,;=.]+$"
                ),
            )
        ),
    )


# PostgreSQL functions accept at most 100 arguments
FUNCTION_MAX_ARGUMENTS = 100


def concat_columns(columns):
    """
    Build the concatenation of columns, whatever their number.

    Parameters
    ----------
    columns : list of sqlalchemy.Column
        The columns to concatenate.

    Returns
    -------
    sqlalchemy.sql.elements.ColumnElement
        ``concat(...)`` of the columns. Since PostgreSQL functions accept at most 100 arguments,
        more columns are concatenated by groups (``concat(concat(...), concat(...))``).
    """
    columns = list(columns)
    while len(columns) > FUNCTION_MAX_ARGUMENTS:
        columns = [
            func.concat(*columns[start : start + FUNCTION_MAX_ARGUMENTS])
            for start in range(0, len(columns), FUNCTION_MAX_ARGUMENTS)
        ]
    return func.concat(*columns)


def check_entity_data_consistency(imprt, entity, fields, grouping_field):
    """
    Checks for rows with the same uuid, but different contents,
    in the same entity. Used mainely for parent entities.
    Parameters
    ----------
    imprt : TImports
        The import to check.
    entity : Entity
        The entity to check.
    fields : BibFields
        The fields to check.
    grouping_field : BibFields
        The field to group identical rows.
    """
    transient_table = imprt.destination.get_transient_table()
    grouping_col = transient_table.c[grouping_field.source_field]

    # get duplicates rows in the transient_table
    duplicates = get_duplicates_query(
        imprt,
        grouping_col,
        whereclause=sa.and_(
            transient_table.c[entity.validity_column].is_not(None),
            grouping_col != None,
        ),
    )
    columns = [getattr(transient_table.c, field.source_column) for field in fields.values()]

    # hash the content of the entity to check for differences without
    # comparing each columns
    hashedRows = (
        select(
            transient_table.c.line_no.label("lines"),
            grouping_col.label("grouping_col"),
            func.md5(concat_columns(columns)).label("hashed"),
        )
        .where(transient_table.c.line_no == duplicates.c.lines)
        .where(transient_table.c.id_import == imprt.id_import)
        .alias("hashedRows")
    )

    # get the rows with differences

    erroneous = (
        select(hashedRows.c.grouping_col.label("grouping_col"))
        .group_by(hashedRows.c.grouping_col)
        .having(func.count(func.distinct(hashedRows.c.hashed)) > 1)
    ).cte()

    # note: rows are unidentified (None) instead of being marked as invalid (False) in order to avoid running checks
    report_erroneous_rows(
        imprt,
        entity,
        error_type=ImportCodeError.INCOHERENT_DATA,
        error_column=grouping_field.name_field,  # FIXME
        whereclause=(grouping_col == erroneous.c.grouping_col),
        level_validity_mapping={"ERROR": None},
    )


def disable_duplicated_rows(imprt, entity, fields, grouping_field):
    """
    When several rows have the same value in grouping field (typically UUID) field,
    first one is untouched but following rows have validity set to None (do not import).
    """
    transient_table = imprt.destination.get_transient_table()
    grouping_col = transient_table.c[grouping_field.source_field]

    duplicates = (
        select(
            transient_table.c.line_no,
            func.row_number()
            .over(partition_by=grouping_col, order_by=transient_table.c.line_no)
            .label("row_number"),
        )
        .where(transient_table.c.id_import == imprt.id_import)
        .where(grouping_col.isnot(None))
        .where(transient_table.c[entity.validity_column].is_(True))
        .cte()
    )

    db.session.execute(
        sa.update(transient_table)
        .where(transient_table.c.id_import == imprt.id_import)
        .where(transient_table.c.line_no == duplicates.c.line_no)
        .where(duplicates.c.row_number > 1)  # keep first row
        .values({entity.validity_column: None})
    )


def generate_entity_id(
    imprt: TImports,
    entity: Entity,
    schema_name: str,
    table_name: str,
    uuid_field_name: str,
    id_field_name: str,
) -> None:
    """
    Generate the id for each new valid entity

    Parameters
    ----------
    imprt : TImports
        _description_
    entity : Entity
        entity
    """
    # Generate an id for the first occurence of each UUID
    transient_table = imprt.destination.get_transient_table()
    uuid_valid_cte = (
        sa.select(
            sa.distinct(transient_table.c[uuid_field_name]).label(uuid_field_name),
            sa.func.min(transient_table.c.line_no).label("line_no"),
            sa.func.nextval(f"{schema_name}.{table_name}_{id_field_name}_seq").label(
                "generated_id"
            ),
        )
        .where(transient_table.c.id_import == imprt.id_import)
        .where(transient_table.c[entity.validity_column].is_(True))
        .group_by(transient_table.c[uuid_field_name])
        .cte("uuid_valid_cte")
    )

    db.session.execute(
        sa.update(transient_table)
        .where(transient_table.c.id_import == imprt.id_import)
        .where(transient_table.c[entity.validity_column].is_(True))
        .where(transient_table.c[uuid_field_name] == uuid_valid_cte.c[uuid_field_name])
        .values({f"{id_field_name}": uuid_valid_cte.c.generated_id})
    )


def set_parent_id_from_line_no(
    imprt: TImports, entity: Entity, parent_line_no_field_name: str, parent_id_field_name: str
) -> None:
    """
    Set the parent id of each entity in the transient table using the line_no of the corresponding parent.

    Parameters
    ----------
    imprt : TImports
        The import object containing the destination.
    entity : Entity
        entity
    """
    transient_entity = imprt.destination.get_transient_table()
    transient_parent = aliased(transient_entity)
    db.session.execute(
        sa.update(transient_entity)
        .where(
            transient_entity.c.id_import == imprt.id_import,
            transient_entity.c[entity.validity_column].is_(True),
            transient_parent.c.id_import == imprt.id_import,
            transient_parent.c.line_no == transient_entity.c[parent_line_no_field_name],
        )
        .values({parent_id_field_name: transient_parent.c[parent_id_field_name]})
    )
