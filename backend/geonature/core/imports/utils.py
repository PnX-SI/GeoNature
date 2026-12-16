import os
from io import BytesIO, TextIOWrapper
import csv
import json
from enum import IntEnum
from datetime import datetime, timedelta
from math import ceil
from typing import (
    IO,
    Any,
    Collection,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Set,
    Tuple,
    Union,
)

from flask import current_app, render_template
from pypnusershub.db.models import User
import sqlalchemy as sa
from sqlalchemy import func, select, delete
from chardet.detector import UniversalDetector

from sqlalchemy.sql.expression import select, insert
import pandas as pd
import numpy as np
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from werkzeug.exceptions import BadRequest
from geonature.utils.env import db

from geonature.utils.sentry import start_sentry_child
from geonature.core.imports.models import (
    BibFields,
    Destination,
    Entity,
    ImportUserError,
    TImports,
)


class ImportStep(IntEnum):
    UPLOAD = 1
    DECODE = 2
    LOAD = 3
    PREPARE = 4
    IMPORT = 5


generated_fields = {
    "datetime_min": "date_min",
    "datetime_max": "date_max",
}


def get_destination_entities(destination: Destination) -> List[Entity]:
    """
    Return the entities of a destination, ordered by ``Entity.order`` (parents first).

    Parameters
    ----------
    destination : Destination
        The destination.

    Returns
    -------
    list of Entity
    """
    return db.session.scalars(
        select(Entity).where(Entity.destination == destination).order_by(Entity.order)
    ).all()


def count_destination_rows(
    destination: Destination, id_imports: Collection[int]
) -> Dict[int, Dict[str, int]]:
    """
    Count the rows of some imports in the destination table of each entity.

    Parameters
    ----------
    destination : Destination
        Destination of the imports.
    id_imports : Collection[int]
        Ids of the imports (of this destination).

    Returns
    -------
    dict of int to dict of str to int
        ``{id_import: {entity_code: row_count}}``, with a (possibly zero) count for every
        given import and every entity of the destination (in ``Entity.order``).

    Notes
    -----
    One grouped query per entity, whatever the number of imports.
    """
    id_imports = list(id_imports)
    entities = get_destination_entities(destination)
    counts = {id_import: {entity.code: 0 for entity in entities} for id_import in id_imports}
    if not id_imports:
        return counts
    for entity in entities:
        table = entity.get_destination_table()
        rows = db.session.execute(
            select(table.c.id_import, func.count())
            .where(table.c.id_import.in_(id_imports))
            .group_by(table.c.id_import)
        ).all()
        for id_import, row_count in rows:
            counts[id_import][entity.code] = row_count
    return counts


def get_transient_dataset_ids(imprt: TImports) -> List[int]:
    """
    Return the datasets of the transient rows of an import.

    Parameters
    ----------
    imprt : TImports
        The import.

    Returns
    -------
    list of int
        Distinct ids of the datasets (column
        ``ImportActions.get_dataset_transient_column_name``), sorted, without None.
    """
    destination = imprt.destination
    transient_table = destination.get_transient_table()
    dataset_column = transient_table.c[destination.actions.get_dataset_transient_column_name()]
    query = select(dataset_column).where(
        transient_table.c.id_import == imprt.id_import,
        dataset_column.isnot(None),
    )
    return list(db.session.scalars(query.distinct().order_by(dataset_column)))


def clean_import(imprt: TImports, step: ImportStep) -> None:
    """
    Clean an import at a specific step.

    Parameters
    ----------
    imprt : TImports
        The import to clean.
    step : ImportStep
        The step at which to clean the import.

    """
    imprt.task_id = None
    if step <= ImportStep.UPLOAD:
        # source_file will be necessary overwritten
        # source_count will be necessary overwritten
        pass
    if step <= ImportStep.DECODE:
        imprt.columns = None
    if step <= ImportStep.LOAD:
        transient_table = imprt.destination.get_transient_table()
        stmt = delete(transient_table).where(transient_table.c.id_import == imprt.id_import)
        with start_sentry_child(op="task", description="clean transient data"):
            db.session.execute(stmt)
        imprt.source_count = None
        imprt.loaded = False
    if step <= ImportStep.PREPARE:
        with start_sentry_child(op="task", description="clean errors"):
            ImportUserError.query.filter(ImportUserError.imprt == imprt).delete()
        imprt.erroneous_rows = None
        imprt.processed = False
    if step <= ImportStep.IMPORT:
        imprt.date_end_import = None

        imprt.statistics = {"import_count": None}
        imprt.destination.actions.remove_data_from_destination(imprt)


