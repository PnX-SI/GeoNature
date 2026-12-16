"""
Tests of ``check_datasets`` and of the ``allow_unavailable_datasets`` context manager.

Kept in a dedicated module (rather than in test_dataframe_checks.py) so that the session-scoped
``users`` fixture is instantiated before the module-level temporary transaction is opened, and
is thus not rolled back at the end of this module.
"""

from types import SimpleNamespace

import pandas as pd
import pytest

from geonature.core.imports.checks.dataframe import allow_unavailable_datasets, check_datasets

from .test_dataframe_checks import Error, assert_errors, get_fields, imprt


def run_check_datasets(imprt, author, df, **kwargs):
    """Run the undecorated check_datasets and return (errors, updated_cols)."""
    fields = get_fields(imprt, ["unique_dataset_id", "id_dataset"])
    gen = check_datasets.__wrapped__(
        # check_datasets only reads imprt.authors: use a plain stand-in rather than
        # mutating the shared transient TImports of the ``imprt`` fixture
        SimpleNamespace(authors=[author]),
        df,
        uuid_field=fields["unique_dataset_id"],
        id_field=fields["id_dataset"],
        module_code="SYNTHESE",
        **kwargs,
    )
    errors = []
    try:
        while True:
            errors.append(next(gen))
    except StopIteration as e:
        updated_cols = e.value
    return errors, updated_cols


@pytest.mark.usefixtures("client_class", "default_import_destination")
class TestCheckDatasets:
    ROWS = ["user", "user--inactive", "user--closed-af", "admin", "unknown", "invalid"]

    @pytest.fixture()
    def ds_imprt(self, imprt, users):
        self.author = users["user"]
        return imprt

    @pytest.fixture()
    def ds_df(self, ds_imprt, import_datasets):
        uuids = {key: str(ds.unique_dataset_id) for key, ds in import_datasets.items()}
        uuids["unknown"] = "00000000-0000-0000-0000-000000000000"
        uuids["invalid"] = "not-an-uuid"
        source_column = get_fields(ds_imprt, ["unique_dataset_id"])[
            "unique_dataset_id"
        ].source_column
        return pd.DataFrame({source_column: [uuids[key] for key in self.ROWS]})

    def check(self, imprt, df, import_datasets, allowed, **kwargs):
        """
        Run check_datasets and assert errors and filled id_dataset, given the set of
        row keys among ("user--inactive", "user--closed-af") that should be accepted.
        """
        errors, updated_cols = run_check_datasets(imprt, self.author, df, **kwargs)
        row = self.ROWS.index
        expected = {
            Error("INVALID_UUID", "unique_dataset_id", frozenset([row("invalid")])),
            Error("DATASET_NOT_FOUND", "unique_dataset_id", frozenset([row("unknown")])),
            Error("DATASET_NOT_AUTHORIZED", "unique_dataset_id", frozenset([row("admin")])),
        }
        if "user--inactive" not in allowed:
            expected.add(
                Error("DATASET_NOT_ACTIVE", "unique_dataset_id", frozenset([row("user--inactive")]))
            )
        if "user--closed-af" not in allowed:
            expected.add(
                Error(
                    "CLOSED_ACQUISITION_FRAMEWORK",
                    "unique_dataset_id",
                    frozenset([row("user--closed-af")]),
                )
            )
        assert_errors(errors, expected)

        id_col = get_fields(imprt, ["id_dataset"])["id_dataset"].dest_field
        assert updated_cols == {id_col}
        valid_keys = {"user"} | set(allowed)
        for i, key in enumerate(self.ROWS):
            if key in valid_keys:
                assert df.loc[i, id_col] == import_datasets[key].id_dataset, key
            else:
                assert pd.isna(df.loc[i, id_col]), key

    def test_default(self, ds_imprt, ds_df, import_datasets):
        self.check(ds_imprt, ds_df, import_datasets, allowed=set())

    def test_context_allows_all(self, ds_imprt, ds_df, import_datasets):
        with allow_unavailable_datasets():
            self.check(
                ds_imprt, ds_df, import_datasets, allowed={"user--inactive", "user--closed-af"}
            )

    def test_context_reset_on_exit(self, ds_imprt, ds_df, import_datasets):
        with allow_unavailable_datasets():
            pass
        with pytest.raises(RuntimeError):
            with allow_unavailable_datasets():
                raise RuntimeError
        self.check(ds_imprt, ds_df, import_datasets, allowed=set())

    def test_nested_context_restores_outer(self, ds_imprt, ds_df, import_datasets):
        with allow_unavailable_datasets():
            with allow_unavailable_datasets():
                pass
            self.check(
                ds_imprt, ds_df, import_datasets, allowed={"user--inactive", "user--closed-af"}
            )
