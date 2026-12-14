from collections import namedtuple
from datetime import datetime

from geonature.core.imports.checks.errors import ImportCodeError
import pytest
import pandas as pd
import numpy as np
import shapely

from flask import current_app

from geonature.core.gn_commons.models import TModules
from shapely.geometry import Point

from geonature.core.imports.models import TImports, Destination, BibFields
from geonature.core.imports.checks.dataframe import *
from geonature.core.imports.checks.dataframe.cast import convert_to_datetime, check_array_field
from geonature.core.imports.checks.dataframe.geometry import (
    check_wkt_inside_area_id,
    check_geometry_inside_l_areas,
)
from ref_geo.models import LAreas
from geonature.utils.env import db
import sqlalchemy as sa


def check_array_int_field(*args, **kwargs):
    kwargs["element_type"] = int
    return check_array_field(*args, **kwargs)


Error = namedtuple("Error", ["error_code", "column", "invalid_rows"], defaults=([],))


@pytest.fixture()
def sample_area():
    return db.session.execute(
        sa.select(LAreas).filter(LAreas.area_name == "Bouches-du-Rhône")
    ).scalar_one()


@pytest.fixture()
def imprt():
    dest = db.session.execute(
        sa.select(Destination).where(Destination.module.has(TModules.module_code == "SYNTHESE"))
    ).scalar_one()
    return TImports(
        id_import=42,
        srid="2154",
        destination=dest,
    )


def get_fields(imprt, names):
    return {
        name: db.session.execute(
            sa.select(BibFields).filter_by(destination=imprt.destination, name_field=name)
        ).scalar_one()
        for name in names
    }


def assert_errors(errors, expected):
    errors = frozenset(
        [
            Error(
                error_code=error["error_code"],
                column=error["column"],
                invalid_rows=frozenset(error["invalid_rows"].index.to_list()),
            )
            for error in errors
            if not error["invalid_rows"].empty
        ]
    )
    expected = frozenset(expected)
    assert errors == expected


