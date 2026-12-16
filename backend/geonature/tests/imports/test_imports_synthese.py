from io import StringIO
from pathlib import Path
from functools import partial
from operator import or_
from functools import reduce
import csv

import pandas as pd

from geonature.core.imports.checks.errors import ImportCodeError
from geonature.core.imports.checks.sql.user import user_matching
from geonature.core.imports.utils import (
    count_destination_rows,
    get_transient_dataset_ids,
    insert_import_data_in_transient_table,
    read_import_file,
)
import pytest
from flask import g, url_for, current_app
from werkzeug.datastructures import Headers
from werkzeug.exceptions import Unauthorized, Forbidden, BadRequest
from jsonschema import validate as validate_json
from sqlalchemy import func
import sqlalchemy as sa
from sqlalchemy.sql.expression import select

from apptax.taxonomie.models import BibListes, Taxref
from geonature.utils.env import db
from geonature.tests.utils import set_logged_user, unset_logged_user
from geonature.core.gn_permissions.tools import (
    get_scopes_by_action as _get_scopes_by_action,
)
from geonature.core.gn_permissions.models import PermAction, Permission, PermObject
from geonature.core.gn_commons.models import TModules
from geonature.core.gn_synthese.models import CorObserverSynthese, Synthese

from pypnusershub.db.models import User, Organisme
from pypnnomenclature.models import TNomenclatures, BibNomenclaturesTypes
from ref_geo.tests.test_ref_geo import has_french_dem
from ref_geo.models import LAreas, BibAreasTypes
from geoalchemy2.elements import WKTElement

from geonature.core.imports.models import (
    CorImportDataset,
    TImports,
    ContentMapping,
)

from geonature.core.imports.models import BibFields
from geonature.core.imports.actions import ImportActions

from .jsonschema_definitions import jsonschema_definitions
from .utils import assert_import_errors as _assert_import_errors
from .utils import INSERT_BATCH_SIZES, get_insert_batch_size

tests_path = Path(__file__).parent

valid_file_expected_errors = {
    (ImportCodeError.DUPLICATE_ENTITY_SOURCE_PK, "id_synthese", frozenset([4, 5])),
    (ImportCodeError.COUNT_MIN_SUP_COUNT_MAX, "nombre_min", frozenset([6])),
}
valid_file_invalid_rows = reduce(or_, [rows for _, _, rows in valid_file_expected_errors])
valid_file_line_count = 6
valid_file_column_count = 76
valid_file_taxa_count = 2


def assert_import_errors(imprt, expected_errors):
    return _assert_import_errors(imprt, expected_errors, entity_code="observation")


# ######################################################################################
# Fixtures -- default values to be overriden
# ######################################################################################


@pytest.fixture(scope="class")
def fieldmapping_preset_name():
    return "Synthese GeoNature"


@pytest.fixture(scope="class")
def contentmapping_preset_name():
    return "Nomenclatures SINP (labels)"


@pytest.fixture(scope="class")
def module_code():
    return "SYNTHESE"


@pytest.fixture()
def allow_no_value():
    """Value of ``Destination.allow_nomenclature_no_value`` (see ``set_allow_no_value``)."""
    return False


@pytest.fixture()
def set_allow_no_value(import_destination, allow_no_value):
    with db.session.begin_nested():
        import_destination.allow_nomenclature_no_value = allow_no_value


@pytest.fixture(scope="class")
def testfiles_folder():  # provide with a default value - should bve overriden
    return "synthese"


@pytest.fixture(scope="function")
def fieldmapping_unique_dataset_id(import_dataset):
    return {
        "constant_value": str(import_dataset.unique_dataset_id),
    }


@pytest.fixture(scope="function")
def override_in_importfile(import_datasets):
    return {
        "@USER_DATASET_UUID@": str(import_datasets["user"].unique_dataset_id),
        "@DATASET_NOT_FOUND@": "03905a03-c7fa-4642-b143-5005fa805377",
        "@DATASET_NOT_AUTHORIZED@": str(import_datasets["admin"].unique_dataset_id),
        "@DATASET_INACTIVE@": str(import_datasets["user--inactive"].unique_dataset_id),
        "@PRIVATE_DATASET_UUID@": str(import_datasets["user--private"].unique_dataset_id),
        "@CLOSED_AF_DATASET_UID@": str(import_datasets["user--closed-af"].unique_dataset_id),
    }


@pytest.fixture()
def per_dataset_uuid_check(monkeypatch):
    monkeypatch.setitem(current_app.config["IMPORT"], "PER_DATASET_UUID_CHECK", True)


# ######################################################################################
# Tests -- imports
# ######################################################################################


