import typing

from sqlalchemy.inspection import inspect
from werkzeug.exceptions import Conflict

from sqlalchemy import (
    Integer,
    cast,
    delete,
    desc,
    func,
    insert,
    join,
    literal_column,
    select,
    case,
    true,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from geonature.utils.config import config

from geonature.utils.env import db
from geonature.core.imports.models import BibFields, Entity, TImports
from geonature.core.imports.utils import count_destination_rows
from pypnusershub.db.models import User


class ImportStatisticsLabels(typing.TypedDict):
    """Label of an import statistic, as displayed in the import report."""

    key: str
    value: str


class ImportInputUrl(typing.TypedDict):
    """Link to the page displaying the data imported in a destination."""

    url: str
    label: str


class ImportActions:
    @staticmethod
    def statistics_labels() -> typing.List[ImportStatisticsLabels]:
        """
        Return a list of key-value pairs describing the statistics of the import process.

        Returns
        -------
        list[ImportStatisticsLabels]
            A list of key-value pairs. Each key-value pair is a dictionary with two keys:
            'key' and 'value'. The 'key' key contains the label of the metric, the 'value'
            key contains the value of the metric.

        Raises
        ------
        NotImplementedError
            If the method is not implemented in the child class.
        """
        raise NotImplementedError

    @staticmethod
    def process_fields(destination, fields):
        """
        Process the given fields for the specified destination.

        Used for monitoring to replace monitoring configuration variables (e.g. __MODULE.ID_LIST_TAXONOMY) in field parameters.

        Parameters
        ----------
        destination : Any
            The destination object where fields are to be processed.
        fields : List[BibFields]
            A list of fields to be processed, originating from `bib_fields`.

        """

        pass  # because optional

    # NOTE The output of this method is NEVER used
    @staticmethod
    def preprocess_transient_data(imprt: TImports, df) -> None:
        """
        Preprocess the transient data for the given import.

        Parameters
        ----------
        imprt : TImports
            The import object containing metadata about the import process.
        df : pandas.DataFrame
            The DataFrame containing the transient data.

        Notes
        -----
        This method is responsible for performing any necessary data
        transformation on the transient data before it is controlled by `check_transient_data`
        imported into the destination database.

        The method is optional and can be omitted if no preprocessing is needed.
        """
        pass

    @staticmethod
    def check_transient_data(task, logger, imprt: TImports) -> None:
        """
        Validate and process the transient data for the given import.

        Parameters
        ----------
        task : Any
            The task object associated with the import process. Used by celery.
        logger : Any
            Logger instance for logging information during validation. Used by celery.
        imprt : TImports
            The import object containing metadata about the import process.

        Raises
        ------
        NotImplementedError
            If the method is not implemented.
        """

        raise NotImplementedError

    @staticmethod
    def import_data_to_destination(imprt: TImports) -> None:
        """
        Import data to the destination database for a given import.

        Parameters
        ----------
        imprt : TImports
            The import object containing information about the data to be imported.

        Notes
        -----
        The data to be imported is initially available in a transient table. This method
        processes and transfers the data from the transient table to the destination
        database.
        """

        raise NotImplementedError

    @staticmethod
    def compute_statistics(imprt: TImports) -> typing.Dict[str, typing.Any]:
        """
        Compute the destination-derived statistics of an import.

        Unlike ``import_count`` and ``nb_line_valid`` (computed from the transient table
        before insertion, see ``do_import_in_destination``), these statistics are computed
        from the destination tables, using the rows whose ``id_import`` is the one of the
        import. They can therefore be recomputed at any time after insertion (e.g. after
        lines have been added to an already finished import).

        Parameters
        ----------
        imprt : TImports
            The import whose statistics are computed.

        Returns
        -------
        dict[str, Any]
            The statistics, by default ``{"<entity code>_count": <number of rows>}`` for
            each entity of the destination. Override this method if the destination
            displays other statistics (see `statistics_labels`).

        Notes
        -----
        This method does not modify ``imprt.statistics``: the caller decides how to merge
        its result.
        """
        counts = count_destination_rows(imprt.destination, [imprt.id_import])[imprt.id_import]
        return {f"{entity_code}_count": count for entity_code, count in counts.items()}

    @staticmethod
    def get_dataset_transient_column_name() -> str:
        """
        Retrieves the name of the transient column associated with the dataset.

        Returns
        -------
        str
            Always returns "id_dataset" unless overridden.
        """
        return "id_dataset"

    @staticmethod
    def get_source_identifier_field(entity: Entity) -> typing.Optional[BibFields]:
        """
        Return the source identifier field of an entity of the destination.

        The source identifier of an entity is the field identifying it in the source data (e.g.
        ``id_station_source`` for an OccHab station) whose value is persisted in the entity's
        destination table. The entities inserted by the imports declared with
        ``match_existing_entities_in_imports`` are matched on it in the destination.

        Parameters
        ----------
        entity : Entity
            The entity.

        Returns
        -------
        BibFields, optional
            The field, or None if the entity has no source identifier (default).
        """
        return None

    @staticmethod
    def remove_data_from_destination(imprt: TImports) -> None:
        """
        Remove data from destination database for a given import.

        Parameters
        ----------
        imprt : TImports
            The import to remove data from.

        Notes
        -----
        This method is called when an import is deleted.
        It removes from the destination database all data that was created
        by the import.

        If a child entity (e.g. Habitat) was created later on an imported
        parent entity (e.g. Station), deleting the imported entity will
        be refused !
        """
        entities = db.session.scalars(
            select(Entity)
            .where(Entity.destination == imprt.destination)
            .order_by(desc(Entity.order))
        ).all()
        for entity in entities:
            parent_table = entity.get_destination_table()
            if entity.childs:
                for child in entity.childs:
                    child_table = child.get_destination_table()
                    (parent_pk,) = inspect(parent_table).primary_key.columns
                    (child_pk,) = inspect(child_table).primary_key.columns
                    # Looking for parent rows belonging to this import with child rows
                    # not belonging to this import.
                    # We use is_distinct_from to match rows with NULL id_import.
                    query = (
                        select(parent_pk, func.array_agg(child_pk))
                        .select_from(parent_table.join(child_table))
                        .where(
                            parent_table.c.id_import == imprt.id_import,
                            child_table.c.id_import.is_distinct_from(imprt.id_import),
                        )
                        .group_by(parent_pk)
                    )
                    orphans = db.session.execute(query).fetchall()
                    if orphans:
                        description = "L’import ne peut pas être supprimé car cela provoquerai la suppression de données ne provenant pas de cet import :"
                        description += "<ul>"
                        for id_parent, ids_child in orphans:
                            description += f"<li>{entity.label} {id_parent} : {child.label}s {*ids_child, }</li>"
                        description += "</ul>"
                        raise Conflict(description)
            db.session.execute(
                delete(parent_table).where(parent_table.c.id_import == imprt.id_import)
            )

    @staticmethod
    def report_plot(imprt: TImports):
        """
        Generate the report plot for the given import. The plot must be realized using the Bokeh library.
        Plot must be return as JSON using the Bokeh `json_item` function.

        Parameters
        ----------
        imprt : TImports
            The import object containing information about the import process.

        Returns
        -------
        plot : StandaloneEmbedJson
            The standalone embed json data for the report plot.

        Notes
        -----
        The report plot is a visualization of the imported data. It is used
        to provide a quick overview of the import data to the user.
        """
        raise NotImplementedError

    @staticmethod
    def compute_bounding_box(imprt: TImports) -> None:
        """
        Calculate the bounding box for the imported data.

        Parameters
        ----------
        imprt : TImports
            The import object containing information about the import process.

        Notes
        -----
        This method calculates the smallest polygon (bounding box) that contains all the
        geographic data imported. The bounding box is to be displayed in the import report
        once all data has been validated.
        """

        raise NotImplementedError

    @staticmethod
    def is_observer_mapping_enabled() -> bool:
        """
        Check if observer mapping is a allowed for the current destination.

        If not overridden, is_observer_mapping_enabled returns the value
        of ALLOW_USER_MAPPING in the configuration file, which is True by default.

        Returns
        -------
        bool
            True if observer mapping is enabled
        """
        return config["IMPORT"]["ALLOW_USER_MAPPING"]

    @staticmethod
    def bind_matched_observers(
        imprt: TImports,
        model,
        model_user_column: str,
        model_id_column: str,
        correspondence_model,
        correspondence_model_columns: typing.List[str],
    ) -> None:

        def gettattr_(obj, attr):
            if hasattr(obj, "c"):
                return getattr(obj.c, attr)
            return getattr(obj, attr)

        observers_jsonb = (
            func.jsonb_each(TImports.observermapping.cast(JSONB))
            .table_valued("key", "value")
            .alias("observer_jsonb")
        )

        observer_mapping = (
            select(
                literal_column("observer_jsonb.key").label("observer_string"),
                cast(literal_column("(observer_jsonb.value->>'id_role')"), Integer).label(
                    "id_role"
                ),
            )
            .select_from(join(TImports, observers_jsonb, true()))
            .where(TImports.id_import == imprt.id_import)
            .cte("observer_mapping")
        )
        separators = config["IMPORT"]["OBSERVER_FIELD_SEPARATORS"]
        field_separators_as_regexp = rf"[{''.join(separators)}]+"
        model_observers = (
            select(
                gettattr_(model, model_id_column).label(model_id_column),
                func.trim(
                    func.regexp_split_to_table(
                        gettattr_(model, model_user_column), field_separators_as_regexp
                    )
                ).label("observer_string"),
            )
            .where(gettattr_(model, "id_import") == imprt.id_import)
            .cte("model_observers")
        )

        matched_observers = (
            select(
                model_observers.c[model_id_column],
                observer_mapping.c.id_role,
                case(
                    (
                        User.nom_complet != "",
                        User.nom_complet,
                    ),  # Null is associated to "" since it's a string...
                    else_=model_observers.c.observer_string,
                ).label("observer_display_name"),
            )
            .select_from(model_observers)
            .join(
                observer_mapping,
                observer_mapping.c.observer_string == model_observers.c.observer_string,
                isouter=True,
            )
            .join(User, User.id_role == observer_mapping.c.id_role, isouter=True)
            .where(model_observers.c[model_id_column] != None)
            .subquery("matched_observers")
        )

        aggregated_observers = db.session.execute(
            select(
                matched_observers.c[model_id_column],
                func.string_agg(matched_observers.c.observer_display_name, ", "),
            )
            .select_from(matched_observers)
            .group_by(matched_observers.c[model_id_column])
        ).all()

        ## Insert into corresponding table
        insert_stmt = insert(correspondence_model).from_select(
            names=correspondence_model_columns,
            select=select(
                *[getattr(matched_observers.c, col) for col in correspondence_model_columns]
            )
            .select_from(matched_observers)
            .where(matched_observers.c.id_role != None)
            .distinct(),
        )

        db.session.execute(insert_stmt)
        # Correct observers_txt column if non mapped observers still exists

        for model_id, observers_text in aggregated_observers:
            db.session.execute(
                update(model)
                .where(gettattr_(model, model_id_column) == model_id)
                .values({model_user_column: observers_text})
            )
