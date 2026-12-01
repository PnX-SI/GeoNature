from geonature.core.imports.checks.errors import ImportCodeError
from geonature.core.imports.checks.sql.utils import report_erroneous_rows
from typing import List, Tuple

import sqlalchemy as sa

from geonature.utils.env import db

from geonature.core.imports.models import (
    Entity,
    EntityField,
    BibFields,
    TImports,
)

__all__ = ["init_rows_validity", "check_orphan_rows"]


def _get_mapped_and_constant_field_names(imprt: TImports) -> Tuple[List[str], List[str]]:
    """
    Split the fieldmapping of an import into mapped fields and constant fields.

    Parameters
    ----------
    imprt : TImports
        The import whose fieldmapping is split.

    Returns
    -------
    mapped_fields : list of str
        Names of the fields mapped to a column of the imported file. Multi-source fields
        are ignored for entity identification, but this is not an issue as rows with
        multi-entity fields only will raise an ORPHAN_ROW error.
    constant_fields : list of str
        Names of the fields filled with a constant value.
    """
    mapped_fields, constant_fields = [], []
    for field_name, source_field in imprt.fieldmapping.items():
        column_src = source_field.get("column_src", None)
        if not column_src:
            constant_fields.append(field_name)
        elif isinstance(column_src, list):
            mapped_fields.extend(set(column_src) & set(imprt.columns))
        elif column_src in imprt.columns:
            mapped_fields.append(field_name)
    return mapped_fields, constant_fields


def _select_entity_fields(
    entity: Entity, field_names: List[str], dataset_name_field: str, *, shared: bool
) -> sa.Select:
    """
    Build the query selecting, among some fields, those linked to an entity.

    Parameters
    ----------
    entity : Entity
        The entity the fields must be linked to.
    field_names : list of str
        Names of the candidate fields.
    dataset_name_field : str
        Name of the dataset field, always excluded (it is shared by every entity).
    shared : bool
        If False, select the fields linked to this entity *only*. If True, select the fields
        linked to this entity *and* to another one (e.g. the UUID of a parent entity).

    Returns
    -------
    sqlalchemy.Select
        The query selecting the matching ``BibFields``.
    """
    is_linked_to_other_entity = BibFields.entities.any(EntityField.entity != entity)
    return (
        sa.select(BibFields)
        .where(BibFields.name_field.in_(field_names))
        .where(BibFields.name_field != dataset_name_field)
        .where(BibFields.entities.any(EntityField.entity == entity))
        .where(is_linked_to_other_entity if shared else ~is_linked_to_other_entity)
    )


def _set_entity_valid(imprt: TImports, entity: Entity, *whereclause) -> None:
    """
    Set the validity of an entity to True in the rows of an import.

    Parameters
    ----------
    imprt : TImports
        The import whose transient rows are updated.
    entity : Entity
        The entity whose validity column is set.
    *whereclause
        Optional conditions restricting the updated rows (all rows of the import otherwise).
    """
    transient_table = imprt.destination.get_transient_table()
    db.session.execute(
        sa.update(transient_table)
        .where(transient_table.c.id_import == imprt.id_import, *whereclause)
        .values({entity.validity_column: True})
    )