@pytest.mark.usefixtures(
    "client_class",
    "celery_eager",
    "import_destination",
    "default_import_destination",
    "module_code",
    "fieldmapping_preset_name",
    "testfiles_folder",
    "contentmapping_preset_name",
)
class TestImportsSynthese:
    def test_import_permissions(self, g_permissions, import_destination):
        with db.session.begin_nested():
            organisme = Organisme(nom_organisme="test_import")
            db.session.add(organisme)

            group = User(groupe=True)
            db.session.add(group)

            user = User(groupe=False)
            db.session.add(user)

            other_user = User(groupe=False)
            other_user.organisme = organisme
            db.session.add(other_user)

            user.groups.append(group)

            imprt = TImports(destination=import_destination)
            db.session.add(imprt)

        get_scopes_by_action = partial(
            _get_scopes_by_action,
            module_code="IMPORT",
            object_code="IMPORT",
        )
        assert get_scopes_by_action(user.id_role) == {action: 0 for action in "CRUVED"}

        update_action = db.session.execute(
            sa.select(PermAction).filter_by(code_action="U")
        ).scalar_one()

        read_action = db.session.execute(
            sa.select(PermAction).filter_by(code_action="R")
        ).scalar_one()

        import_module = db.session.execute(
            sa.select(TModules).filter_by(module_code="IMPORT")
        ).scalar_one()

        import_object = db.session.execute(
            sa.select(PermObject).filter_by(code_object="IMPORT")
        ).scalar_one()

        synthese_module = db.session.execute(
            sa.select(TModules).filter_by(module_code="SYNTHESE")
        ).scalar_one()

        all_object = db.session.execute(
            sa.select(PermObject).filter_by(code_object="ALL")
        ).scalar_one()

        # Add permission for it-self
        with db.session.begin_nested():
            permission_update_import = Permission(
                role=user,
                action=update_action,
                scope_value=1,
                module=import_module,
                object=import_object,
            )
            db.session.add(permission_update_import)

            permission_import_read = Permission(
                role=user,
                action=read_action,
                scope_value=2,
                module=import_module,
                object=import_object,
            )
            db.session.add(permission_import_read)

            permission_synth = Permission(
                role=user,
                action=update_action,
                scope_value=2,
                module=synthese_module,
                object=all_object,
            )
            db.session.add(permission_synth)

        # clean cache
        g._permissions = {}
        g._permissions_by_user = {}
        scope = get_scopes_by_action(user.id_role)["U"]
        assert scope == 1
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is False
        imprt.authors.append(user)
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is True

        # Change permission to organism filter
        permission_update_import.scope_value = 2
        db.session.commit()
        scope = get_scopes_by_action(user.id_role)["U"]
        assert scope == 2
        # right as we still are author:
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is True
        imprt.authors.remove(user)
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is False
        imprt.authors.append(other_user)
        db.session.commit()
        # we are not in the same organism than other_user:
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is False
        organisme.members.append(user)
        db.session.commit()
        scope = get_scopes_by_action(user.id_role)["U"]
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is True

        permission_update_import.scope_value = None
        imprt.authors.remove(other_user)
        db.session.commit()
        scope = get_scopes_by_action(user.id_role)["U"]
        assert scope == 3
        assert imprt.has_instance_permission(scope, user=user, action_code="U") is True

        # Should be always True
        assert imprt.has_instance_permission(scope, user=user, action_code="R") is True

    def test_observer_mapping_results(self, imported_import):
        nb_correspondance = db.session.execute(
            sa.select(CorObserverSynthese)
            .join(Synthese, Synthese.id_synthese == CorObserverSynthese.id_synthese)
            .where(Synthese.id_import == imported_import.id_import)
        ).all()

        assert len(nb_correspondance) >= valid_file_taxa_count

    def test_compute_statistics(self, imported_import):
        imprt = imported_import
        actions = imprt.destination.actions

        def distinct_cd_nom():
            return db.session.scalar(
                select(func.count(sa.distinct(Synthese.cd_nom))).where(
                    Synthese.id_import == imprt.id_import
                )
            )

        # non-regression: the statistics of a finished import keep the same keys
        assert set(imprt.statistics) == {"taxa_count", "import_count", "nb_line_valid"}
        statistics_before = dict(imprt.statistics)

        assert distinct_cd_nom() == valid_file_taxa_count
        assert actions.compute_statistics(imprt) == {"taxa_count": valid_file_taxa_count}
        assert actions.compute_statistics(imprt)["taxa_count"] == imprt.statistics["taxa_count"]
        # imprt.statistics is not modified
        assert imprt.statistics == statistics_before

        # the default implementation counts the rows of each entity of the destination
        assert ImportActions.compute_statistics(imprt) == {
            "observation_count": imprt.statistics["import_count"]
        }

        # recomputation after the synthese rows of the import changed
        cd_nom = db.session.scalar(
            select(Synthese.cd_nom).where(Synthese.id_import == imprt.id_import).limit(1)
        )
        db.session.execute(
            sa.delete(Synthese).where(
                Synthese.id_import == imprt.id_import, Synthese.cd_nom == cd_nom
            )
        )
        assert distinct_cd_nom() == valid_file_taxa_count - 1
        assert actions.compute_statistics(imprt) == {"taxa_count": valid_file_taxa_count - 1}
        assert ImportActions.compute_statistics(imprt) == {
            "observation_count": db.session.scalar(
                select(func.count()).where(Synthese.id_import == imprt.id_import)
            )
        }
        assert imprt.statistics == statistics_before

    def test_count_destination_rows(self, imported_import, synthese_import):
        """The rows of several imports, by import and entity, zero for an import without row."""
        imprt = imported_import
        synthese_count = db.session.scalar(
            select(func.count()).where(Synthese.id_import == imprt.id_import)
        )
        assert synthese_count == imprt.statistics["import_count"] > 0
        assert count_destination_rows(
            imprt.destination, [imprt.id_import, synthese_import.id_import]
        ) == {
            imprt.id_import: {"observation": synthese_count},
            synthese_import.id_import: {"observation": 0},
        }

    def test_import_datasets(self, request, prepared_import):
        """
        At the end of the insertion, the datasets of the import (``cor_import_datasets``) are
        those of its transient rows, each once.
        """
        transient_datasets = get_transient_dataset_ids(prepared_import)
        assert transient_datasets
        imprt = request.getfixturevalue("imported_import")
        assert imprt is prepared_import

        id_datasets = db.session.scalars(
            select(CorImportDataset.id_dataset).where(CorImportDataset.id_import == imprt.id_import)
        ).all()
        assert sorted(id_datasets) == transient_datasets
        # the datasets of the observations inserted are among them
        assert set(
            db.session.scalars(
                select(Synthese.id_dataset).where(Synthese.id_import == imprt.id_import)
            )
        ) <= set(id_datasets)

    def test_list_imports(self, imports, users):
        r = self.client.get(url_for("import.get_import_list"))
        assert r.status_code == Unauthorized.code, r.data
        set_logged_user(self.client, users["noright_user"])
        r = self.client.get(url_for("import.get_import_list"))
        assert r.status_code == Forbidden.code, r.data
        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.get_import_list"))
        assert r.status_code == 200, r.data
        json_data = r.get_json()
        validate_json(
            json_data["imports"],
            {
                "definitions": jsonschema_definitions,
                "type": "array",
                "items": {"$ref": "#/definitions/import"},
            },
        )
        imports_ids = {imprt["id_import"] for imprt in json_data["imports"]}
        expected_imports_ids = {
            imports[imprt].id_import for imprt in ["own_import", "associate_import"]
        }
        assert imports_ids == expected_imports_ids

    def test_search_import(self, users, imports, uploaded_import):
        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.get_import_list") + "?search=valid_file")
        assert r.status_code == 200, r.data
        json_data = r.get_json()
        assert json_data["count"] == 1

    def test_order_import(self, users, imports, uploaded_import):
        set_logged_user(self.client, users["user"])
        r_des = self.client.get(url_for("import.get_import_list") + "?sort=id_import")
        assert r_des.status_code == 200, r_des.data
        r_asc = self.client.get(url_for("import.get_import_list") + "?sort=id_import&sort_dir=asc")
        assert r_asc.status_code == 200, r_asc.data
        import_ids_des = [imprt["id_import"] for imprt in r_des.get_json()["imports"]]
        import_ids_asc = [imprt["id_import"] for imprt in r_asc.get_json()["imports"]]
        assert import_ids_des == import_ids_asc[-1::-1]

    def test_get_import(self, users, imports):
        def get(import_name):
            return self.client.get(
                url_for("import.get_one_import", import_id=imports[import_name].id_import)
            )

        assert get("own_import").status_code == Unauthorized.code

        set_logged_user(self.client, users["noright_user"])
        assert get("own_import").status_code == Forbidden.code

        set_logged_user(self.client, users["user"])
        assert get("stranger_import").status_code == Forbidden.code

        set_logged_user(self.client, users["self_user"])
        assert get("associate_import").status_code == Forbidden.code

        set_logged_user(self.client, users["user"])
        assert get("associate_import").status_code == 200
        r = get("own_import")
        assert r.status_code == 200, r.data
        assert r.json["id_import"] == imports["own_import"].id_import

    def test_delete_import(self, users, imported_import):
        imprt = imported_import
        transient_table = imprt.destination.get_transient_table()
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data
        set_logged_user(self.client, users["admin_user"])
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        # TODO: check data from synthese, and import tables are also removed
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 404, r.data
        transient_rows_count = db.session.scalar(
            select(func.count())
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import)
        )
        assert transient_rows_count == 0

    def test_update_import_on_closed_af(self, users, imported_import):
        set_logged_user(self.client, users["admin_user"])
        imprt = imported_import
        obs = db.session.execute(
            select(Synthese).where(Synthese.id_import == imprt.id_import).limit(1)
        ).scalar_one_or_none()
        obs.dataset.acquisition_framework.opened = False
        db.session.flush()
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 409, r.data

    def test_import_upload(self, users):

        with open(tests_path / "files" / "synthese" / "simple_file.csv", "rb") as f:
            data = {
                "file": (f, "simple_file.csv"),
            }
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["noright_user"])
        with open(tests_path / "files" / "synthese" / "simple_file.csv", "rb") as f:
            data = {
                "file": (f, "simple_file.csv"),
            }
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == Forbidden.code, r.data
            assert "has no permissions to C in IMPORT" in r.json["description"]

        set_logged_user(self.client, users["user"])

        # test missing file
        with open(tests_path / "files" / "synthese" / "simple_file.csv", "rb") as f:
            data = {}
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == BadRequest.code, r.data

        with open(tests_path / "files" / "synthese" / "simple_file.csv", "rb") as f:
            data = {"file": (f, "simple_file.csv")}
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == 200, r.data

        imprt = db.session.get(TImports, r.json["id_import"])
        assert imprt.source_file is not None
        assert imprt.full_file_name == "simple_file.csv"

    def test_import_error(self, users, import_datasets):
        set_logged_user(self.client, users["user"])
        with open(tests_path / "files" / "synthese" / "empty.csv", "rb") as f:
            data = {"file": (f, "empty.csv")}
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == 400, r.data
            assert r.json["description"] == "Impossible to upload empty files"

        with open(tests_path / "files" / "synthese" / "starts_with_empty_line.csv", "rb") as f:
            data = {"file": (f, "starts_with_empty_line.csv")}
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == 400, r.data
            assert r.json["description"] == "File must start with columns"

    def test_import_upload_after_preparation(self, prepared_import):
        imprt = prepared_import
        # TODO: check old table does not exist
        # old_file_name = decoded_import.full_file_name
        set_logged_user(self.client, imprt.authors[0])
        with open(tests_path / "files" / "synthese" / "utf8_file.csv", "rb") as f:
            data = {
                "file": (f, "utf8_file.csv"),
            }
            r = self.client.put(
                url_for("import.upload_file", import_id=imprt.id_import),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
            assert r.status_code == 200, r.data
        db.session.refresh(imprt)
        assert imprt.source_file is not None
        assert imprt.source_count == None
        assert imprt.loaded == False
        assert imprt.processed == False
        assert imprt.full_file_name == "utf8_file.csv"
        assert imprt.columns == None
        assert len(imprt.errors) == 0

    def test_import_decode(self, users, uploaded_import):

        imprt = uploaded_import
        data = {
            "encoding": "utf-16",
            "format": "csv",
            "srid": 2154,
            "separator": ";",
        }

        unset_logged_user(self.client)
        db.session.flush()
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["noright_user"])
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, imprt.authors[0])
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == BadRequest.code, r.data
        assert (
            "Erreur d’encodage lors de la lecture du fichier source. Avez-vous sélectionné le bon encodage de votre fichier ?"
            == r.json["description"]
        )

        imprt.full_file_name = "import.csv"
        imprt.detected_encoding = "utf-8"

        with open(tests_path / "files" / "synthese" / "utf8_file.csv", "rb") as f:
            imprt.source_file = f.read()
        db.session.flush()
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == BadRequest.code, r.data

        data["encoding"] = "utf-8"

        with open(tests_path / "files" / "synthese" / "duplicate_column_names.csv", "rb") as f:
            imprt.source_file = f.read()
        db.session.flush()
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == BadRequest.code, r.data
        assert "Duplicates column names" in r.json["description"]

        # with open(tests_path / "files" / "synthese" / "wrong_line_length.csv", "rb") as f:
        #    imprt.source_file = f.read()
        # r = self.client.post(
        #    url_for("import.decode_file", import_id=imprt.id_import), data=data
        # )
        # assert r.status_code == BadRequest.code, r.data
        # assert "Expected" in r.json["description"]

        wrong_separator_data = data.copy()
        wrong_separator_data["separator"] = "sep"
        r = self.client.post(
            url_for("import.decode_file", import_id=imprt.id_import),
            data=wrong_separator_data,
        )
        assert r.status_code == BadRequest.code, r.data

        with open(tests_path / "files" / "synthese" / "utf8_file.csv", "rb") as f:
            imprt.source_file = f.read()
        db.session.flush()
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == 200, r.data

    def test_import_decode_after_preparation(self, users, prepared_import):
        imprt = prepared_import
        data = {
            "encoding": "utf-8",
            "format": "csv",
            "srid": 4326,
            "separator": ";",
        }
        set_logged_user(self.client, users["user"])
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == 200, r.data
        db.session.refresh(imprt)
        assert len(imprt.errors) == 0

    def test_import_preparation(self, users, content_mapped_import):
        imprt = content_mapped_import
        r = self.client.post(url_for("import.prepare_import", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.post(url_for("import.prepare_import", import_id=imprt.id_import))
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.post(url_for("import.prepare_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert frozenset(imprt.erroneous_rows) == valid_file_invalid_rows

    def test_import_columns(self, users, decoded_import):
        imprt = decoded_import

        r = self.client.get(url_for("import.get_import_columns_name", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.get(url_for("import.get_import_columns_name", import_id=imprt.id_import))
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.get_import_columns_name", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert "cd_nom" in r.json

    def test_import_loading(self, users, field_mapped_import):
        imprt = field_mapped_import
        transient_table = imprt.destination.get_transient_table()
        set_logged_user(self.client, users["user"])
        r = self.client.post(url_for("import.load_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert r.json["source_count"] == valid_file_line_count
        assert r.json["loaded"] == True
        transient_rows_count = db.session.execute(
            select(func.count())
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import)
        ).scalar()
        assert transient_rows_count == r.json["source_count"]

    @staticmethod
    def get_transient_rows(imprt):
        transient_table = imprt.destination.get_transient_table()
        rows = db.session.execute(
            select(transient_table).where(transient_table.c.id_import == imprt.id_import)
        ).all()
        return {row.line_no: row._asdict() for row in rows}

    @pytest.mark.parametrize("chunksize", [1, 2, 10000])
    def test_read_import_file(self, field_mapped_import, chunksize):
        imprt = field_mapped_import
        chunks = list(read_import_file(imprt, chunksize=chunksize))
        assert len(chunks) == -(-valid_file_line_count // chunksize)  # ceil
        for chunk in chunks:
            assert list(chunk.columns) == imprt.columns
            assert len(chunk) <= chunksize
        line_numbers = [line_no for chunk in chunks for line_no in chunk.index]
        assert line_numbers == list(range(2, valid_file_line_count + 2))

    @pytest.mark.parametrize("line_numbers", [None, {2}, {3, 7}, set()])
    def test_insert_transient_line_numbers(self, field_mapped_import, line_numbers):
        imprt = field_mapped_import
        transient_table = imprt.destination.get_transient_table()
        assert insert_import_data_in_transient_table(imprt) == valid_file_line_count
        full_rows = self.get_transient_rows(imprt)
        assert sorted(full_rows) == list(range(2, valid_file_line_count + 2))
        if line_numbers is None:
            return  # non-regression on the default call only

        db.session.execute(
            sa.delete(transient_table).where(transient_table.c.id_import == imprt.id_import)
        )
        insert_import_data_in_transient_table(
            imprt,
            chunks=[chunk[chunk.index.isin(line_numbers)] for chunk in read_import_file(imprt)],
        )
        rows = self.get_transient_rows(imprt)
        assert set(rows) == line_numbers
        for line_no, row in rows.items():
            assert row == full_rows[line_no]

    def test_insert_transient_custom_chunks(self, field_mapped_import):
        imprt = field_mapped_import
        nom_cite = db.session.scalars(
            select(BibFields).filter_by(destination=imprt.destination, name_field="nom_cite")
        ).one()
        src_col = imprt.fieldmapping["nom_cite"]["column_src"]
        chunk = next(read_import_file(imprt)).iloc[:2].copy()
        chunk.index = pd.Index([5, 9])
        chunk[src_col] = ["nom cité 5", "nom cité 9"]

        assert insert_import_data_in_transient_table(imprt, chunks=[chunk]) == 8
        rows = self.get_transient_rows(imprt)
        assert set(rows) == {5, 9}
        assert rows[5][nom_cite.source_column] == "nom cité 5"
        assert rows[9][nom_cite.source_column] == "nom cité 9"

    def test_insert_transient_header_only(self, field_mapped_import):
        imprt = field_mapped_import
        imprt.source_file = imprt.source_file.split(b"\n", 1)[0] + b"\n"
        assert all(chunk.empty for chunk in read_import_file(imprt))
        assert insert_import_data_in_transient_table(imprt) == 0
        assert self.get_transient_rows(imprt) == {}

    def test_import_values(self, users, loaded_import):
        imprt = loaded_import

        r = self.client.get(url_for("import.get_import_values", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.get(url_for("import.get_import_values", import_id=imprt.id_import))
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.get_import_values", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        schema = {
            "definitions": jsonschema_definitions,
            "type": "object",
            "patternProperties": {
                "^.*$": {  # keys are synthesis fields
                    "type": "object",
                    "properties": {
                        "nomenclature_type": {"$ref": "#/definitions/nomenclature_type"},
                        "nomenclatures": {  # list of acceptable nomenclatures for this field
                            "type": "array",
                            "items": {"$ref": "#/definitions/nomenclature"},
                            "minItems": 1,
                        },
                        "values": {  # available user values in uploaded file for this field
                            "type": "array",
                            "items": {
                                "type": [
                                    "string",
                                    "null",
                                ],
                            },
                        },
                    },
                    "required": [
                        "nomenclature_type",
                        "nomenclatures",
                        "values",
                    ],
                },
            },
        }
        validate_json(r.json, schema)

    def test_import_preview(self, users, prepared_import):
        imprt = prepared_import

        r = self.client.get(url_for("import.preview_valid_data", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.get(url_for("import.preview_valid_data", import_id=imprt.id_import))
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.preview_valid_data", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert r.json["entities"][0]["n_valid_data"] == imprt.source_count - len(
            valid_file_invalid_rows
        )
        assert r.json["entities"][0]["n_invalid_data"] == len(valid_file_invalid_rows)

    def test_import_invalid_rows(self, users, prepared_import):
        imprt = prepared_import
        r = self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imprt.id_import)
        )
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imprt.id_import)
        )
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imprt.id_import)
        )
        assert r.status_code == 200, r.data
        csvfile = StringIO(r.data.decode("utf-8"))
        invalid_rows = reduce(or_, [rows for _, _, rows in valid_file_expected_errors])
        assert len(csvfile.readlines()) == 1 + len(invalid_rows)  # 1 = header

    def test_import_errors(self, users, prepared_import):
        imprt = prepared_import

        r = self.client.get(url_for("import.get_import_errors", import_id=imprt.id_import))
        assert r.status_code == Unauthorized.code, r.data

        set_logged_user(self.client, users["stranger_user"])
        r = self.client.get(url_for("import.get_import_errors", import_id=imprt.id_import))
        assert r.status_code == Forbidden.code, r.data

        set_logged_user(self.client, users["user"])
        r = self.client.get(url_for("import.get_import_errors", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        invalid_rows = reduce(
            or_, [rows for _, _, rows in valid_file_expected_errors]
        )  # TODO check?
        assert_import_errors(imprt, valid_file_expected_errors)
        validate_json(
            r.json,
            {
                "definitions": jsonschema_definitions,
                "type": "array",
                "items": {
                    "$ref": "#/definitions/error",
                },
            },
        )
        assert len(r.json) == len(valid_file_expected_errors)

    def import_valid_file(self, fieldmapping, import_file_name):

        # Upload step
        with open(tests_path / "files" / "synthese" / import_file_name, "rb") as f:
            test_file_line_count = sum(1 for line in f) - 1  # remove headers
            f.seek(0)
            data = {
                "file": (f, import_file_name),
            }
            r = self.client.post(
                url_for("import.upload_file"),
                data=data,
                headers=Headers({"Content-Type": "multipart/form-data"}),
            )
        assert r.status_code == 200, r.data
        imprt_json = r.get_json()
        imprt = db.session.get(TImports, imprt_json["id_import"])
        assert len(imprt.authors) == 1
        assert imprt_json["date_create_import"]
        assert imprt_json["date_update_import"]
        assert imprt_json["detected_encoding"] == "utf-8"
        assert imprt_json["detected_format"] == "csv"
        assert imprt_json["detected_separator"] == ";"
        assert imprt_json["full_file_name"] == import_file_name

        # Decode step
        data = {
            "encoding": "utf-8",
            "format": "csv",
            "srid": 4326,
            "separator": ";",
        }
        r = self.client.post(url_for("import.decode_file", import_id=imprt.id_import), data=data)
        assert r.status_code == 200, r.data
        validate_json(
            r.json,
            {"definitions": jsonschema_definitions, "$ref": "#/definitions/import"},
        )
        assert imprt.date_update_import
        assert imprt.encoding == "utf-8"
        assert imprt.format_source_file == "csv"
        assert imprt.separator == ";"
        assert imprt.srid == 4326
        assert imprt.columns
        assert len(imprt.columns) == valid_file_column_count
        transient_table = imprt.destination.get_transient_table()
        transient_rows_count = db.session.execute(
            select(func.count())
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import)
        ).scalar()
        assert transient_rows_count == 0

        # Field mapping step
        fieldmapping_values = fieldmapping.copy()
        fieldmapping_values["count_max"] = {"constant_value": 5}
        r = self.client.post(
            url_for("import.set_import_field_mapping", import_id=imprt.id_import),
            data=fieldmapping_values,
        )
        assert r.status_code == 200, r.data
        validate_json(
            r.json,
            {"definitions": jsonschema_definitions, "$ref": "#/definitions/import"},
        )
        assert r.json["fieldmapping"] == fieldmapping_values

        # Loading step
        r = self.client.post(url_for("import.load_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert r.json["source_count"] == valid_file_line_count
        assert imprt.source_count == valid_file_line_count
        assert imprt.loaded == True
        transient_rows_count = db.session.execute(
            select(func.count())
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import)
        ).scalar()
        assert transient_rows_count == test_file_line_count

        # Content mapping step
        contentmapping = (
            db.session.execute(
                sa.select(ContentMapping).filter_by(label="Nomenclatures SINP (labels)")
            )
            .unique()
            .scalar_one()
        )
        r = self.client.post(
            url_for("import.set_import_content_mapping", import_id=imprt.id_import),
            data=contentmapping.values,
        )
        assert r.status_code == 200, r.data
        data = r.get_json()
        validate_json(
            data,
            {"definitions": jsonschema_definitions, "$ref": "#/definitions/import"},
        )
        assert data["contentmapping"] == contentmapping.values

        # Prepare data before import
        r = self.client.post(url_for("import.prepare_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        validate_json(
            r.json,
            {"definitions": jsonschema_definitions, "$ref": "#/definitions/import"},
        )
        assert_import_errors(imprt, valid_file_expected_errors)

        # Get errors
        r = self.client.get(url_for("import.get_import_errors", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert len(r.json) == len(valid_file_expected_errors)

        # Get valid data (preview)
        r = self.client.get(url_for("import.preview_valid_data", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        assert r.json["entities"][0]["n_valid_data"] == imprt.source_count - len(
            valid_file_invalid_rows
        )
        assert r.json["entities"][0]["n_invalid_data"] == len(valid_file_invalid_rows)

        # Get invalid data
        # The with block forcefully close the request context, which may stay open due
        # to the usage of stream_with_context in this route.
        with self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imprt.id_import)
        ) as r:
            assert r.status_code == 200, r.data
            csv = r.data.decode("utf-8")
            assert len(csv.split("\n")) - 1 > 0

        # Import step
        r = self.client.post(url_for("import.import_valid_data", import_id=imprt.id_import))
        assert r.status_code == 200, r.data
        data = r.get_json()
        validate_json(
            data,
            {"definitions": jsonschema_definitions, "$ref": "#/definitions/import"},
        )
        transient_rows_count = db.session.execute(
            select(func.count())
            .select_from(transient_table)
            .where(transient_table.c.id_import == imprt.id_import)
        ).scalar()
        assert transient_rows_count == 0
        assert (
            valid_file_line_count - len(valid_file_invalid_rows) == imprt.statistics["import_count"]
        )
        assert valid_file_taxa_count == imprt.statistics["taxa_count"]
        assert (
            Synthese.query.filter_by(id_import=imprt.id_import).count()
            == imprt.statistics["import_count"]
        )
        return imprt

    def test_import_valid_file(self, users, fieldmapping, import_file_name):
        set_logged_user(self.client, users["user"])
        imprt = self.import_valid_file(fieldmapping, import_file_name)
        # Delete step
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data

    @pytest.mark.parametrize("insert_batch_size", INSERT_BATCH_SIZES)
    def test_import_valid_file_insert_batches(
        self, users, fieldmapping, import_file_name, monkeypatch, insert_batch_size
    ):
        """Every valid row is inserted in the synthese, whatever the insert batch size."""
        monkeypatch.setitem(
            current_app.config["IMPORT"],
            "INSERT_BATCH_SIZE",
            get_insert_batch_size(insert_batch_size, valid_file_line_count),
        )
        set_logged_user(self.client, users["user"])
        # import_valid_file checks that every valid row was inserted in the synthese
        self.import_valid_file(fieldmapping, import_file_name)

    def test_uuid_generation(self, users, fieldmapping, import_file_name, monkeypatch):
        set_logged_user(self.client, users["user"])
        monkeypatch.setitem(current_app.config["IMPORT"], "DEFAULT_GENERATE_MISSING_UUID", True)
        field = db.session.execute(
            sa.select(BibFields).filter_by(name_field="unique_id_sinp_generate")
        ).scalar_one()
        field.display = False
        db.session.commit()
        field_mapping_without_autogenerate = fieldmapping.copy()
        field_mapping_without_autogenerate.pop("unique_id_sinp_generate", None)
        imprt = self.import_valid_file(field_mapping_without_autogenerate, import_file_name)
        synthese_records = db.session.scalars(
            sa.select(Synthese).where(Synthese.id_import == imprt.id_import)
        ).all()
        assert all(
            rec.unique_id_sinp is not None for rec in synthese_records
        ), "UUIDs should be generated even with display=False"
        # Cleanup
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data

        monkeypatch.setitem(current_app.config["IMPORT"], "DEFAULT_GENERATE_MISSING_UUID", False)
        imprt = self.import_valid_file(field_mapping_without_autogenerate, import_file_name)
        synthese_records = db.session.scalars(
            sa.select(Synthese).where(Synthese.id_import == imprt.id_import)
        ).all()

        # Count records with NULL UUIDs
        null_uuid_count = sum(1 for rec in synthese_records if rec.unique_id_sinp is None)

        assert null_uuid_count == 3, "All UUID should be null when generation is disabled"

        # Cleanup
        r = self.client.delete(url_for("import.delete_import", import_id=imprt.id_import))
        assert r.status_code == 200, r.data

    @pytest.mark.parametrize(
        "autogenerate, import_file_name,fieldmapping_preset_name", [(False, "geom_file.csv", None)]
    )
    def test_import_geometry_file(self, area_restriction, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.INVALID_ATTACHMENT_CODE, "codecommune", frozenset([3])),
                (ImportCodeError.INVALID_ATTACHMENT_CODE, "codedepartement", frozenset([5])),
                (ImportCodeError.INVALID_ATTACHMENT_CODE, "codemaille", frozenset([7])),
                (
                    ImportCodeError.MULTIPLE_GEO_INFO_WARNING,
                    "Champs géométriques",
                    frozenset([8, 9, 10, 11, 15, 22]),
                ),
                (ImportCodeError.NO_GEOM, "Champs géométriques", frozenset([16])),
                (ImportCodeError.INVALID_GEOMETRY, "WKT", frozenset([17])),
                (ImportCodeError.GEOMETRY_OUTSIDE, "Champs géométriques", frozenset([18, 19])),
                (ImportCodeError.MISSING_VALUE, "latitude", frozenset([21])),
                (ImportCodeError.MISSING_VALUE, "longitude", frozenset([20])),
            },
        )
        transient_table = prepared_import.destination.get_transient_table()

        geoms = db.session.execute(
            select(
                transient_table.c.line_no,
                transient_table.c.the_geom_local,
            )
            .where(transient_table.c.id_import == prepared_import.id_import)
            .order_by(transient_table.c.line_no)
        ).fetchall()

        def get_geom_from_code(code: str) -> WKTElement:
            return db.session.execute(select(LAreas.geom).where(LAreas.area_code == code)).scalar()

        def geom_are_equal(geom1, geom2):
            return db.session.execute(select(func.ST_Equals(geom1, geom2))).scalar()

        line_expected_geom = {
            "maille": [8],
            "commune": [2, 22],
            "département": [4],
            "wkt": [9, 11, 12, 15],
            "x/y": [10, 13, 14],
        }
        for line_no, geom in geoms:
            if line_no in line_expected_geom["commune"]:
                assert geom is not None, f"Ligne {line_no}: géométrie manquante"
                assert geom_are_equal(
                    geom, get_geom_from_code("13088")
                ), f"Ligne {line_no}: géométrie ne correspond pas, type attendu commune"
            if line_no in line_expected_geom["département"]:
                assert geom is not None, f"Ligne {line_no}: géométrie manquante"
                assert geom_are_equal(
                    geom, get_geom_from_code("13")
                ), f"Ligne {line_no}: géométrie ne correspond pas, type attendu département"
            elif line_no in line_expected_geom["maille"]:
                assert geom is not None, f"Ligne {line_no}: géométrie manquante"
                assert geom_are_equal(
                    geom, get_geom_from_code("5kmL93E0905N6250")
                ), f"Ligne {line_no}: géométrie ne correspond pas, type attendu maille"
            elif line_no == line_expected_geom["wkt"]:
                assert geom is not None, f"Ligne {line_no}: géométrie WKT manquante"
                expected = WKTElement("POINT(5.4877 43.3056)", srid=geom.srid)
                assert geom_are_equal(
                    geom, expected
                ), f"Ligne {line_no}: géométrie WKT ne correspond pas"
            elif line_no == line_expected_geom["x/y"]:
                assert geom is not None, f"Ligne {line_no}: géométrie X/Y manquante"
                expected = WKTElement("POINT(5.6 43.5)", srid=geom.srid)
                assert geom_are_equal(
                    geom, expected, 0
                ), f"Ligne {line_no}: géométrie X/Y ne correspond pas"

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("cd_file.csv", None)])
    def test_import_cd_file(self, change_id_list_conf, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.MISSING_VALUE, "cd_nom", frozenset([2, 5, 6])),
                (ImportCodeError.CD_NOM_NOT_FOUND, "cd_nom", frozenset([3, 7, 9, 11])),
                (ImportCodeError.CD_HAB_NOT_FOUND, "cd_hab", frozenset([5, 7, 8])),
                (ImportCodeError.INVALID_INTEGER, "cd_nom", frozenset([12])),
                (ImportCodeError.INVALID_INTEGER, "cd_hab", frozenset([13])),
            },
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("source_pk_file.csv", None)]
    )
    def test_import_source_pk_file(self, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (
                    ImportCodeError.DUPLICATE_ENTITY_SOURCE_PK,
                    "entity_source_pk_value",
                    frozenset([5, 6]),
                ),
            },
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("altitude_file.csv", None)]
    )
    def test_import_altitude_file(self, prepared_import):
        french_dem = has_french_dem()
        if french_dem:
            alti_min_sup_alti_max = frozenset([4, 6, 9])
        else:
            alti_min_sup_alti_max = frozenset([9])
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.ALTI_MIN_SUP_ALTI_MAX, "altitude_min", alti_min_sup_alti_max),
                (ImportCodeError.INVALID_INTEGER, "altitude_min", frozenset([10, 12])),
                (ImportCodeError.INVALID_INTEGER, "altitude_max", frozenset([11, 12])),
            },
        )
        if has_french_dem():
            transient_table = prepared_import.destination.get_transient_table()
            altitudes = db.session.execute(
                select(transient_table.c.altitude_min, transient_table.c.altitude_max)
                .where(transient_table.c.id_import == prepared_import.id_import)
                .order_by(transient_table.c.line_no)
            ).fetchall()
            expected_altitudes = [
                (1389, 1389),
                (10, 1389),
                (5000, 1389),
                (1389, 5000),
                (1389, 10),
                (10, 10),
                (10, 20),
                (20, 10),
                (None, None),
                (None, None),
                (None, None),
            ]
            assert altitudes == expected_altitudes

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("uuid_file.csv", None)])
    def test_import_uuid_file_per_dataset_uuid(
        self, per_dataset_uuid_check, import_datasets, synthese_data, prepared_import
    ):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.DUPLICATE_UUID, "unique_id_sinp", frozenset([3, 4])),
                (ImportCodeError.INVALID_UUID, "unique_id_sinp", frozenset([6])),
            },
        )
        transient_table = prepared_import.destination.get_transient_table()
        unique_id_sinp = db.session.execute(
            select(transient_table.c.unique_id_sinp)
            .where(transient_table.c.id_import == prepared_import.id_import)
            .where(transient_table.c.line_no == 7)
        ).scalar()
        assert unique_id_sinp != None

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("uuid_file.csv", None)])
    def test_import_uuid_file(self, import_datasets, synthese_data, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.DUPLICATE_UUID, "unique_id_sinp", frozenset([3, 4])),
                (ImportCodeError.EXISTING_UUID, "unique_id_sinp", frozenset([5])),
                (ImportCodeError.INVALID_UUID, "unique_id_sinp", frozenset([6])),
            },
        )
        transient_table = prepared_import.destination.get_transient_table()
        unique_id_sinp = db.session.execute(
            select(transient_table.c.unique_id_sinp)
            .where(transient_table.c.id_import == prepared_import.id_import)
            .where(transient_table.c.line_no == 7)
        ).scalar()
        assert unique_id_sinp != None

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("uuid_file.csv", None)])
    def test_check_existing_uuid_from_source(self, synthese_data, loaded_import):
        """
        With ``from_source=True``, existing UUIDs are found on the source column, before the
        dataframe checks fill the destination column.
        """
        from geonature.core.imports.checks.sql import check_existing_uuid, init_rows_validity
        from geonature.core.imports.models import Entity

        imprt = loaded_import
        init_rows_validity(imprt)
        entity = db.session.scalars(
            select(Entity).filter_by(destination=imprt.destination, code="observation")
        ).one()
        uuid_field = db.session.scalars(
            select(BibFields).filter_by(destination=imprt.destination, name_field="unique_id_sinp")
        ).one()
        transient_table = imprt.destination.get_transient_table()
        # the destination column is not filled yet
        assert not db.session.scalar(
            select(func.count())
            .select_from(transient_table)
            .where(
                transient_table.c.id_import == imprt.id_import,
                transient_table.c.unique_id_sinp.isnot(None),
            )
        )

        check_existing_uuid(imprt, entity, uuid_field, skip=True, from_source=True)

        assert_import_errors(
            imprt, {(ImportCodeError.SKIP_EXISTING_UUID, "unique_id_sinp", frozenset([5]))}
        )
        # skipped row: not imported
        assert (
            db.session.scalar(
                select(transient_table.c[entity.validity_column]).where(
                    transient_table.c.id_import == imprt.id_import,
                    transient_table.c.line_no == 5,
                )
            )
            is None
        )
        with pytest.raises(ValueError):
            check_existing_uuid(
                imprt, entity, uuid_field, id_dataset_field=uuid_field, from_source=True
            )

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("dates.csv", None)])
    def test_import_dates_file(self, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.DATE_MIN_SUP_DATE_MAX, "date_min", frozenset({4, 10})),
                (ImportCodeError.DATE_MIN_TOO_HIGH, "date_min", frozenset({3, 4})),
                (ImportCodeError.DATE_MAX_TOO_HIGH, "date_max", frozenset({5})),
                (ImportCodeError.MISSING_VALUE, "date_min", frozenset({12})),
                (ImportCodeError.INVALID_DATE, "date_min", frozenset({13})),
                (ImportCodeError.DATE_MIN_TOO_LOW, "date_min", frozenset({14, 15})),
                (ImportCodeError.DATE_MAX_TOO_LOW, "date_max", frozenset({15})),
                (ImportCodeError.INVALID_DATE, "meta_validation_date", frozenset({17})),
            },
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("digital_proof.csv", None)]
    )
    def test_import_digital_proofs_file(self, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.INVALID_URL_PROOF, "digital_proof", frozenset({3, 5, 6})),
                (
                    ImportCodeError.INVALID_EXISTING_PROOF_VALUE,
                    "id_nomenclature_exist_proof",
                    frozenset({9, 10, 12, 14, 16}),
                ),
            },
        )

    @pytest.mark.parametrize("import_file_name,fieldmapping_preset_name", [("depth.csv", None)])
    def test_import_depth_file(self, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (ImportCodeError.DEPTH_MIN_SUP_ALTI_MAX, "depth_min", frozenset({7})),
            },
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("nomenclatures_file.csv", None)]
    )
    def test_import_nomenclatures_file(self, prepared_import):
        assert_import_errors(
            prepared_import,
            {
                (
                    ImportCodeError.INVALID_NOMENCLATURE,
                    "id_nomenclature_exist_proof",
                    frozenset({3}),
                ),
                (
                    ImportCodeError.INVALID_EXISTING_PROOF_VALUE,
                    "id_nomenclature_exist_proof",
                    frozenset({5, 6, 7, 8}),
                ),
                (
                    ImportCodeError.CONDITIONAL_MANDATORY_FIELD_ERROR,
                    "id_nomenclature_source_status",
                    frozenset({13}),
                ),
            },
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("additional_data.csv", None)]
    )
    def test_import_additional_data(self, imported_import):
        assert_import_errors(
            imported_import,
            set(),
        )
        obs = db.session.scalars(
            sa.select(Synthese)
            .filter_by(id_import=imported_import.id_import)
            .order_by(Synthese.entity_source_pk_value)
        ).all()
        assert [o.additional_data for o in obs] == [
            # json decoded, empty colums are ignored:
            {"a": "A"},
            # json are merged:
            {"a": "A", "b": "B"},
            # strings become new entries with column name as key
            {"a": "A", "additional_data2": "salut"},
            # list recognized as list:
            {"additional_data": [1, 2]},
            # integer and float are recongnized:
            {"additional_data": 3, "additional_data2": 4.2},
            # "" string (not an empty string!) is json-loaded as empty string and kept:
            {"a": "A", "additional_data2": ""},
        ]

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("empty_nomenclatures_file.csv", None)]
    )
    # The frontend used to send the empty value with the "null" key: both keys are accepted
    @pytest.mark.parametrize(
        "add_in_contentmapping",
        [{"STADE_VIE": {"": "17"}}, {"STADE_VIE": {"null": "17"}}],
        ids=["empty_key", "null_key"],
    )
    def test_import_empty_nomenclatures_file(self, imported_import):
        assert_import_errors(
            imported_import,
            set(),
        )
        obs2 = db.session.execute(
            sa.select(Synthese).filter_by(
                id_import=imported_import.id_import, entity_source_pk_value="2"
            )
        ).scalar_one()
        # champs non mappé → valeur par défaut de la synthèse
        assert obs2.nomenclature_determination_method.label_default == "Non renseigné"
        # champs non mappé mais sans valeur par défaut dans la synthèse → NULL
        assert obs2.nomenclature_diffusion_level == None
        # champs mappé mais cellule vide → valeur par défaut de la synthèse
        assert obs2.nomenclature_naturalness.label_default == "Inconnu"
        obs3 = Synthese.query.filter_by(
            id_import=imported_import.id_import, entity_source_pk_value="3"
        ).one()
        # Le champs est vide, mais on doit utiliser la valeur du mapping,
        # et ne pas l’écraser avec la valeur par défaut
        assert obs3.nomenclature_life_stage.label_default == "Alevin"

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("empty_nomenclatures_file.csv", None)]
    )
    @pytest.mark.parametrize(
        "add_in_contentmapping",
        [{"STADE_VIE": {"": "17"}, "NATURALITE": {"": None}}],
    )
    @pytest.mark.parametrize("allow_no_value", [True, False], ids=["allowed", "not_allowed"])
    def test_import_empty_nomenclatures_file_no_value(
        self, no_default_nomenclatures, set_allow_no_value, allow_no_value, imported_import
    ):
        """
        Empty value mapped to null ("no value"): when the destination allows it, empty cells
        are left empty instead of raising INVALID_NOMENCLATURE (see
        test_import_empty_nomenclatures_file_no_default). Otherwise, the null mapping is
        ignored.
        """
        if allow_no_value:
            assert_import_errors(imported_import, set())
        else:
            assert_import_errors(
                imported_import,
                {
                    (
                        ImportCodeError.INVALID_NOMENCLATURE,
                        "id_nomenclature_naturalness",
                        frozenset({3}),
                    )
                },
            )
        obs2 = db.session.scalars(
            sa.select(Synthese).filter_by(
                id_import=imported_import.id_import, entity_source_pk_value="2"
            )
        ).one_or_none()
        if allow_no_value:
            assert obs2.nomenclature_naturalness is None

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("empty_nomenclatures_file.csv", None)]
    )
    def test_import_empty_nomenclatures_file_no_default(
        self, no_default_nomenclatures, imported_import
    ):
        assert_import_errors(
            imported_import,
            {
                (
                    ImportCodeError.INVALID_NOMENCLATURE,
                    "id_nomenclature_naturalness",
                    frozenset({3}),
                ),
            },
        )
        obs3 = db.session.scalars(
            sa.select(Synthese).filter_by(
                id_import=imported_import.id_import, entity_source_pk_value="3"
            )
        ).one()
        # champs non mappé → valeur par défaut de la synthèse
        assert obs3.nomenclature_determination_method.label_default == "Non renseigné"
        # champs non mappé mais sans valeur par défaut dans la synthèse → NULL
        assert obs3.nomenclature_diffusion_level == None
        # Le champs est vide, mais on doit utiliser la valeur du mapping,
        # et ne pas l’écraser avec la valeur par défaut
        assert obs3.nomenclature_life_stage.label_default == "Alevin"

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("multiline_comment_file.csv", None)]
    )
    def test_import_multiline_comment_file(self, users, imported_import):
        assert_import_errors(
            imported_import,
            {
                (ImportCodeError.MISSING_VALUE, "cd_nom", frozenset({2})),
                (ImportCodeError.CD_NOM_NOT_FOUND, "cd_nom", frozenset({3})),
            },
        )

        obs = db.session.scalars(
            sa.select(Synthese).filter_by(id_import=imported_import.id_import)
        ).first()
        assert obs.comment_description == "Cette ligne\nest valide"

        set_logged_user(self.client, users["user"])
        r = self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imported_import.id_import)
        )
        assert r.status_code == 200, r.data
        csvfile = StringIO(r.data.decode("utf-8"))
        csvreader = csv.DictReader(csvfile, delimiter=";")
        rows = list(csvreader)
        assert rows[1]["comment_description"] == "Ligne erronée :\nCD_NOM_NOT_FOUND"

    def test_export_pdf(self, users, imports):
        user = users["user"]
        imprt = imports["own_import"]
        set_logged_user(self.client, user)

        resp = self.client.post(url_for("import.export_pdf", import_id=imprt.id_import))

        assert resp.status_code == 200
        assert resp.data
        assert resp.mimetype == "application/pdf"

    def test_export_pdf_forbidden(self, users, imports):
        user = users["stranger_user"]
        imprt = imports["own_import"]
        set_logged_user(self.client, user)

        resp = self.client.post(url_for("import.export_pdf", import_id=imprt.id_import))

        assert resp.status_code == Forbidden.code

    def test_get_import_source_file(self, users, uploaded_import):
        url = url_for("import.get_import_source_file", import_id=uploaded_import.id_import)

        unset_logged_user(self.client)
        db.session.flush()

        resp = self.client.get(url)
        assert resp.status_code == Unauthorized.code

        set_logged_user(self.client, users["stranger_user"])
        resp = self.client.get(url)
        assert resp.status_code == Forbidden.code

        set_logged_user(self.client, uploaded_import.authors[0])
        resp = self.client.get(url)
        assert resp.status_code == 200
        assert resp.content_length > 0
        assert "text/csv" in resp.mimetype
        assert "attachment" in resp.headers["Content-Disposition"]
        assert uploaded_import.full_file_name in resp.headers["Content-Disposition"]

    def test_get_nomenclatures(self):
        resp = self.client.get(url_for("import.get_nomenclatures"))

        assert resp.status_code == 200
        assert all(
            set(nomenclature.keys()) == {"nomenclature_type", "nomenclatures"}
            for nomenclature in resp.json.values()
        )

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_preset_name", [("multiline_comment_file.csv", None)]
    )
    def test_import_compare_error_line_with_csv(self, users, imported_import, import_file_name):
        """
        This test verify generated errors csv file contains right rows from source file.
        This test does not not verify expected errors of the given imported file, there are other tests for that.
        """
        source_csvfile_path = tests_path / "files" / "synthese" / import_file_name
        with open(source_csvfile_path) as source_csvfile:
            source_csvreader = csv.DictReader(source_csvfile, delimiter=";")
            source_rows = list(source_csvreader)

        set_logged_user(self.client, users["user"])
        r = self.client.get(
            url_for("import.get_import_invalid_rows_as_csv", import_id=imported_import.id_import)
        )
        error_csvfile = StringIO(r.data.decode("utf-8"))
        error_csvreader = csv.DictReader(error_csvfile, delimiter=";")
        error_rows = list(error_csvreader)

        # headers should be equals
        assert source_csvreader.fieldnames == error_csvreader.fieldnames

        for error_number, erroneous_line_number in enumerate(imported_import.erroneous_rows):
            error_row = error_rows[error_number]
            # -1 because source_rows array does not contains the header
            # -1 because source_rows array start at index 0, but line numbering start at index 1
            source_row = source_rows[erroneous_line_number - 1 - 1]
            # this assert verify we get the right source row:
            assert int(source_row["line_number"]) == erroneous_line_number
            # and this is the test purpose assert:
            assert error_row == source_row

    @pytest.mark.parametrize(
        "import_file_name,fieldmapping_unique_dataset_id",
        [
            (
                "jdd_to_import_file.csv",
                {
                    "column_src": "unique_dataset_id",
                },
            )
        ],
    )
    def test_import_jdd_file(self, imported_import, users):
        assert_import_errors(
            imported_import,
            {
                (ImportCodeError.INVALID_UUID, "unique_dataset_id", frozenset({4})),
                (ImportCodeError.DATASET_NOT_FOUND, "unique_dataset_id", frozenset({5})),
                (ImportCodeError.DATASET_NOT_ACTIVE, "unique_dataset_id", frozenset({6})),
                (ImportCodeError.DATASET_NOT_AUTHORIZED, "unique_dataset_id", frozenset({7})),
                (ImportCodeError.CLOSED_ACQUISITION_FRAMEWORK, "unique_dataset_id", frozenset({9})),
                (
                    ImportCodeError.CONDITIONAL_MANDATORY_FIELD_ERROR,
                    "floutage_dee",
                    frozenset({8}),
                ),
            },
        )

    @pytest.mark.parametrize(
        "preset_fieldmapping",
        [
            {
                "__preset__": {
                    "nom_cite": {"constant_value": "test_nomcite"},
                    "altitude_max": {"constant_value": 10},
                    "id_nomenclature_geo_object_nature": {
                        "constant_value": "Inventoriel",
                    },
                }
            }
        ],
    )
    def test_import_upload_preset(self, field_mapped_import, preset_fieldmapping):
        for key, value in preset_fieldmapping["__preset__"].items():
            assert field_mapped_import.fieldmapping[key] == value

    def test_user_matching_process(self, field_mapped_import):
        """
        This function test the user_matching function !!

        """
        with db.session.begin_nested():
            user1 = User(identifiant="user1", nom_role="import", prenom_role="user")
            user2 = User(identifiant="user2", nom_role="import", prenom_role="user2")
            db.session.add(user1)
            db.session.add(user2)

        line_no = insert_import_data_in_transient_table(field_mapped_import)
        assert line_no > 0
        fields = db.session.scalars(
            select(BibFields).where(
                BibFields.name_field.in_(field_mapped_import.fieldmapping.keys()),
                BibFields.type_field == "observers",
                BibFields.id_destination == field_mapped_import.destination.id_destination,
            )
        ).all()
        assert len(fields) > 0
        for field in fields:
            mapping = field_mapped_import.fieldmapping[field.name_field]
            if mapping.get("column_src", None) is not None:
                field_mapped_import.observermapping.update(
                    user_matching(field_mapped_import, field)
                )
        assert len(field_mapped_import.observermapping) == 3
        assert field_mapped_import.observermapping["import user"]["id_role"] == user1.id_role
        assert field_mapped_import.observermapping["import user2"]["id_role"] == user2.id_role

    def test_mixed_observer_mapping(self, imported_import, users):
        """
        This test aimed to check when observers are partially matched in an import
        """
        db.session.flush()
        synthese = (
            db.session.scalars(
                select(Synthese).where(Synthese.id_import == imported_import.id_import)
            )
            .unique()
            .all()
        )
        nom_complet = {
            "user1": users["user"].nom_complet,
            "user2": users["noright_user"].nom_complet,
        }
        assert len(synthese) > 0
        assert set(map(lambda s: s.observers, synthese)) == set(
            [
                f"{nom_complet['user1']}, import user3",
                f"{nom_complet['user1']}",
                f"{nom_complet['user1']}, {nom_complet['user2']}",
            ]
        )
        assert set(map(lambda s: len(s.cor_observers), synthese)) == set([1, 1, 2])