def get_file_size(file_: IO) -> int:
    """
    Get the size of a file in bytes.

    Parameters
    ----------
    file_ : IO
        The file to get the size of.

    Returns
    -------
    int
        The size of the file in bytes.

    """
    current_position = file_.tell()
    file_.seek(0, os.SEEK_END)
    size = file_.tell()
    file_.seek(current_position)
    return size


def detect_encoding(file_: IO) -> str:
    """
    Detects the encoding of a file.

    Parameters
    ----------
    file_ : IO
        The file to detect the encoding of.

    Returns
    -------
    str
        The detected encoding. If no encoding is detected, then "UTF-8" is returned.

    """
    begin = datetime.now()
    max_duration = timedelta(
        seconds=current_app.config["IMPORT"]["MAX_ENCODING_DETECTION_DURATION"]
    )
    position = file_.tell()
    file_.seek(0)
    detector = UniversalDetector()
    for row in file_:
        detector.feed(row)
        if detector.done or (datetime.now() - begin) > max_duration:
            break
    detector.close()
    file_.seek(position)
    return detector.result["encoding"] or "UTF-8"


def detect_separator(file_: IO, encoding: str) -> Optional[str]:
    """
    Detects the delimiter used in a CSV file.

    Parameters
    ----------
    file_ : IO
        The file object to detect the delimiter of.
    encoding : str
        The encoding of the file.

    Returns
    -------
    Optional[str]
        The delimiter used in the file, or None if no delimiter is detected.

    Raises
    ------
    BadRequest
        If the file starts with no column names.

    """
    position = file_.tell()
    file_.seek(0)
    try:
        sample = file_.readline().decode(encoding)
    except UnicodeDecodeError:
        # encoding is likely to be detected encoding, so prompt to errors
        return None
    if sample == "\n":  # files that do not start with column names
        raise BadRequest("File must start with columns")
    dialect = csv.Sniffer().sniff(sample)
    file_.seek(position)
    return dialect.delimiter


def preprocess_value(
    imprt: TImports,
    dataframe: pd.DataFrame,
    field: BibFields,
    source_col: Optional[Union[str, List[str]]],
    constant_value: Optional[Any],
) -> pd.Series:
    """
    Preprocesses values in a DataFrame depending if the field contains multiple values (e.g. additional_data) or not.

    Parameters
    ----------
    dataframe : pd.DataFrame
        The DataFrame to preprocess the value of.
    field : BibFields
        The field to preprocess.
    source_col : str
        The column to preprocess.

    Returns
    -------
    pd.Series
        The preprocessed value.

    """
    col_name = None  # if dest column changed
    col_value = None

    def build_additional_data(columns: dict):
        try:
            constant_values = json.loads(constant_value)
        except Exception:
            constant_values = {}
        result = {}
        for key, value in columns.items():
            column_constant_value = constant_values.get(key, None)
            if column_constant_value is not None:
                value = column_constant_value
            if value is None:
                continue
            try:
                value = json.loads(value)
                assert type(value) is dict
            except Exception:
                value = {key: value}
            result.update(value)
        return result

    if field.multi:
        # multi --> muliple column from source_file to single column in dest
        assert type(source_col) is list
        for col in source_col:
            if col not in dataframe.columns:
                dataframe[col] = None
        col_value = dataframe[source_col].apply(build_additional_data, axis=1)
    else:
        source_field = source_col if source_col is not None else field.source_field

        if source_field not in dataframe.columns:
            dataframe[source_field] = None
        col_value = dataframe[source_field]

        if constant_value is not None:
            ## Dealing with special case of observers field
            if field.type_field == "observers":
                transient_table = imprt.destination.get_transient_table()
                type_dest_col = transient_table.c[field.dest_column].type
                if not isinstance(constant_value, list):  # constant is an array of user(dict)
                    constant_value = [constant_value]
                if isinstance(type_dest_col, ARRAY):
                    constant_value = [role["id_role"] for role in constant_value]
                elif isinstance(type_dest_col, JSONB) or isinstance(type_dest_col, db.JSON):
                    constant_value = constant_value[0]
                elif isinstance(type_dest_col, db.Integer):
                    constant_value = constant_value[0]["id_role"]
                else:
                    constant_value = constant_value[0]["nom_complet"]
                col_name = field.dest_field
            elif isinstance(constant_value, list) and field.source_field:
                # Multiple values given as constant (e.g. multiple nomenclatures): kept as is
                # in a JSON source column, otherwise stored as comma separated values.
                transient_table = imprt.destination.get_transient_table()
                source_type = transient_table.c[field.source_field].type
                if not isinstance(source_type, (JSONB, db.JSON)):
                    constant_value = ", ".join(str(value) for value in constant_value)
            col_value = pd.Series([constant_value] * len(dataframe))

    return col_name, col_value


