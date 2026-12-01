from sqlalchemy import or_, select

from geonature.utils.env import db

from geonature.core.imports.models import ImportUserErrorType


def assert_import_errors(imprt, expected_errors, entity_code=None):
    """
    expected_errors must be a set of 4-elements tuples:
        (error_name: str, entity_code: str, error_column:str , error_rows: frozenset<int>)
    if entity_code is set, expected_errors must be a set of 3-elements tuples:
        (error_name: str, error_column:str , error_rows: frozenset<int>)
    """
    if entity_code is not None:
        expected_errors = {
            (error_name, entity_code, error_column, error_rows)
            for error_name, error_column, error_rows in expected_errors
        }
    errors = {
        (
            error.type.name,
            error.entity.code if error.entity else None,
            error.column,
            frozenset(error.rows or []),
        )
        for error in imprt.errors
    }
    assert errors == expected_errors
    expected_erroneous_rows = set()
    for error_type, _, _, rows in expected_errors:
        error_type = ImportUserErrorType.query.filter_by(name=error_type).one()
        if error_type.level == "ERROR":
            expected_erroneous_rows |= set(rows)
    if imprt.processed:
        assert set(imprt.erroneous_rows or []) == expected_erroneous_rows
    else:
        transient_table = imprt.destination.get_transient_table()
        stmt = (
            select(transient_table.c.line_no)
            .where(transient_table.c.id_import == imprt.id_import)
            .where(
                or_(*[transient_table.c[v] == False for v in imprt.destination.validity_columns])
            )
        )
        erroneous_rows = {line_no for line_no, in db.session.execute(stmt)}
        assert erroneous_rows == expected_erroneous_rows


# Batch sizes used to test the insertion of the transient data by batches, relative to
# the number of lines of the imported file (n). Data lines go from line_no 2 to n + 1, so
# "n" (source_count multiple of the batch size) and "n+1" (multiple minus one) used to leave
# the last line(s) of the file out of the insertion.
INSERT_BATCH_SIZES = ["n", "n+1", "2", "3"]


def get_insert_batch_size(batch_size: str, source_count: int) -> int:
    """
    Compute an insert batch size from its relative definition.

    Parameters
    ----------
    batch_size : str
        One of ``INSERT_BATCH_SIZES``: ``"n"`` and ``"n+1"`` are relative to the number of
        lines of the imported file, other values are absolute sizes.
    source_count : int
        Number of data lines of the imported file.

    Returns
    -------
    int
        The batch size.
    """
    if batch_size == "n":
        return source_count
    if batch_size == "n+1":
        return source_count + 1
    return int(batch_size)


def count_valid_entities(imprt, entities):
    """
    Count, in the transient table, the entities that should be inserted in the destination.

    Parameters
    ----------
    imprt : TImports
        A prepared (checked) import.
    entities : dict
        Mapping of entity code to the name of the column identifying an entity in the
        transient table (several rows may describe the same entity), or None to count the
        valid rows.

    Returns
    -------
    dict
        Mapping of entity code to the number of valid entities.
    """
    from sqlalchemy import distinct, func

    transient_table = imprt.destination.get_transient_table()
    counts = {}
    for entity_code, id_column in entities.items():
        validity_column = transient_table.c[f"{entity_code}_valid"]
        counted = (
            func.count(distinct(transient_table.c[id_column]))
            if id_column is not None
            else func.count()
        )
        counts[entity_code] = db.session.scalar(
            select(counted)
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import, validity_column.is_(True))
        )
    return counts
