from flask import Blueprint, Response, g, jsonify, request

from apptax.taxonomie.models import Taxref
from geonature.core.gn_meta.models import TDatasets
from geonature.core.gn_permissions.decorators import (
    login_required,
    permissions_required,
)
from geonature.core.gn_synthese.models import Synthese
from geonature.core.gn_synthese.utils.query_select_sqla import SyntheseQuery
from geonature.utils.env import DB, db
from utils_flask_sqla.response import json_resp

from sqlalchemy import distinct, func, select, inspect
from werkzeug.exceptions import BadRequest

statistics_routes = Blueprint("synthese_statistics", __name__)


@statistics_routes.route("/taxa_count", methods=["GET"])
@login_required
@json_resp
def get_taxa_count():
    """
    Get taxa count in synthese filtering with generic parameters

    .. :quickref: Synthese;

    Parameters
    ----------
    id_dataset: `int` (query parameter)

    Returns
    -------
    count: `int`:
        the number of taxon
    """
    params = request.args

    return db.session.scalar(
        select(func.count(distinct(Synthese.cd_nom))).where(
            Synthese.id_dataset == params["id_dataset"]
            if "id_dataset" in params
            else True
        )
    )


@statistics_routes.route("/observation_count", methods=["GET"])
@login_required
@json_resp
def get_observation_count():
    """
    Get observations found in a given dataset

    .. :quickref: Synthese;

    Parameters
    ----------
    id_dataset: `int` (query parameter)

    Returns
    -------
    count: `int`:
        the number of observation

    """
    params = request.args

    query = select(func.count(Synthese.id_synthese)).select_from(Synthese)

    if "id_dataset" in params:
        query = query.where(Synthese.id_dataset == params["id_dataset"])

    return DB.session.execute(query).scalar_one()


@statistics_routes.route("/observations_bbox", methods=["GET"])
@login_required
def get_bbox():
    """
    Get bbox of observations

    .. :quickref: Synthese;

    Parameters
    -----------
    id_dataset: int: (query parameter)

    Returns
    -------
        bbox: `geojson`:
            the bounding box in geojson
    """
    params = request.args

    query = select(func.ST_AsGeoJSON(func.ST_Extent(Synthese.the_geom_4326)))

    if "id_dataset" in params:
        query = query.where(Synthese.id_dataset == params["id_dataset"])
    if "id_source" in params:
        query = query.where(Synthese.id_source == params["id_source"])
    data = db.session.execute(query).one()
    if data and data[0]:
        return Response(data[0], mimetype="application/json")
    return "", 204


@statistics_routes.route("/observation_count_per_column/<column>", methods=["GET"])
@login_required
def observation_count_per_column(column):
    """
    Get observations count group by a given column

    This function was used to count observations per dataset,
    but this usage have been replaced by
    TDatasets.synthese_records_count.
    Remove this function as it is very inefficient?
    """
    if column not in inspect(Synthese).column_attrs:
        raise BadRequest(f"No column name {column} in Synthese")
    synthese_column = getattr(Synthese, column)
    stmt = (
        select(
            func.count(Synthese.id_synthese).label("count"),
            synthese_column.label(column),
        )
        .select_from(Synthese)
        .group_by(synthese_column)
    )
    return jsonify(DB.session.execute(stmt).fetchall())


@statistics_routes.route("/general_stats", methods=["GET"])
@permissions_required("R", module_code="SYNTHESE")
@json_resp
def general_stats(permissions):
    """Return stats about synthese.

    .. :quickref: Synthese;

        - nb of observations
        - nb of distinct species
        - nb of distinct observer
        - nb of datasets
    """
    datasets_query = (
        select(func.count("*"))
        .select_from(TDatasets)
        .where(TDatasets.filter_by_readable().whereclause)
    )
    nb_allowed_datasets = db.session.scalar(datasets_query)

    accessible_synthese_query = select(
        Synthese.id_synthese,
        Synthese.observers,
        Taxref.cd_ref,
    ).select_from(Synthese)
    accessible_synthese_query = accessible_synthese_query.outerjoin(
        Taxref,
        Taxref.cd_nom == Synthese.cd_nom,
    )

    synthese_query = SyntheseQuery(Synthese, accessible_synthese_query, {})
    synthese_query.filter_query_with_permissions(g.current_user, permissions)
    accessible_synthese = synthese_query.build_query().cte("accessible_synthese")

    stats_query = select(
        func.count(distinct(accessible_synthese.c.id_synthese)).label("nb_data"),
        func.count(distinct(accessible_synthese.c.cd_ref)).label("nb_species"),
        func.count(distinct(accessible_synthese.c.observers)).label("nb_observers"),
    )
    stats = db.session.execute(stats_query).one()

    data = {
        "nb_data": stats.nb_data,
        "nb_species": stats.nb_species,
        "nb_observers": stats.nb_observers,
        "nb_dataset": nb_allowed_datasets,
    }
    return data