def read_import_file(imprt: TImports, chunksize: int = 10000) -> Iterator[pd.DataFrame]:
    """
    Read the source file of an import by chunks.

    Parameters
    ----------
    imprt : TImports
        The import whose source file is read.
    chunksize : int, optional
        Maximum number of rows per chunk, by default 10000.

    Yields
    ------
    pd.DataFrame
        A chunk of the source file, with ``imprt.columns`` as columns, all values as
        strings (empty values are kept as empty strings), and the line number in the
        file as index (the header is line 1, so the first data line is line 2).
    """
    csvfile = TextIOWrapper(BytesIO(imprt.source_file), encoding=imprt.encoding)
    reader = pd.read_csv(
        csvfile,
        delimiter=imprt.separator,
        header=0,
        names=imprt.columns,
        index_col=False,
        dtype="str",
        na_filter=False,
        iterator=True,
        chunksize=chunksize,
    )
    for chunk in reader:
        # chunk.index is continuous across chunks and starts at 0:
        # + 1 for the header, + 1 to start line numbers at 1
        chunk.index = chunk.index + 2
        yield chunk


def insert_import_data_in_transient_table(
    imprt: TImports,
    chunks: Optional[Iterable[pd.DataFrame]] = None,
) -> int:
    """
    Insert the data from the import file into the transient table.

    Parameters
    ----------
    imprt : TImports
        current import
    chunks : Optional[Iterable[pd.DataFrame]], optional
        Source of the rows to insert, by default the chunks of the import source file
        (see `read_import_file`). Each DataFrame must have ``imprt.columns`` as columns
        and the line number of each row in the source file as index (it is stored as
        ``line_no`` in the transient table).

    Returns
    -------
    int
        The number of data lines read from the source, i.e. the last line number seen
        minus one (the header line), 0 if the source contains no data line.
    """
    transient_table = imprt.destination.get_transient_table()

    columns = imprt.columns
    fieldmapping, used_columns = build_fieldmapping(imprt, columns)
    extra_columns = set(columns) - set(used_columns)

    if chunks is None:
        chunks = read_import_file(imprt)

    source_count = 0
    for chunk in chunks:
        if chunk.empty:
            continue
        source_count = max(source_count, int(chunk.index.max()) - 1)  # - 1 for the header

        # not inplace: chunk may be a filtered slice, and is modified by preprocess_value
        chunk = chunk.replace({"": None})
        data = {
            "id_import": np.full(len(chunk), imprt.id_import),
            "line_no": chunk.index.to_numpy(),
        }

        for dest_field, mapping in fieldmapping.items():
            col, processed_data = preprocess_value(
                imprt,
                chunk,
                mapping["field"],
                mapping.get("column_src", None),
                mapping.get("constant_value", None),
            )
            data.update({dest_field: processed_data})
            if col and col != dest_field:

                data.update({col: processed_data})

        # XXX keep extra_fields in t_imports_synthese? or add config argument?
        if extra_columns and "extra_fields" in transient_table.c:
            data.update(
                {
                    "extra_fields": chunk[list(extra_columns)].apply(
                        lambda cols: {k: v for k, v in cols.items()}, axis=1
                    ),
                }
            )

        # Align series on a 0-based index, as the other values of data are plain arrays
        data = {
            col: values.reset_index(drop=True) if isinstance(values, pd.Series) else values
            for col, values in data.items()
        }
        df = pd.DataFrame(data)

        imprt.destination.actions.preprocess_transient_data(imprt, df)

        records = df.to_dict(orient="records")
        db.session.execute(insert(transient_table).values(records))

    analyze_transient_table(imprt)

    return source_count