def init_rows_validity(imprt: TImports, dataset_name_field: str = "id_dataset"):
    """
    Initialize the validity columns of the transient rows of an import.

    Validity columns are three-states:

    - None: the row does not contain data for the given entity
    - False: the row contains data for the given entity, but data are erroneous
    - True: the row contains data for the given entity, and data are valid

    Parameters
    ----------
    imprt : TImports
        The import whose rows are initialized.
    dataset_name_field : str, optional
        Name of the dataset field, ignored to identify entities (it is shared by every
        entity), by default "id_dataset".
    """
    transient_table = imprt.destination.get_transient_table()
    # Children first: when a child entity is referenced only, its ancestors are too
    entities = db.session.scalars(
        sa.select(Entity).filter_by(destination=imprt.destination).order_by(sa.desc(Entity.order))
    ).all()
    # Set validity=NULL (not participating in the entity) for all rows
    db.session.execute(
        sa.update(transient_table)
        .where(transient_table.c.id_import == imprt.id_import)
        .values({entity.validity_column: None for entity in entities})
    )
    mapped_fields, constant_fields = _get_mapped_and_constant_field_names(imprt)

    # Entities that rows only *reference* (existing in destination) instead of creating them
    referenced_only_entities = []
    for entity in entities:
        own_mapped_fields = db.session.scalars(
            _select_entity_fields(entity, mapped_fields, dataset_name_field, shared=False)
        ).all()

        # 1. A column of this entity is mapped: the rows filling it hold this entity
        if own_mapped_fields:
            _set_entity_valid(
                imprt,
                entity,
                sa.or_(
                    *(
                        sa.or_(
                            transient_table.c[field.source_column].isnot(None),
                            transient_table.c[field.dest_column].isnot(None),
                        )
                        for field in own_mapped_fields
                    )
                ),
            )
            continue

        # 2. The rows only reference existing entities: a column shared with another entity
        #    (typically the parent UUID) is mapped, or a descendant entity is itself referenced
        #    only (e.g. observations imported into an existing visit: the site of this visit
        #    obviously exists too). Constants must not turn every row into a new entity.
        is_shared_field_mapped = db.session.scalar(
            sa.exists(
                _select_entity_fields(entity, mapped_fields, dataset_name_field, shared=True)
            ).select()
        )
        if is_shared_field_mapped or any(
            other.is_descendant_of(entity) for other in referenced_only_entities
        ):
            referenced_only_entities.append(entity)
            continue

        # 3. The entity is entirely described by constants: every row holds it. Constants are
        #    the same for every row, so they cannot tell whether a given row holds data for
        #    this entity when some of its columns are mapped (case 1).
        has_own_constant_field = db.session.scalar(
            sa.exists(
                _select_entity_fields(entity, constant_fields, dataset_name_field, shared=False)
            ).select()
        )
        if has_own_constant_field:
            _set_entity_valid(imprt, entity)


def check_orphan_rows(imprt: TImports):
    transient_table = imprt.destination.get_transient_table()
    # TODO: handle multi-source fields
    # This is actually not a big issue as multi-source fields are unlikely to also be multi-entity fields.
    selected_fields_names = []
    for field_name, source_field in imprt.fieldmapping.items():
        column_src = source_field.get("column_src", None)
        if type(column_src) == list:
            selected_fields_names.extend(set(column_src) & set(imprt.columns))
        elif column_src in imprt.columns:
            selected_fields_names.append(field_name)
    # Select fields associated to multiple entities
    AllEntityField = sa.orm.aliased(EntityField)
    fields = (
        db.session.query(BibFields)
        .join(EntityField)
        .join(Entity)
        .order_by(Entity.order)  # errors are associated to the first Entity
        .filter(BibFields.name_field.in_(selected_fields_names))
        .join(AllEntityField, AllEntityField.id_field == BibFields.id_field)
        .group_by(BibFields.id_field, EntityField.id_field, Entity.id_entity)
        .having(sa.func.count(AllEntityField.id_entity) > 1)
        .all()
    )
    for field in fields:
        report_erroneous_rows(
            imprt,
            entity=None,  # OK because ORPHAN_ROW has only WARNING level
            error_type=ImportCodeError.ORPHAN_ROW,
            error_column=field.name_field,
            whereclause=sa.and_(
                transient_table.c[field.source_field].isnot(None),
                *[transient_table.c[col].is_(None) for col in imprt.destination.validity_columns],
            ),
        )


def check_mandatory_field(imprt, entity, field):
    transient_table = imprt.destination.get_transient_table()
    source_field = transient_table.c[field.source_column]
    whereclause = sa.and_(
        transient_table.c[entity.validity_column].isnot(None),
        source_field.is_(None),
    )
    report_erroneous_rows(
        imprt,
        entity=entity,
        error_type=ImportCodeError.MISSING_VALUE,
        error_column=field.name_field,
        whereclause=whereclause,
    )


# Currently not used as done during dataframe checks
def check_mandatory_fields(imprt, entity, fields):
    for field in fields.values():
        if not field.mandatory or not field.dest_field:
            continue
        check_mandatory_field(imprt, entity, field)