@pytest.mark.usefixtures("app")
class TestChecks:
    def test_check_required_values(self, imprt):
        fields = get_fields(imprt, ["precision", "cd_nom", "nom_cite"])
        df = pd.DataFrame(
            [
                ["a", np.nan, "c"],
                [np.nan, "b", np.nan],
            ],
            columns=[field.source_column for field in fields.values()],
        )
        errors = check_required_values.__wrapped__(df, fields)
        assert_errors(
            errors,
            expected=[
                Error(error_code="MISSING_VALUE", column="cd_nom", invalid_rows=frozenset([0])),
                Error(error_code="MISSING_VALUE", column="nom_cite", invalid_rows=frozenset([1])),
            ],
        )

    def test_check_required_values_geom_conditions(self, imprt):
        fields = get_fields(
            imprt, ["WKT", "latitude", "longitude", "codecommune", "codedepartement", "codemaille"]
        )
        assert fields["WKT"].mandatory is True
        assert set(fields["WKT"].optional_conditions) == {
            "latitude",
            "longitude",
            "codecommune",
            "codedepartement",
            "codemaille",
        }
        assert fields["WKT"].mandatory_conditions is None
        assert fields["latitude"].mandatory is True
        assert set(fields["latitude"].optional_conditions) == {
            "WKT",
            "codecommune",
            "codedepartement",
            "codemaille",
        }
        assert set(fields["latitude"].mandatory_conditions) == {"longitude"}
        assert fields["longitude"].mandatory is True
        assert set(fields["longitude"].optional_conditions) == {
            "WKT",
            "codecommune",
            "codedepartement",
            "codemaille",
        }
        assert set(fields["longitude"].mandatory_conditions) == {"latitude"}
        # code are not marked as mandatory because using them is discouraged and to not confuse users
        assert fields["codecommune"].mandatory is False
        assert fields["codecommune"].optional_conditions is None
        assert fields["codecommune"].mandatory_conditions is None
        assert fields["codedepartement"].mandatory is False
        assert fields["codedepartement"].optional_conditions is None
        assert fields["codedepartement"].mandatory_conditions is None
        assert fields["codemaille"].mandatory is False
        assert fields["codemaille"].optional_conditions is None
        assert fields["codemaille"].mandatory_conditions is None

        # All fields are mapped
        df = pd.DataFrame(
            [
                [np.nan, np.nan, np.nan, np.nan, np.nan, np.nan],  # NO-GEOM
                [np.nan, "x", np.nan, np.nan, np.nan, np.nan],  # missing longitude
                [np.nan, np.nan, "y", np.nan, np.nan, np.nan],  # missing latitude
                [np.nan, "x", "y", np.nan, np.nan, np.nan],
                ["wkt", np.nan, np.nan, np.nan, np.nan, np.nan],
                ["wkt", "x", np.nan, np.nan, np.nan, np.nan],  # missing longitude
                ["wkt", np.nan, "y", np.nan, np.nan, np.nan],  # missing latitude
                ["wkt", "x", "y", np.nan, np.nan, np.nan],
                [np.nan, np.nan, np.nan, "5101", np.nan, np.nan],
                [np.nan, np.nan, np.nan, np.nan, "5", np.nan],
                [np.nan, np.nan, np.nan, np.nan, np.nan, "5kmL93E0905N6250"],
            ],
            columns=[field.source_column for field in fields.values()],
        )
        errors = check_required_values.__wrapped__(df, fields)
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code="NO-GEOM", column="Champs géométriques", invalid_rows=frozenset([0])
                ),
                Error(
                    error_code="MISSING_VALUE", column="latitude", invalid_rows=frozenset([2, 6])
                ),
                Error(
                    error_code="MISSING_VALUE", column="longitude", invalid_rows=frozenset([1, 5])
                ),
            ],
        )

        # Only latitude and longitude are mapped
        df = pd.DataFrame(
            [
                [np.nan, np.nan],
                ["x", np.nan],  # missing longitude
                [np.nan, "y"],  # missing latitude
                ["x", "y"],
            ],
            columns=[field.source_column for field in [fields["latitude"], fields["longitude"]]],
        )
        errors = check_required_values.__wrapped__(df, fields)
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code="NO-GEOM", column="Champs géométriques", invalid_rows=frozenset([0])
                ),
                Error(error_code="MISSING_VALUE", column="latitude", invalid_rows=frozenset([2])),
                Error(error_code="MISSING_VALUE", column="longitude", invalid_rows=frozenset([1])),
            ],
        )

        # Only WKT and latitude are mapped
        df = pd.DataFrame(
            [
                [np.nan, np.nan],
                ["WKT", np.nan],
                [np.nan, "x"],  # missing latitude
                ["WKT", "x"],  # missing longitude
            ],
            columns=[field.source_column for field in [fields["WKT"], fields["latitude"]]],
        )
        errors = check_required_values.__wrapped__(df, fields)
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code="NO-GEOM", column="Champs géométriques", invalid_rows=frozenset([0])
                ),
                Error(
                    error_code="MISSING_VALUE", column="longitude", invalid_rows=frozenset([2, 3])
                ),
            ],
        )

    def test_check_geography(self, imprt):
        fields = get_fields(
            imprt,
            [
                "the_geom_4326",
                "the_geom_local",
                "WKT",
                "longitude",
                "latitude",
                "codecommune",
                "codemaille",
                "codedepartement",
            ],
        )
        df = pd.DataFrame(
            [
                # [0] No geometry
                [None, None, None, None, None, None],
                # [1] No geometry
                [None, 2, None, None, None, None],
                # [2] No geometry
                [None, None, 3, None, None, None],
                # [3] WKT
                ["Point(600000 7000000)", None, None, None, None, None],
                # [4] XY
                [None, "600000", "7000000", None, None, None],
                # [5] Out-of-bounding-box
                ["Point(10 10)", None, None, None, None, None],
                # [6] Out-of-bounding-box
                [None, "10", "10", None, None, None],
                # [7] WKT and XY is an error
                ["Point(10 10)", "10", "10", None, None, None],
                # [8] Multiple code is an error
                [None, None, None, "42", "42", None],
                # [9] Multiple code is an error
                [None, None, None, "42", None, "42"],
                # [10] Multiple code is an error
                [None, None, None, None, "42", "42"],
                # [11] Multiple code is an error
                [None, None, None, "42", "42", "42"],
                # [12] Ok
                [None, None, None, "42", None, None],
                # [13] Ok
                [None, None, None, None, "42", None],
                # [14] Ok
                [None, None, None, None, None, "42"],
                # [15] Invalid WKT
                ["Point(a b)", None, None, None, None, None],
                # [16] Invalid XY
                [None, "a", "b", None, None, None],
                # [17] Codes are ignored if wkt
                ["Point(600000 7000000)", None, None, "42", "42", "42"],
                # [18] Codes are ignored if xy
                [None, "600000", "7000000", "42", "42", "42"],
            ],
            columns=[
                fields[n].source_field
                for n in [
                    "WKT",
                    "longitude",
                    "latitude",
                    "codecommune",
                    "codemaille",
                    "codedepartement",
                ]
            ],
        )
        errors = check_geometry.__wrapped__(
            df,
            file_srid=imprt.srid,
            geom_4326_field=fields["the_geom_4326"],
            geom_local_field=fields["the_geom_local"],
            wkt_field=fields["WKT"],
            latitude_field=fields["latitude"],
            longitude_field=fields["longitude"],
            codecommune_field=fields["codecommune"],
            codemaille_field=fields["codemaille"],
            codedepartement_field=fields["codedepartement"],
        )
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code=ImportCodeError.GEOMETRY_OUT_OF_BOX,
                    column="WKT",
                    invalid_rows=frozenset([5, 7]),
                ),
                Error(
                    error_code=ImportCodeError.GEOMETRY_OUT_OF_BOX,
                    column="longitude",
                    invalid_rows=frozenset([6]),
                ),
                Error(
                    error_code=ImportCodeError.MULTIPLE_GEO_INFO_WARNING,
                    column="Champs géométriques",
                    invalid_rows=frozenset([7, 8, 9, 10, 11, 17, 18]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_WKT,
                    column="WKT",
                    invalid_rows=frozenset([15]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_GEOMETRY,
                    column="longitude",
                    invalid_rows=frozenset([16]),
                ),
            ],
        )

    @staticmethod
    def _check_geometry_on_wkt(imprt, wkt_values):
        """Run check_geometry on a dataframe holding only a WKT column."""
        fields = get_fields(imprt, ["the_geom_4326", "the_geom_local", "WKT"])
        df = pd.DataFrame(
            [[value] for value in wkt_values],
            columns=[fields["WKT"].source_field],
        )
        errors = list(
            check_geometry.__wrapped__(
                df,
                file_srid=imprt.srid,
                geom_4326_field=fields["the_geom_4326"],
                geom_local_field=fields["the_geom_local"],
                wkt_field=fields["WKT"],
            )
        )
        return df, errors, fields

    @pytest.mark.parametrize(
        "wkt_value, has_dimension_error",
        [
            pytest.param("POINT(600000 7000000)", False, id="2d"),
            pytest.param("POINT Z (600000 7000000 10)", True, id="z"),
            pytest.param(
                "POINT M (600000 7000000 5)",
                True,
                id="m",
                # GEOS < 3.12 cannot read XYM WKT: the M is dropped or the WKT is rejected
                marks=pytest.mark.skipif(
                    shapely.geos_version < (3, 12, 0),
                    reason="GEOS >= 3.12 required to parse M coordinates",
                ),
            ),
            pytest.param("POINT ZM (600000 7000000 10 5)", True, id="zm"),
            pytest.param(
                "LINESTRING Z (600000 7000000 10, 600100 7000100 12)", True, id="linestring_z"
            ),
            pytest.param(
                "POLYGON((600000 7000000, 600100 7000000, 600100 7000100, 600000 7000000))",
                False,
                id="polygon_2d",
            ),
        ],
    )
    def test_check_geometry_z_m_dimension(self, imprt, wkt_value, has_dimension_error):
        df, errors, fields = self._check_geometry_on_wkt(imprt, [wkt_value])

        if has_dimension_error:
            assert_errors(
                errors,
                expected=[
                    Error(
                        error_code=ImportCodeError.GEOMETRY_UNSUPPORTED_DIMENSION,
                        column="WKT",
                        invalid_rows=frozenset([0]),
                    ),
                ],
            )
        else:
            assert_errors(errors, expected=[])

        # A geometry rejected for its dimension must never reach the transient table:
        # the destination columns are 2D, the INSERT would fail otherwise.
        geom_local_col = fields["the_geom_local"].dest_field
        geom_4326_col = fields["the_geom_4326"].dest_field
        for col in (geom_local_col, geom_4326_col):
            assert col in df
            assert df[col].notna().tolist() == [not has_dimension_error]

    def test_check_geometry_z_m_dimension_mixed_rows(self, imprt):
        # Z, ZM and 2D in the same file: only the rows with a Z/M dimension are reported
        df, errors, fields = self._check_geometry_on_wkt(
            imprt,
            [
                "POINT(600000 7000000)",  # [0] OK
                "POINT Z (600000 7000000 10)",  # [1] Z
                "POINT ZM (600000 7000000 10 5)",  # [2] ZM
                "POINT(600100 7000100)",  # [3] OK
                None,  # [4] no WKT
                "Point(a b)",  # [5] invalid WKT, not a dimension error
            ],
        )
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code=ImportCodeError.GEOMETRY_UNSUPPORTED_DIMENSION,
                    column="WKT",
                    invalid_rows=frozenset([1, 2]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_WKT,
                    column="WKT",
                    invalid_rows=frozenset([5]),
                ),
            ],
        )
        geom_local_col = fields["the_geom_local"].dest_field
        assert df[geom_local_col].notna().tolist() == [True, False, False, True, False, False]

    def test_check_geometry_z_m_dimension_wkt_and_xy(self, imprt):
        # The WKT has priority over X/Y: a rejected WKT must not be silently replaced by X/Y
        fields = get_fields(
            imprt, ["the_geom_4326", "the_geom_local", "WKT", "longitude", "latitude"]
        )
        df = pd.DataFrame(
            [
                ["POINT Z (600000 7000000 10)", "600000", "7000000"],  # [0] Z + XY
                [None, "600000", "7000000"],  # [1] XY only
            ],
            columns=[fields[n].source_field for n in ("WKT", "longitude", "latitude")],
        )
        errors = list(
            check_geometry.__wrapped__(
                df,
                file_srid=imprt.srid,
                geom_4326_field=fields["the_geom_4326"],
                geom_local_field=fields["the_geom_local"],
                wkt_field=fields["WKT"],
                latitude_field=fields["latitude"],
                longitude_field=fields["longitude"],
            )
        )
        errors_by_code = {
            error["error_code"]: set(error["invalid_rows"].index.to_list())
            for error in errors
            if not error["invalid_rows"].empty
        }
        assert errors_by_code[ImportCodeError.GEOMETRY_UNSUPPORTED_DIMENSION] == {0}
        assert df[fields["the_geom_local"].dest_field].notna().tolist() == [False, True]

    def test_check_types(self, imprt):
        entity = imprt.destination.entities[0]
        uuid = "82ff094c-c3b3-11eb-9804-bfdc95e73f38"
        fields = get_fields(
            imprt,
            [
                "datetime_min",
                "datetime_max",
                "meta_v_taxref",
                "digital_proof",
                "id_digitiser",
                "unique_id_sinp",
            ],
        )
        df = pd.DataFrame(
            [
                ["2020-01-01", "2020-01-02", "taxref", "proof", "42", uuid],  # OK
                ["2020-01-01", "AAAAAAAAAA", "taxref", "proof", "42", uuid],  # KO: invalid date
                ["2020-01-01", "2020-01-02", "taxref", "proof", "AA", uuid],  # KO: invalid integer
                ["2020-01-01", "2020-01-02", "taxref", "proof", "42", "AA"],  # KO: invalid uuid
                ["2020-01-01", "2020-01-02", "A" * 80, "proof", "42", uuid],  # KO: invalid length
            ],
            columns=[field.source_column for field in fields.values()],
        )
        errors = list(check_types.__wrapped__(entity, df, fields))
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code=ImportCodeError.INVALID_DATE,
                    column="datetime_max",
                    invalid_rows=frozenset([1]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_INTEGER,
                    column="id_digitiser",
                    invalid_rows=frozenset([2]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_UUID,
                    column="unique_id_sinp",
                    invalid_rows=frozenset([3]),
                ),
                Error(
                    error_code=ImportCodeError.INVALID_CHAR_LENGTH,
                    column="meta_v_taxref",
                    invalid_rows=frozenset([4]),
                ),
            ],
        )

    def test_concat_dates(self, imprt):
        entity = imprt.destination.entities[0]
        fields = get_fields(
            imprt,
            [
                "datetime_min",
                "datetime_max",
                "date_min",
                "date_max",
                "hour_min",
                "hour_max",
                "hour_max",
            ],
        )
        df = pd.DataFrame(
            [
                ["2020-01-01", "12:00:00", "2020-01-02", "14:00:00"],
                ["2020-01-01", None, "2020-01-02", "14:00:00"],
                ["2020-01-01", "12:00:00", None, "14:00:00"],
                ["2020-01-01", "12:00:00", "2020-01-01", None],
                ["2020-01-01", "12:00:00", "2020-01-02", None],
                ["2020-01-01", "12:00:00", None, None],
                ["2020-01-01", None, "2020-01-02", None],
                ["2020-01-01", None, None, "14:00:00"],
                ["2020-01-01", None, None, None],
                [None, "12:00:00", "2020-01-02", "14:00:00"],
                ["bogus", "12:00:00", "2020-01-02", "14:00:00"],
            ],
            columns=["src_date_min", "src_hour_min", "src_date_max", "src_hour_max"],
        )
        concat_dates(
            df,
            **{f"{field_name}_col": field.source_column for field_name, field in fields.items()},
        )
        errors = list(check_required_values.__wrapped__(df, fields))
        assert_errors(
            errors,
            expected=[
                Error(error_code="MISSING_VALUE", column="date_min", invalid_rows=frozenset([9])),
            ],
        )
        errors = list(check_types.__wrapped__(entity, df, fields))
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code="INVALID_DATE", column="datetime_min", invalid_rows=frozenset([10])
                ),
            ],
        )
        pd.testing.assert_frame_equal(
            df.loc[:, [fields["datetime_min"].dest_field, fields["datetime_max"].dest_field]],
            pd.DataFrame(
                [
                    [datetime(2020, 1, 1, 12), datetime(2020, 1, 2, 14)],
                    [datetime(2020, 1, 1, 0), datetime(2020, 1, 2, 14)],
                    [datetime(2020, 1, 1, 12), datetime(2020, 1, 1, 14)],
                    [datetime(2020, 1, 1, 12), datetime(2020, 1, 1, 12)],
                    [datetime(2020, 1, 1, 12), datetime(2020, 1, 2, 0)],
                    [datetime(2020, 1, 1, 12), datetime(2020, 1, 1, 12)],
                    [datetime(2020, 1, 1, 0), datetime(2020, 1, 2, 0)],
                    [datetime(2020, 1, 1, 0), datetime(2020, 1, 1, 14)],
                    [datetime(2020, 1, 1, 0), datetime(2020, 1, 1, 0)],
                    [pd.NaT, datetime(2020, 1, 2, 14)],
                    [pd.NaT, datetime(2020, 1, 2, 14)],
                ],
                columns=[fields[name].dest_field for name in ("datetime_min", "datetime_max")],
            ),
        )

    def test_convert_to_datetime(self):
        dates = [
            # only date
            ["01/02/2020", datetime(2020, 2, 1)],
            ["01-02-2020", datetime(2020, 2, 1)],
            ["01:02:2020", datetime(2020, 2, 1)],
            ["2020/02/01", datetime(2020, 2, 1)],
            ["2020-02-01", datetime(2020, 2, 1)],
            ["2020:02:01", datetime(2020, 2, 1)],
            # date + hour
            ["01/02/2020 12", datetime(2020, 2, 1, 12)],
            ["01/02/2020 12:00", datetime(2020, 2, 1, 12, 0)],
            ["01/02/2020 12:00:54", datetime(2020, 2, 1, 12, 0, 54)],
            ["01/02/2020 12:00:54:987654", datetime(2020, 2, 1, 12, 0, 54, 987654)],
            # date + hour: spacing
            ["01/02/2020 12:00:54", datetime(2020, 2, 1, 12, 0, 54)],
            ["01/02/2020                          12:00:54", datetime(2020, 2, 1, 12, 0, 54)],
            # ISO format
            ["2020-02-01", datetime(2020, 2, 1)],
            ["2020-02-01T12", datetime(2020, 2, 1, 12)],
            ["2020-02-01T12:00", datetime(2020, 2, 1, 12, 0)],
            ["2020-02-01T12:00:54", datetime(2020, 2, 1, 12, 0, 54)],
            ["2020-02-01T12:00:54.987654", datetime(2020, 2, 1, 12, 0, 54, 987654)],
            # fail
            ["abc", None],
            ["20-20-02", None],
            ["2020-02-00000001T12:00", None],
            ["2020-02-01T:00:54.9876540000000000", None],
        ]

        for date in dates:
            assert convert_to_datetime(date[0]) == date[1]

    def test_dates_parsing(self, imprt):
        entity = imprt.destination.entities[0]
        fields = get_fields(imprt, ["date_min", "hour_min", "datetime_min", "datetime_max"])
        df = pd.DataFrame(
            [
                ["2020-01-05", None],
                ["2020/01/05", None],
                ["2020-1-05", None],
                ["2020/01/5", None],
                ["05-01-2020", None],
                ["05/01/2020", None],
                ["05-1-2020", None],
                ["5/01/2020", None],
                ["2020.01.05", None],
                ["05.01.2020", None],
                ["0027-01-20", None],
                ["2020-01-05", "13"],
                ["2020-01-05", "13:12"],
                ["2020-01-05", "13:12:05"],
                ["2020-01-05", "13h"],
                ["2020-01-05", "13h12"],
                ["2020-01-05", "13h12m"],
                ["2020-01-05", "13h12m05s"],
            ],
            columns=[fields["date_min"].source_field, fields["hour_min"].source_field],
        )
        concat_dates(
            df,
            datetime_min_col=fields["datetime_min"].dest_field,
            datetime_max_col=fields["datetime_max"].dest_field,
            date_min_col=fields["date_min"].source_field,
            hour_min_col=fields["hour_min"].source_field,
        )
        errors = list(check_types.__wrapped__(entity, df, fields))
        assert_errors(errors, expected=[])
        pd.testing.assert_frame_equal(
            df.loc[:, [fields["datetime_min"].dest_field]],
            pd.DataFrame(
                [
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(2020, 1, 5, 0)],
                    [datetime(27, 1, 20, 0)],  # no date_min_too_low error as checked at sql level
                    [datetime(2020, 1, 5, 13)],
                    [datetime(2020, 1, 5, 13, 12)],
                    [datetime(2020, 1, 5, 13, 12, 5)],
                    [datetime(2020, 1, 5, 13)],
                    [datetime(2020, 1, 5, 13, 12)],
                    [datetime(2020, 1, 5, 13, 12)],
                    [datetime(2020, 1, 5, 13, 12, 5)],
                ],
                columns=[fields["datetime_min"].dest_field],
            ),
        )

    def test_check_counts(self, imprt):
        default_value = current_app.config["IMPORT"]["DEFAULT_COUNT_VALUE"]
        fields = get_fields(imprt, ["count_min", "count_max"])
        count_min_field = fields["count_min"]
        count_max_field = fields["count_max"]

        df = pd.DataFrame(
            [
                [None, None],
                [1, None],
                [None, 2],
                [1, 2],
                [2, 1],
                [20, 5],
            ],
            columns=[field.dest_field for field in fields.values()],
        )
        errors = list(
            check_counts.__wrapped__(
                df, count_min_field, count_max_field, default_count=default_value
            )
        )
        assert_errors(
            errors,
            expected=[
                Error(
                    error_code=ImportCodeError.COUNT_MIN_SUP_COUNT_MAX,
                    column="count_min",
                    invalid_rows=frozenset([4, 5]),
                ),
            ],
        )
        pd.testing.assert_frame_equal(
            df.loc[:, [field.dest_field for field in fields.values()]],
            pd.DataFrame(
                [
                    [default_value, default_value],
                    [1, 1],
                    [default_value, 2],
                    [1, 2],
                    [2, 1],
                    [20, 5],
                ],
                columns=[field.dest_field for field in fields.values()],
                dtype=float,
            ),
        )
        df = pd.DataFrame(
            [
                [None],
                [2],
            ],
            columns=[count_min_field.dest_field],
        )
        errors = list(
            check_counts.__wrapped__(
                df, count_min_field, count_max_field, default_count=default_value
            )
        )
        assert_errors(errors, [])
        pd.testing.assert_frame_equal(
            df.loc[:, [count_min_field.dest_field, count_max_field.dest_field]],
            pd.DataFrame(
                [
                    [default_value, default_value],
                    [2, 2],
                ],
                columns=[
                    count_min_field.dest_field,
                    count_max_field.dest_field,
                ],
                dtype=float,
            ),
        )

        df = pd.DataFrame(
            [
                [None],
                [2],
            ],
            columns=[count_max_field.dest_field],
        )
        errors = list(
            check_counts.__wrapped__(
                df, count_min_field, count_max_field, default_count=default_value
            )
        )
        assert_errors(errors, [])
        pd.testing.assert_frame_equal(
            df.loc[:, [count_min_field.dest_field, count_max_field.dest_field]],
            pd.DataFrame(
                [
                    [default_value, default_value],
                    [2, 2],
                ],
                columns=[
                    count_min_field.dest_field,
                    count_max_field.dest_field,
                ],
                dtype=float,
            ),
        )

        df = pd.DataFrame([[], []])
        errors = list(
            check_counts.__wrapped__(
                df, count_min_field, count_max_field, default_count=default_value
            )
        )
        assert_errors(errors, [])
        pd.testing.assert_frame_equal(
            df.loc[:, [count_min_field.dest_field, count_max_field.dest_field]],
            pd.DataFrame(
                [
                    [default_value, default_value],
                    [default_value, default_value],
                ],
                columns=[
                    count_min_field.dest_field,
                    count_max_field.dest_field,
                ],
            ),
        )

    def test_check_wkt_inside_area_id(self, imprt, sample_area):
        wkt = "POINT(900000 6250000)"

        check = check_wkt_inside_area_id(id_area=sample_area.id_area, wkt=wkt, wkt_srid=imprt.srid)

        assert check

    def test_check_wkt_inside_area_id_outside(self, imprt, sample_area):
        wkt = "Point(6000000 700000)"

        check = check_wkt_inside_area_id(id_area=sample_area.id_area, wkt=wkt, wkt_srid=imprt.srid)

        assert not check

    def test_check_geometry_inside_l_areas(self, imprt, sample_area):
        point = Point(900000, 6250000)

        check = check_geometry_inside_l_areas(
            id_area=sample_area.id_area, geometry=point, geom_srid=imprt.srid
        )

        assert check

    def test_check_geometry_inside_l_areas_outside(self, imprt, sample_area):
        point = Point(6000000, 700000)

        check = check_geometry_inside_l_areas(
            id_area=sample_area.id_area, geometry=point, geom_srid=imprt.srid
        )

        assert not check

    def test_check_array_int_field(self):
        # Cas 1: Toutes les valeurs sont valides (listes/tuples/ndarray d'entiers)
        df1 = pd.DataFrame({"source": [[1, 2, 3], (4, 5), np.array([6, 7])]})
        errors = list(check_array_int_field(df1, "source", "target", required=True))
        assert len(errors) == 0  # Pas d'erreur
        assert df1["target"].tolist() == [[1, 2, 3], [4, 5], [6, 7]]

        # Cas 2: Valeurs invalides (non-liste ou non-entiers)
        df2 = pd.DataFrame({"source": [[1, 2], "not a list", [3.5, 4], None, [5, "a"], np.nan]})
        errors = list(check_array_int_field(df2, "source", "target", required=True))
        assert len(errors) == 1
        assert "not a list" in errors[0]["comment"]
        assert df2["target"].isna().sum() == 5  # 5 valeurs invalides

        # Cas 3: Champ non obligatoire, NaN ignorés
        df3 = pd.DataFrame({"source": [[1, 2], None, np.nan, [3, 4]]})
        errors = list(check_array_int_field(df3, "source", "target", required=False))
        assert len(errors) == 0  # Pas d'erreur car NaN ignorés
        assert df3["target"].tolist() == [[1, 2], None, np.nan, [3, 4]]

        # Cas 4: Valeurs mixtes, champ obligatoire
        df4 = pd.DataFrame({"source": [[1, 2], [3, "a"], [4, 5]]})
        errors = list(check_array_int_field(df4, "source", "target", required=True))
        assert len(errors) == 1
        assert "[3, 'a']" in errors[0]["comment"]
        assert df4["target"].isna().sum() == 1

        # Cas 5: Liste vide sur un champ obligatoire (valeur manquante)
        df5 = pd.DataFrame({"source": [[], [1, 2], []]})
        errors = list(check_array_int_field(df5, "source", "target", required=True))
        assert len(errors) == 1
        assert self._array_errors_by_code(errors) == {ImportCodeError.MISSING_VALUE: {0, 2}}
        assert df5["target"].tolist()[1] == [1, 2]

        # Cas 5 bis: Liste vide sur un champ non obligatoire (valide)
        df5b = pd.DataFrame({"source": [[], [1, 2], []]})
        errors = list(check_array_int_field(df5b, "source", "target", required=False))
        assert len(errors) == 0
        assert df5b["target"].tolist() == [[], [1, 2], []]

        # Cas 6: Liste avec un seul entier (valide)
        df6 = pd.DataFrame({"source": [[1], [2], [3]]})
        errors = list(check_array_int_field(df6, "source", "target", required=True))
        assert len(errors) == 0
        assert df6["target"].tolist() == [[1], [2], [3]]

        # Cas 7: Valeurs lues depuis un fichier (texte) : valeurs séparées par une virgule
        # ou tableau JSON
        df7 = pd.DataFrame({"source": ["1, 2", "3", "[4, 5]", "6,a"]})
        errors = list(check_array_int_field(df7, "source", "target", required=True))
        assert len(errors) == 1
        assert "6,a" in errors[0]["comment"]
        assert df7["target"].tolist()[:3] == [[1, 2], [3], [4, 5]]

        # Cas 8: Tableau de chaînes depuis un fichier
        df8 = pd.DataFrame({"source": ["dmh, emergent", '["arbre mort"]']})
        errors = list(check_array_field(df8, "source", "target", required=True))
        assert len(errors) == 0
        assert df8["target"].tolist() == [["dmh", "emergent"], ["arbre mort"]]

        # Cas 9: Tableau de chaînes : les nombres sont convertis en chaînes, un texte commençant
        # par "[" qui n'est pas du JSON valide est lu comme des valeurs séparées par une virgule
        df9 = pd.DataFrame({"source": [[1, "a"], "[a, b"]})
        errors = list(check_array_field(df9, "source", "target", required=True))
        assert len(errors) == 0
        assert df9["target"].tolist() == [["1", "a"], ["[a", "b"]]

    @staticmethod
    def _array_errors_by_code(errors):
        """Map each yielded error code to the set of invalid row indexes."""
        result = {}
        for error in errors:
            result.setdefault(error["error_code"], set()).update(
                error["invalid_rows"].index.to_list()
            )
        return result

    @pytest.mark.parametrize("element_type", [str, int])
    @pytest.mark.parametrize("empty_value", [",", " , ", "[]"])
    def test_check_array_field_required_empty_value(self, empty_value, element_type):
        # A non-empty cell which yields no value is a missing value when the field is required
        df = pd.DataFrame({"source": ["1, 2", empty_value]})
        errors = list(
            check_array_field(df, "source", "target", required=True, element_type=element_type)
        )
        errors_by_code = self._array_errors_by_code(errors)
        assert errors_by_code == {ImportCodeError.MISSING_VALUE: {1}}
        assert df["target"].tolist()[0] == [element_type(1), element_type(2)]

    def test_check_array_field_required_mixed_values(self):
        df = pd.DataFrame({"source": ["1, 2", ",", "[]", "a"]})
        errors = list(check_array_int_field(df, "source", "target", required=True))
        errors_by_code = self._array_errors_by_code(errors)
        assert errors_by_code == {
            ImportCodeError.MISSING_VALUE: {1, 2},
            ImportCodeError.UNKNOWN_ERROR: {3},
        }
        assert df["target"].tolist()[0] == [1, 2]

    @pytest.mark.parametrize("element_type", [str, int])
    @pytest.mark.parametrize("empty_value", [",", " , ", "[]"])
    def test_check_array_field_not_required_empty_value(self, empty_value, element_type):
        # A cell which yields no value is accepted when the field is not required
        df = pd.DataFrame({"source": ["1, 2", empty_value]})
        errors = list(
            check_array_field(df, "source", "target", required=False, element_type=element_type)
        )
        assert self._array_errors_by_code(errors) == {}
        assert df["target"].tolist() == [[element_type(1), element_type(2)], []]

    @staticmethod
    def _multi_field(mandatory, optional_conditions=None, dest_field="dest_multi"):
        """Transient BibFields describing a multiple-value (array) field."""
        return BibFields(
            name_field="multi",
            source_field="src_multi",
            dest_field=dest_field,
            mandatory=mandatory,
            multi=True,
            optional_conditions=optional_conditions,
        )

    def _parse_multi_field(self, df, field):
        """Pipeline-like: check_types runs first, with required=False, writing the parsed list."""
        errors = list(
            check_array_field(
                df, field.source_field, field.dest_field, required=False, element_type=int
            )
        )
        assert errors == []

    def test_check_required_values_multi_field_empty_values(self):
        field = self._multi_field(mandatory=True)
        df = pd.DataFrame({"src_multi": ["1, 2", ",", "[]", np.nan]})
        self._parse_multi_field(df, field)
        errors = check_required_values.__wrapped__(df, {"multi": field})
        assert_errors(
            errors,
            expected=[
                Error(error_code="MISSING_VALUE", column="multi", invalid_rows=frozenset([1, 2, 3]))
            ],
        )

    def test_check_required_values_multi_field_not_mandatory(self):
        field = self._multi_field(mandatory=False)
        df = pd.DataFrame({"src_multi": ["1, 2", ",", "[]", np.nan]})
        self._parse_multi_field(df, field)
        errors = check_required_values.__wrapped__(df, {"multi": field})
        assert_errors(errors, expected=[])

    def test_check_required_values_multi_field_dest_column_absent(self):
        # dest_field not yet in the dataframe (e.g. nomenclature fields at this stage):
        # only the NaN source cell is a missing value
        field = self._multi_field(mandatory=True, dest_field="dest_not_in_df")
        df = pd.DataFrame({"src_multi": ["1, 2", ",", "[]", np.nan]})
        errors = check_required_values.__wrapped__(df, {"multi": field})
        assert_errors(
            errors,
            expected=[
                Error(error_code="MISSING_VALUE", column="multi", invalid_rows=frozenset([3]))
            ],
        )

    def test_check_required_values_multi_field_optional_conditions(self):
        field = self._multi_field(mandatory=True, optional_conditions=["other"])
        other = BibFields(
            name_field="other",
            source_field="src_other",
            dest_field="dest_other",
            mandatory=False,
        )
        df = pd.DataFrame(
            {
                "src_multi": ["1, 2", ",", "[]", np.nan],
                # the optional condition is filled on the "," row only
                "src_other": [np.nan, "x", np.nan, np.nan],
            }
        )
        self._parse_multi_field(df, field)
        errors = check_required_values.__wrapped__(df, {"multi": field, "other": other})
        assert_errors(
            errors,
            expected=[
                Error(error_code="MISSING_VALUE", column="multi", invalid_rows=frozenset([2, 3]))
            ],
        )