def analyze_transient_table(imprt: TImports) -> None:
    """
    Update the PostgreSQL statistics of the transient table of an import destination.

    Parameters
    ----------
    imprt : TImports
        The import whose data have just been loaded in the transient table.

    Notes
    -----
    The transient table is emptied at the end of each import, so its statistics often say it
    is empty (e.g. after an autovacuum) while thousands of rows have just been loaded. The
    query planner then chooses plans suited to an empty table (nested loops, no index), which
    makes the checks and the insertion queries (self-joins on the transient table) very slow.
    """
    transient_table = imprt.destination.get_transient_table()
    db.session.execute(
        sa.text(
            "ANALYZE {}".format(
                ".".join(
                    db.engine.dialect.identifier_preparer.quote(name)
                    for name in (transient_table.schema, transient_table.name)
                )
            )
        )
    )


def build_fieldmapping(
    imprt: TImports, columns: Iterable[Any]
) -> Tuple[Dict[str, Dict[str, Any]], List[str]]:
    """
    Build a dictionary that maps the source column names to the corresponding field and values.

    Parameters
    ----------
    imprt : TImports
        The import to check.
    columns : Iterable[Any]
        The columns to map.

    Returns
    -------
    tuple
        A tuple containing a dictionary that maps the source column names to the corresponding field and values,
        and a list of the used columns.

    """
    fields = BibFields.query.filter_by(destination=imprt.destination, autogenerated=False).all()
    fieldmapping = {}
    used_columns = []

    for field in fields:
        if field.name_field in imprt.fieldmapping:
            mapping = imprt.fieldmapping[field.name_field]
            column_src = mapping.get("column_src", None)
            constant_value = mapping.get("constant_value", None)
            if field.multi:
                correct = list(set(columns) & set(column_src))
                if len(correct) > 0:
                    if column_src is not None:
                        fieldmapping[field.source_column] = {
                            "field": field,
                            "column_src": correct,
                        }
                        used_columns.extend(correct)
                    elif constant_value is not None:
                        fieldmapping[field.source_column] = {
                            "field": field,
                            "constant_value": constant_value,
                        }
            else:
                if column_src is not None:
                    fieldmapping[field.source_column] = {
                        "field": field,
                        "column_src": column_src,
                    }
                    used_columns.append(column_src)
                elif constant_value is not None:
                    fieldmapping[field.source_column] = {
                        "field": field,
                        "constant_value": constant_value,
                    }

    return fieldmapping, used_columns


def load_transient_data_in_dataframe(
    imprt: TImports, entity: Entity, source_cols: list, offset: int = None, limit: int = None
):
    """
    Load data from the transient table into a pandas dataframe.

    Parameters
    ----------
    imprt : TImports
        The import to load.
    entity : Entity
        The entity to load.
    source_cols : list
        The columns to load from the transient table.
    offset : int, optional
        The number of rows to skip.
    limit : int, optional
        The maximum number of rows to load.

    Returns
    -------
    pandas.DataFrame
        The dataframe containing the loaded data.
    """
    transient_table = imprt.destination.get_transient_table()
    source_cols = ["id_import", "line_no", entity.validity_column] + source_cols
    stmt = (
        select(*[transient_table.c[col] for col in source_cols])
        .where(
            transient_table.c.id_import == imprt.id_import,
            transient_table.c[entity.validity_column].isnot(None),
        )
        .order_by(transient_table.c.line_no)
    )
    if offset is not None:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    records = db.session.execute(stmt).fetchall()
    df = pd.DataFrame.from_records(
        records,
        columns=source_cols,
    ).astype("object")
    return df


def update_transient_data_from_dataframe(
    imprt: TImports, entity: Entity, updated_cols: Set[str], dataframe: pd.DataFrame
):
    """
    Update the transient table with the data from the dataframe.

    Parameters
    ----------
    imprt : TImports
        The import to update.
    entity : Entity
        The entity to update.
    updated_cols : list
        The columns to update.
    df : pandas.DataFrame
        The dataframe to use for the update.

    Notes
    -----
    The dataframe must have the columns 'id_import' and 'line_no'.
    """
    if not updated_cols:
        return
    transient_table = imprt.destination.get_transient_table()
    updated_cols = ["id_import", "line_no"] + list(updated_cols)
    dataframe.replace({np.nan: None}, inplace=True)
    records = dataframe[updated_cols].to_dict(orient="records")
    if not records:
        return
    insert_stmt = pg_insert(transient_table)
    insert_stmt = insert_stmt.values(records).on_conflict_do_update(
        index_elements=updated_cols[:2],
        set_={col: insert_stmt.excluded[col] for col in updated_cols[2:]},
    )
    db.session.execute(insert_stmt)


def generate_pdf_from_template(template: str, data: Any) -> bytes:
    """
    Generate a PDF document from a template.

    Parameters
    ----------
    template : str
        The name of the template file to use.
    data : Any
        The data to pass to the template.

    Returns
    -------
    bytes
        The PDF document as bytes.
    """
    from weasyprint import HTML

    template_rendered = render_template(template, data=data)
    html_file = HTML(
        string=template_rendered,
        base_url=current_app.config["API_ENDPOINT"],
        encoding="utf-8",
    )
    return html_file.write_pdf()


def get_mapping_data(import_: TImports, entity: Entity):
    """
    Get the mapping data for a given import and entity.

    Parameters
    ----------
    import_ : TImports
        The import to get the mapping data for.
    entity : Entity
        The entity to get the mapping data for.

    Returns
    -------
    fields : dict
        A dictionary with the all fields associated with an entity (check gn_imports.bib_fields). This dictionary is keyed by the name field and valued by the corresponding BibField object.
    selected_fields : dict
        In the same format as fields, but only the fields contained in the mapping.
    source_cols : list
        List of fields to load in dataframe, mainly source column of non-nomenclature fields
    """
    fields = {ef.field.name_field: ef.field for ef in entity.fields}
    selected_fields = {
        field_name: fields[field_name]
        for field_name, mapping in import_.fieldmapping.items()
        if (
            mapping.get("column_src") in import_.columns
            or mapping.get("constant_value") is not None
        )
        and field_name in fields
    }
    source_cols = set()
    for field in selected_fields.values():
        # load source col of all non-nomenclature fields
        if field.mnemonique is None and field.source_field is not None:
            source_cols |= {field.source_field}
        # load source col of all mandatory fields
        if field.mandatory:
            source_cols |= {field.source_field}
        # load all selected field used in conditions
        conditions = set(field.mandatory_conditions or {}) | set(field.optional_conditions or {})
        if conditions:
            source_cols |= set(
                [selected_fields[f].source_field for f in conditions if f in selected_fields]
            )
    return fields, selected_fields, list(source_cols)


def get_required(import_: TImports, entity: Entity):
    fields, selected_fields, _ = get_mapping_data(import_, entity)
    required_columns = set([])
    for field, bib_field in fields.items():
        if bib_field.mandatory and field in selected_fields:
            required_columns.add(field)

    for field, bib_field in selected_fields.items():
        if all([field_name in selected_fields for field_name in bib_field.required_conditions]):
            required_columns.add(field)

    for field, bib_field in selected_fields.items():
        if all([field_name in selected_fields for field_name in bib_field.optional_conditions]):
            required_columns.remove(field)
    return required_columns


def get_not_nullable_columns(table: sa.Table) -> Set[str]:
    """
    Get the columns of a destination table which must be given a value on insert.

    Parameters
    ----------
    table : sqlalchemy.Table
        The destination table (e.g. ``Entity.get_destination_table()`` or a model
        ``__table__``).

    Returns
    -------
    set of str
        Names of the columns which are NOT NULL and have no default value (nor sequence), and are
        not part of the primary key. The constraints are read from the database schema since the
        models may declare a NOT NULL column as nullable.
    """
    inspector = sa.inspect(db.session.connection())
    primary_key = set(
        inspector.get_pk_constraint(table.name, schema=table.schema)["constrained_columns"]
    )
    return {
        column["name"]
        for column in inspector.get_columns(table.name, schema=table.schema)
        if not column["nullable"]
        and column["default"] is None
        and not column.get("identity")
        and column["name"] not in primary_key
    }


def get_line_no_batches(imprt: TImports, batch_size: int) -> List[Tuple[int, int]]:
    """
    Compute the line number ranges used to insert the transient data by batches.

    Parameters
    ----------
    imprt : TImports
        The import to insert in its destination.
    batch_size : int
        Number of lines per batch (``IMPORT.INSERT_BATCH_SIZE``).

    Returns
    -------
    list of tuple of int
        ``(min_line_no, max_line_no)`` ranges, to be used as
        ``min_line_no <= line_no < max_line_no``.

    Notes
    -----
    ``line_no`` is the line number in the imported file: the header is line 1, so data lines
    go from 2 to ``source_count + 1``. Ranges must therefore cover ``[0, source_count + 2)``,
    otherwise the last line(s) of the file are never inserted (e.g. when ``source_count`` is a
    multiple of ``batch_size``, or a multiple minus one).
    """
    last_line_no = (imprt.source_count or 0) + 1
    batch_count = max(1, ceil((last_line_no + 1) / batch_size))
    return [(batch * batch_size, (batch + 1) * batch_size) for batch in range(batch_count)]


def compute_bounding_box(
    imprt: TImports,
    geom_entity_code: str,
    geom_4326_field_name__transient: str,
    geom_4326_field_name__destination: str,
    *,
    child_entity_code: str = None,
    transient_where_clause=None,
    destination_where_clause=None,
):
    """
    Compute the bounding box of an entity with a geometry in the given import, based on its
    entities tree (e.g. Station -> Habitat; Site -> Visite -> Observation).

    Parameters
    ----------
    imprt : TImports
        The import to get the bounding box of.
    geom_entity_code : str
        The code of the entity that contains the geometry.
    geom_4326_field_name : str
        The name of the column in the geom entity table that contains the geometry.
    child_entity_code : str, optional
        The code of the last child entity (of the geom entity) to consider when computing the bounding box. If not given,
        bounding-box will be computed only on the geom entity.
    transient_where_clause : sqlalchemy.sql.elements.BooleanClauseList, optional
        A where clause to apply to the query when computing the bounding box of a processed import.
    destination_where_clause : sqlalchemy.sql.elements.BooleanClauseList, optional
        A where clause to apply to the query when computing the bounding box of a finished import.

    Returns
    -------
    valid_bbox : dict
        The bounding box of all entities in the given import, in GeoJSON format.
    """
    entity: Entity = db.session.execute(
        sa.select(Entity).filter_by(destination=imprt.destination, code=geom_entity_code)
    ).scalar_one()

    destination_table = entity.get_destination_table()
    transient_table = imprt.destination.get_transient_table()

    # If only one entity in an import destination
    if not child_entity_code:
        field = None
        if imprt.date_end_import:
            table = destination_table
            field = geom_4326_field_name__destination
        elif imprt.processed:
            table = transient_table
            field = geom_4326_field_name__transient
        else:
            return None

        assert field in table.columns
        query = select(func.ST_AsGeojson(func.ST_Extent(table.c[field]))).where(
            table.c.id_import == imprt.id_import
        )
        (valid_bbox,) = db.session.execute(query).fetchone()
        if valid_bbox:
            return json.loads(valid_bbox)
        return None

    child_entity: Entity = db.session.execute(
        sa.select(Entity).filter_by(destination=imprt.destination, code=child_entity_code)
    ).scalar_one()
    if not child_entity.is_descendant_of(entity):
        raise ValueError(
            f"Entity '{child_entity_code}' is not a descendant of entity '{geom_entity_code}'"
        )
    # Entities from the geom entity (excluded) down to the child entity (included),
    # e.g. [visit, observation] for site -> visit -> observation
    descendant_entities = [child_entity]
    for ancestor in child_entity.get_ancestors():
        if ancestor.id_entity == entity.id_entity:
            break
        descendant_entities.append(ancestor)
    descendant_entities.reverse()

    # When the import is finished
    if imprt.date_end_import:
        # Geom entity linked to the current import based on their children (or grand-children, etc.)
        # Each table is explicitly joined to its parent table: with more than two levels
        # (e.g. site -> visit -> observation), an implicit join is ambiguous.
        from_clause = destination_table
        parent_table = destination_table
        or_where_clause = []
        for descendant_entity in descendant_entities:
            ent_table = descendant_entity.get_destination_table()
            from_clause = from_clause.join(
                ent_table, sa.sql.util.join_condition(parent_table, ent_table)
            )
            parent_table = ent_table
            or_where_clause.append(ent_table.c.id_import == imprt.id_import)
        query = (
            sa.select(destination_table.c[geom_4326_field_name__destination].label("geom"))
            .select_from(from_clause)
            .where(sa.or_(*or_where_clause))
        )

        # Merge with geom entity with an id_import equal to the current import
        query = sa.union(
            query,
            sa.select(destination_table.c[geom_4326_field_name__destination].label("geom")).where(
                destination_table.c.id_import == imprt.id_import
            ),
        ).subquery()
        if destination_where_clause:
            query = query.where(destination_where_clause)

    # When the import is processed (data are check and prepared but not loaded in the destination)
    elif imprt.processed:
        transient_table = imprt.destination.get_transient_table()

        # query all existing entities'geom
        query = sa.select(
            destination_table.c[geom_4326_field_name__destination].label("geom")
        ).where(
            transient_table.c.id_import == imprt.id_import,  # basic !
            sa.and_(  # Check that no parent entity is invalid
                transient_table.c[descendant_entity.validity_column] != False
                for descendant_entity in descendant_entities
            ),
            transient_table.c[entity.validity_column]
            == None,  # Check that parent entity already exists in DB
            transient_table.c[entity.unique_column.dest_field]
            == destination_table.c[entity.unique_column.dest_field],  # for join
        )

        # UNION between existing geom in the DB and new entities'geom in the transient table
        query = sa.union(
            query,
            sa.select(transient_table.c[geom_4326_field_name__transient].label("geom")).where(
                sa.and_(
                    transient_table.c.id_import == imprt.id_import,
                    transient_table.c[entity.validity_column] == True,
                )
            ),
        ).subquery()

        if transient_where_clause:
            query = query.where(transient_where_clause)

    else:
        return None
    # Compute the bounding box using geom entities returned by the query
    statement = select(func.ST_AsGeojson(func.ST_Extent(query.c.geom)))
    (valid_bbox,) = db.session.execute(statement).fetchone()

    # If a valid bbox is found, return it
    if valid_bbox:
        return json.loads(valid_bbox)


def get_constant_value_from_mapping(mapping: Optional[dict], default_value: Any) -> Any:
    if mapping is None:
        return default_value
    return mapping.get("constant_value", default_value)
