from pathlib import Path
import tempfile
from unittest.mock import patch, MagicMock

import pytest
import json
from flask import url_for, current_app
from geoalchemy2.elements import WKTElement
from PIL import Image
from marshmallow import Schema
from pypnnomenclature.models import BibNomenclaturesTypes, TNomenclatures
from sqlalchemy import func, select, exists
from werkzeug.exceptions import Conflict, Forbidden, NotFound, Unauthorized
from werkzeug.datastructures import Headers

from geonature.core.gn_commons.admin import BibFieldAdmin
from geonature.core.gn_commons.models import TAdditionalFields, TMedias, TPlaces, BibTablesLocation
from geonature.core.gn_commons.models.base import TMobileApps, TModules, TParameters, BibWidgets
from geonature.core.gn_commons.repositories import TMediaRepository
from geonature.core.gn_commons.tasks import clean_attachments
from geonature.core.gn_permissions.models import PermObject
from geonature.utils.env import db
from geonature.utils.errors import GeoNatureError
from geonature.core.gn_commons.schemas import CastableField
from geonature.tests.fixtures import fake_smtp
from geonature.utils.config import config

from .utils import set_logged_user
from ..utils.mail.utilsmails import send_mail


class DummySchema(Schema):
    test = CastableField()


@pytest.fixture(scope="function")
def place(users):
    place = TPlaces(place_name="test", role=users["user"])
    with db.session.begin_nested():
        db.session.add(place)
    return place


@pytest.fixture(scope="function")
def additional_field(app, datasets):
    module = db.session.execute(
        select(TModules).where(TModules.module_code == "SYNTHESE")
    ).scalar_one()
    obj = db.session.execute(select(PermObject).where(PermObject.code_object == "ALL")).scalar_one()
    datasets = list(datasets.values())
    additional_field = TAdditionalFields(
        field_name="test",
        field_label="Un label",
        required=True,
        description="une description",
        quantitative=False,
        unity="degré C",
        field_values=[100, 200, 300],
        default_value="100",
        id_widget=1,
    )
    with db.session.begin_nested():
        # Add before assigning relationships to already-persistent objects:
        # SQLAlchemy 2.0 removed cascade_backrefs, so a transient object is no
        # longer auto-added to the session as a side effect of being appended
        # to a persistent object's relationship collection.
        db.session.add(additional_field)
        additional_field.modules = [module]
        additional_field.objects = [obj]
        additional_field.datasets = datasets
    return additional_field


@pytest.fixture(scope="function")
def parameter(users):
    param = TParameters(
        id_organism=users["self_user"].organisme.id_organisme,
        parameter_name="MyTestParameter",
        parameter_desc="TestDesc",
        parameter_value=4,
        parameter_extra_value=12,
    )

    with db.session.begin_nested():
        db.session.add(param)
    return param


@pytest.fixture(scope="function")
def mobile_app():
    mobile_app = TMobileApps(app_code="test_code")

    with db.session.begin_nested():
        db.session.add(mobile_app)
    return mobile_app


@pytest.fixture(scope="function")
def nonexistent_media():
    # media can be None
    return (db.session.scalar(select(func.max(TMedias.id_media)).select_from(TMedias)) or 0) + 1


@pytest.fixture(scope="function")
def media_repository(medium):
    return TMediaRepository(id_media=medium.id_media)


@pytest.mark.usefixtures("client_class")
class TestMedia:
    def test_get_medias(self, medium, users):
        response = self.client.get(
            url_for("gn_commons.get_medias", uuid_attached_row=str(medium.uuid_attached_row))
        )
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.get(
            url_for("gn_commons.get_medias", uuid_attached_row=str(medium.uuid_attached_row))
        )

        assert response.status_code == 200
        assert response.json[0]["id_media"] == medium.id_media

    def test_get_media(self, medium, users):
        response = self.client.get(url_for("gn_commons.get_media", id_media=medium.id_media))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.get(url_for("gn_commons.get_media", id_media=medium.id_media))

        assert response.status_code == 200
        resp_json = response.json
        assert resp_json["id_media"] == medium.id_media
        assert resp_json["title_fr"] == medium.title_fr
        assert resp_json["unique_id_media"] == str(medium.unique_id_media)

        response = self.client.get(url_for("gn_commons.get_media", id_media=99999999))

        assert response.status_code == 404

    def test_delete_media(self, app, medium, users):
        id_media = int(medium.id_media)

        response = self.client.delete(url_for("gn_commons.delete_media", id_media=id_media))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.delete(url_for("gn_commons.delete_media", id_media=id_media))

        assert response.status_code == 200
        assert response.json["resp"] == f"media {id_media} deleted"

        # Re-move file in other side to does not break TemporaryFile context manager
        media_path = medium.base_dir() / medium.media_path
        media_path.rename(media_path.parent / media_path.name[len("deleted_") :])

    def test_create_media(self, medium, users):
        title_fr = "test_test"
        image = Image.new("RGBA", size=(1, 1), color=(155, 0, 0))
        with tempfile.NamedTemporaryFile() as f:
            image.save(f, "png")
            payload = {
                "title_fr": title_fr,
                "media_path": f.name,
                "id_nomenclature_media_type": medium.id_nomenclature_media_type,
                "id_table_location": medium.id_table_location,
            }
            response = self.client.post(url_for("gn_commons.insert_or_update_media"), json=payload)
            assert response.status_code == Unauthorized.code

            set_logged_user(self.client, users["user"])

            # Test route with JSON Data
            response = self.client.post(url_for("gn_commons.insert_or_update_media"), json=payload)

            assert response.status_code == 200
            assert response.json["title_fr"] == title_fr

            # Test route with form data
            response = self.client.post(
                url_for("gn_commons.insert_or_update_media"),
                data=payload,
                content_type="multipart/form-data",
            )

            assert response.status_code == 200
            assert response.json["title_fr"] == title_fr

            # Test route with form data + file
            # @TODO make test if file is given in the form data
            # payload["file"] = f
            # response = self.client.post(
            #     url_for("gn_commons.insert_or_update_media"),
            #     data=payload,
            #     content_type="multipart/form-data",
            # )

            # assert response.status_code == 200
            # assert response.json["title_fr"] == title_fr

    def test_update_media(self, medium, users):
        title_fr = "New title"
        author = "New author"
        payload = {
            "title_fr": title_fr,
            "author": author,
            "media_path": medium.media_path,
            "id_nomenclature_media_type": medium.id_nomenclature_media_type,
        }

        response = self.client.put(
            url_for("gn_commons.delete_media", id_media=medium.id_media), json=payload
        )
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.put(
            url_for("gn_commons.delete_media", id_media=medium.id_media), json=payload
        )
        assert response.status_code == 200
        resp_json = response.json
        assert resp_json["title_fr"] == title_fr
        assert resp_json["author"] == author

    def test_update_media_error(self, medium, users):
        payload = {
            "media_path": "",
        }

        response = self.client.put(
            url_for("gn_commons.delete_media", id_media=medium.id_media), json=payload
        )
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.put(
            url_for("gn_commons.delete_media", id_media=medium.id_media), json=payload
        )
        # FIXME: should not return 500
        assert response.status_code == 500

    def test_get_media_thumb(self, medium, users):
        response = self.client.get(
            url_for("gn_commons.get_media_thumb", id_media=medium.id_media, size=300)
        )
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.get(
            url_for("gn_commons.get_media_thumb", id_media=medium.id_media, size=300)
        )

        # Redirection
        assert response.status_code == 302

    def test_get_media_thumb_not_found(self, nonexistent_media, users):
        response = self.client.get(
            url_for("gn_commons.get_media_thumb", id_media=nonexistent_media, size=300)
        )
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.get(
            url_for("gn_commons.get_media_thumb", id_media=nonexistent_media, size=300)
        )

        assert response.status_code == 404
        assert response.json["description"] == "Media introuvable"


@pytest.mark.usefixtures("client_class")
class TestTMediaRepository:
    def test__init__(self, medium, media_repository):
        assert media_repository.media.id_media == medium.id_media

    def test_persist_media_db_error_not_null(self):
        media = TMediaRepository()

        with pytest.raises(Exception) as e:
            media._persist_media_db()

        assert "NotNullViolation" in str(e.value)

    def test_persist_media_error_exists(self, media_repository):
        media_repository.media.id_nomenclature_media_type = 0

        with pytest.raises(Exception) as e:
            media_repository._persist_media_db()

        assert "type didn't match" in str(e.value)

    def test_header_content_type(self, medium, media_repository):
        media_repository.data["id_nomenclature_media_type"] = medium.id_nomenclature_media_type

        test = media_repository.test_header_content_type("image")

        assert test

    def test_test_url_none(self, media_repository):
        media_repository.data["media_url"] = None
        test = media_repository.test_url()

        assert test is None

    @pytest.mark.skip(reason="TODO: mock external request")
    def test_test_url(self, medium, media_repository):
        media_repository.data["media_url"] = "https://google.com/"
        media_repository.data["id_nomenclature_media_type"] = medium.id_nomenclature_media_type

        with pytest.raises(GeoNatureError) as e:
            media_repository.test_url()

        assert "Il y a un problème avec l'URL renseignée" in str(e.value)

    @pytest.mark.skip(reason="TODO: mock external request")
    def test_test_url_wrong_url(self, media_repository):
        media_repository.data["media_url"] = "https://google.com/notfound"

        with pytest.raises(GeoNatureError) as e:
            media_repository.test_url()

        assert "la réponse est différente de 200" in str(e.value)

    @pytest.mark.skip(reason="TODO: mock external request")
    def test_test_url_wrong_image_url(self, medium, media_repository):
        media_repository.data["media_url"] = "https://www.youtube.com/watch?v=vRfl0ies5GY"
        media_repository.data["id_nomenclature_media_type"] = medium.id_nomenclature_media_type

        with pytest.raises(GeoNatureError) as e:
            media_repository.test_url()

        assert "le format du lien" in str(e.value)

    @pytest.mark.skip(reason="TODO: mock external request")
    def test_test_url_wrong_video(self, media_repository):
        media_repository.data["media_url"] = "https://www.google.com/"
        photo_type = db.session.execute(
            select(TNomenclatures).where(
                BibNomenclaturesTypes.mnemonique == "TYPE_MEDIA",
                TNomenclatures.mnemonique == "Vidéo Youtube",
            )
        ).scalar_one()
        media_repository.data["id_nomenclature_media_type"] = photo_type.id_nomenclature

        with pytest.raises(GeoNatureError) as e:
            media_repository.test_url()

        assert "l'URL n est pas valide pour le type de média choisi" in str(e.value)


@pytest.mark.parametrize(
    "test_media_type,test_media_url,test_wrong_url",
    [
        ("Vidéo Youtube", "http://youtube.com/", "http://you.com/"),
        ("Vidéo Dailymotion", "http://dailymotion.com/", "http://daily.com/"),
        ("Vidéo Vimeo", "http://vimeo.com/", "http://vim.org/"),
    ],
)
class TestTMediaRepositoryVideoLink:
    def test_test_video_link(self, medium, test_media_type, test_media_url, test_wrong_url):
        # Need to create a video link
        photo_type = db.session.execute(
            select(TNomenclatures)
            .join(BibNomenclaturesTypes, BibNomenclaturesTypes.id_type == TNomenclatures.id_type)
            .where(
                BibNomenclaturesTypes.mnemonique == "TYPE_MEDIA",
                TNomenclatures.mnemonique == test_media_type,
            )
        ).scalar_one()
        media = TMediaRepository(id_media=medium.id_media)
        media.data["id_nomenclature_media_type"] = photo_type.id_nomenclature
        media.data["media_url"] = test_media_url

        test = media.test_video_link()

        assert test

    def test_test_video_link_wrong(self, medium, test_media_type, test_media_url, test_wrong_url):
        # Need to create a video link
        photo_type = db.session.execute(
            select(TNomenclatures)
            .join(BibNomenclaturesTypes, BibNomenclaturesTypes.id_type == TNomenclatures.id_type)
            .where(
                BibNomenclaturesTypes.mnemonique == "TYPE_MEDIA",
                TNomenclatures.mnemonique == test_media_type,
            )
        ).scalar_one()
        media = TMediaRepository(id_media=medium.id_media)
        media.data["id_nomenclature_media_type"] = photo_type.id_nomenclature
        # WRONG URL:
        media.data["media_url"] = test_wrong_url

        test = media.test_video_link()

        assert not test


@pytest.mark.parametrize(
    "test_media_type,test_content_type",
    [
        ("Photo", "wrong"),
        ("Audio", "wrong"),
        ("Vidéo (fichier)", "wrong"),
        ("PDF", "wrong"),
        ("Page web", "wrong"),
    ],
)
class TestTMediaRepositoryHeader:
    def test_header_content_type_wrong(self, medium, test_media_type, test_content_type):
        photo_type = db.session.execute(
            select(TNomenclatures)
            .join(BibNomenclaturesTypes, BibNomenclaturesTypes.id_type == TNomenclatures.id_type)
            .where(
                BibNomenclaturesTypes.mnemonique == "TYPE_MEDIA",
                TNomenclatures.mnemonique == test_media_type,
            )
        ).scalar_one()
        media = TMediaRepository(id_media=medium.id_media)
        media.data["id_nomenclature_media_type"] = photo_type.id_nomenclature

        test = media.test_header_content_type(test_content_type)

        assert not test


@pytest.mark.usefixtures("client_class")
class TestModules:
    def test_list_modules(self, users):
        response = self.client.get(url_for("gn_commons.list_modules", exclude="GEONATURE"))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["noright_user"])
        response = self.client.get(url_for("gn_commons.list_modules", exclude="GEONATURE"))
        assert response.status_code == 200
        assert len(response.json) == 0

        set_logged_user(self.client, users["admin_user"])
        response = self.client.get(url_for("gn_commons.list_modules", exclude="GEONATURE"))
        assert response.status_code == 200
        assert len(response.json) > 0

        set_logged_user(self.client, users["admin_user"])
        response = self.client.get(url_for("gn_commons.list_modules"))
        assert response.status_code == 200
        assert len(response.json) > 0

    def test_list_module_exclude(self, users):
        excluded_module = "GEONATURE"

        set_logged_user(self.client, users["admin_user"])

        response = self.client.get(
            url_for("gn_commons.list_modules"), query_string={"exclude": [excluded_module]}
        )

        assert response.status_code == 200
        assert excluded_module not in [module["module_code"] for module in response.json]

    def test_get_module(self):
        module_code = "GEONATURE"

        response = self.client.get(url_for("gn_commons.get_module", module_code=module_code))

        assert response.status_code == 200
        assert response.json["module_code"] == module_code

    def test_get_module_not_found(self):
        response = self.client.get(
            url_for("gn_commons.get_module", module_code="NOT_A_REAL_MODULE_CODE")
        )
        assert response.status_code == 404


@pytest.mark.usefixtures("client_class")
class TestParameters:
    def test_get_parameters_list(self, parameter):
        response = self.client.get(url_for("gn_commons.get_parameters_list"))

        assert response.status_code == 200
        assert isinstance(response.json, list)
        assert parameter.id_parameter in [resp["id_parameter"] for resp in response.json]

    def test_get_parameter(self, parameter):
        response = self.client.get(
            url_for("gn_commons.get_one_parameter", param_name=parameter.parameter_name)
        )

        assert response.status_code == 200
        assert response.json[0]["id_parameter"] == parameter.id_parameter

    def test_get_parameter_not_found(self):
        response = self.client.get(
            url_for("gn_commons.get_one_parameter", param_name="NOT_A_REAL_PARAM")
        )
        assert response.status_code == 404


@pytest.mark.usefixtures("client_class")
class TestPlaces:
    def test_list_places(self, place, users):
        response = self.client.get(url_for("gn_commons.list_places"))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.get(url_for("gn_commons.list_places"))
        assert response.status_code == 200
        assert place.id_place in [p["properties"]["id_place"] for p in response.json]

        set_logged_user(self.client, users["associate_user"])
        response = self.client.get(url_for("gn_commons.list_places"))
        assert response.status_code == 200
        assert place.id_place not in [p["properties"]["id_place"] for p in response.json]

    def test_add_place(self, users):
        place = TPlaces(
            place_name="test",
            place_geom=WKTElement("POINT (6.058788299560547 44.740515073054915)", srid=4326),
        )
        geofeature = place.as_geofeature()

        response = self.client.post(url_for("gn_commons.add_place"))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["user"])
        response = self.client.post(url_for("gn_commons.add_place"), data=geofeature)
        assert response.status_code == 200
        assert db.session.scalar(
            exists()
            .where(TPlaces.place_name == place.place_name, TPlaces.id_role == users["user"].id_role)
            .select()
        )

        set_logged_user(self.client, users["user"])
        response = self.client.post(url_for("gn_commons.add_place"), data=geofeature)
        assert response.status_code == Conflict.code

    def test_delete_place(self, place, users):
        unexisting_id = (
            db.session.scalar(select(func.max(TPlaces.id_place)).select_from(TPlaces)) + 1
        )
        response = self.client.delete(url_for("gn_commons.delete_place", id_place=unexisting_id))
        assert response.status_code == Unauthorized.code

        set_logged_user(self.client, users["associate_user"])
        response = self.client.delete(url_for("gn_commons.delete_place", id_place=unexisting_id))
        assert response.status_code == NotFound.code

        response = self.client.delete(url_for("gn_commons.delete_place", id_place=place.id_place))
        assert response.status_code == Forbidden.code

        set_logged_user(self.client, users["user"])
        response = self.client.delete(url_for("gn_commons.delete_place", id_place=place.id_place))
        assert response.status_code == 204
        assert not db.session.scalar(exists().where(TPlaces.id_place == place.id_place).select())


@pytest.mark.usefixtures("client_class")
class TestAdditionalFields:
    def test_get_additional_fields(self, datasets, additional_field):
        id_dataset = datasets["own_dataset"].id_dataset
        query_string = {"module_code": "SYNTHESE", "object_code": "ALL", "id_dataset": id_dataset}
        response = self.client.get(
            url_for("gn_commons.get_additional_fields"), query_string=query_string
        )

        assert response.status_code == 200
        data = response.get_json()
        for f in data:
            for m in f["modules"]:
                assert m["module_code"] == "SYNTHESE"
            for o in f["objects"]:
                assert o["code_object"] == "ALL"
            assert {d["id_dataset"] for d in f["datasets"]} == {
                d.id_dataset for d in datasets.values()
            }
        # check mandatory column are here
        addi_one = data[0]
        assert "type_widget" in addi_one
        assert "bib_nomenclature_type" in addi_one
        assert "code_nomenclature_type" in addi_one

        # test default value has been casted
        assert type(addi_one["default_value"]) is int

    def test_get_additional_fields_multi_module(self, datasets, additional_field):
        response = self.client.get(
            url_for("gn_commons.get_additional_fields"),
            query_string={"module_code": "GEONATURE,SYNTHESE"},
        )

        for f in response.json:
            for m in f["modules"]:
                assert m["module_code"] == "SYNTHESE"

    def test_get_additional_fields_not_exist_in_module(self):
        response = self.client.get(
            url_for("gn_commons.get_additional_fields"), query_string={"module_code": "VALIDATION"}
        )

        data = response.json
        # TODO: Do better than that:
        assert len(data) == 0

    def test_get_additional_fields_multi_datasets(self, datasets, additional_field):
        list_id_datasets = [datasets[name].id_dataset for name in list(datasets.keys())[:2]]
        str_list_id_datasets = ",".join([str(i) for i in list_id_datasets])

        response = self.client.get(
            url_for("gn_commons.get_additional_fields"),
            query_string={"id_dataset": str_list_id_datasets},
        )

        assert response.status_code == 200

        data = response.json
        result_set_id_datasets = set()
        for add_field in data:
            for dataset in add_field["datasets"]:
                result_set_id_datasets.add(dataset["id_dataset"])
        assert set(list_id_datasets).issubset(result_set_id_datasets)

    def test_get_additional_fields_multi_objects(self, additional_field):
        list_object_codes = ["ALL", "UNKNOWN_OBJECT"]
        str_list_object_codes = ",".join(list_object_codes)
        response = self.client.get(
            url_for("gn_commons.get_additional_fields"),
            query_string={"object_code": str_list_object_codes},
        )

        assert response.status_code == 200

        data = response.json
        for add_field in data:
            assert "ALL" in [o["code_object"] for o in add_field["objects"]]

    def test_get_additional_fields_no_dataset(self, datasets, additional_field):
        response = self.client.get(
            url_for("gn_commons.get_additional_fields"),
            query_string={"id_dataset": "null"},
        )

        assert response.status_code == 200
        data = response.json
        assert additional_field.id_field not in [f["id_field"] for f in data]
        # every field genuinely returned by this filter must have no dataset attached
        assert all(len(f["datasets"]) == 0 for f in data)

    def test_additional_field_admin(self, app, users, module, perm_object):
        anon_req = self.client.get("/admin/tadditionalfields/new/?url=/admin/tadditionalfields/")
        assert anon_req.status_code == Unauthorized.code

        set_logged_user(self.client, users["admin_user"])
        form_values = {
            "field_label": "pytest_valid",
            "field_name": "pytest_valid",
            "module": module.id_module,
            "objects": [perm_object.id_object],
            "type_widget": db.session.execute(select(BibWidgets).filter_by(widget_name="select"))
            .scalar_one()
            .id_widget,
            "field_values": json.dumps([{"label": "un", "value": 1}]),
        }

        req = self.client.post(
            "/admin/tadditionalfields/new/?url=/admin/tadditionalfields/",
            data=form_values,
            content_type="multipart/form-data",
        )
        assert req.status_code == 302
        assert db.session.scalar(
            exists().where(TAdditionalFields.field_name == "pytest_valid").select()
        )

        form_values.update(
            {
                "field_label": "pytest_invvalid",
                "field_name": "pytest_invvalid",
                "field_values": json.dumps([{"not_label": "un", "not_value": 1}]),
            }
        )
        req = self.client.post(
            "/admin/tadditionalfields/new/?url=/admin/tadditionalfields/",
            data=form_values,
            content_type="multipart/form-data",
        )
        assert req.status_code != 302
        assert not db.session.scalar(
            exists().where(TAdditionalFields.field_name == "pytest_invvalid").select()
        )

    @pytest.mark.parametrize(
        "value, expected_type",
        [("1", int), ("1.0", int), ("1.5", float), ("1 ans", str), ("1,0", str)],
    )
    def test_castable_field(self, value, expected_type):
        # test the serialization of a model using CastableField
        result = DummySchema().dump({"test": value})
        assert type(result["test"]) == expected_type


@pytest.mark.usefixtures("client_class")
class TestMobileApps:
    def test_get_t_mobile_apps(self, mobile_app):
        import os, shutil, time
        from pathlib import Path

        app_code = mobile_app.app_code
        path_app_in_geonature = Path(current_app.config["MEDIA_FOLDER"], "mobile", app_code)
        settingsPath = path_app_in_geonature / "settings.json"
        try:
            # Create temporary mobile data settings (required by the route)
            if not path_app_in_geonature.exists():
                os.makedirs(path_app_in_geonature.absolute())

            with open(settingsPath.absolute(), "w") as f:
                f.write("{}")
                f.close()

            response = self.client.get(url_for("gn_commons.get_t_mobile_apps"))

            assert response.status_code == 200
            assert type(response.json) == list
            assert app_code in [a["app_code"] for a in response.json]
            assert all("providers" in a for a in response.json)

            response = self.client.get(
                url_for("gn_commons.get_t_mobile_apps"), data=dict(app_code=app_code)
            )
            assert response.status_code == 200
            assert type(response.json) == list
            assert app_code in [a["app_code"] for a in response.json]
            assert all(a["app_code"].lower() == app_code.lower() for a in response.json)

        finally:
            if path_app_in_geonature.exists():
                shutil.rmtree(path_app_in_geonature.absolute())


@pytest.mark.usefixtures("client_class")
class TestTableLocation:
    def test_api_get_id_table_location(self):
        schema = "gn_commons"
        table = "t_medias"
        location = db.session.execute(
            select(BibTablesLocation)
            .where(BibTablesLocation.schema_name == schema)
            .where(BibTablesLocation.table_name == table)
        ).scalar_one()

        response = self.client.get(
            url_for("gn_commons.api_get_id_table_location", schema_dot_table=f"{schema}.{table}")
        )

        assert response.status_code == 200
        assert response.json == location.id_table_location

    def test_api_get_id_table_location_not_found(self):
        schema = "wrongschema"
        table = "wrongtable"

        response = self.client.get(
            url_for("gn_commons.api_get_id_table_location", schema_dot_table=f"{schema}.{table}")
        )

        assert response.status_code == 204  # No content
        assert response.json is None


class TestTasks:
    def test_clean_attachements(self, monkeypatch, celery_eager, medium):
        # Monkey patch the __before_commit_delete not to remove file
        # when deleting the medium, so the clean_attachments can work
        def mock_delete_media(self):
            return None

        monkeypatch.setattr(TMedias, "__before_commit_delete__", mock_delete_media)

        # Remove media to trigger the cleaning
        db.session.delete(medium)
        db.session.commit()

        clean_attachments()

        # File should be removed
        assert not Path(medium.media_path).is_file()


@pytest.mark.usefixtures("client_class")
class TestSendMail:
    def test_send_mail_unauthorized(self):
        url = url_for("gn_commons.send_mail_to_user", id_user=1)
        payload = {"subject": "Test", "message": "Test"}
        resp = self.client.post(url, json=payload)
        assert resp.status_code == 401

    def test_send_mail_form_disabled(self, users, fake_smtp):
        set_logged_user(self.client, users["admin_user"])
        url = url_for("gn_commons.send_mail_to_user", id_user=users["user"].id_role)

        with patch.dict(config, {"SYNTHESE": {"ENABLE_USER_MAIL_FORM": []}}):
            payload = {"subject": "Test", "message": "Test"}
            resp = self.client.post(url, json=payload)
            assert resp.status_code == 400
            assert resp.json["description"] == "Mail form must be enabled in at least one module"

    def test_send_mail_recipient_not_found(self, users, fake_smtp):
        set_logged_user(self.client, users["admin_user"])
        url = url_for("gn_commons.send_mail_to_user", id_user=99999)

        payload = {"subject": "Test", "message": "Test"}
        resp = self.client.post(url, json=payload)
        assert resp.status_code == 404

    def test_send_mail_recipient_no_email(self, users, fake_smtp):
        sender = users["admin_user"]
        recipient = users["user"]
        sender.email = "sender@example.com"
        recipient.email = None

        with db.session.begin_nested():
            db.session.add(sender)
            db.session.add(recipient)

        set_logged_user(self.client, sender)
        url = url_for("gn_commons.send_mail_to_user", id_user=recipient.id_role)

        payload = {"subject": "Test", "message": "Test"}
        resp = self.client.post(url, json=payload)
        assert resp.status_code == 400
        assert resp.json["description"] == "This user has no email"

    def test_send_mail_sender_no_email(self, users, fake_smtp):
        sender = users["admin_user"]
        recipient = users["user"]
        sender.email = None
        recipient.email = "recipient@example.com"

        with db.session.begin_nested():
            db.session.add(sender)
            db.session.add(recipient)

        set_logged_user(self.client, sender)
        url = url_for("gn_commons.send_mail_to_user", id_user=recipient.id_role)

        payload = {"subject": "Test", "message": "Test"}
        resp = self.client.post(url, json=payload)
        assert resp.status_code == 400
        assert resp.json["description"] == "You must have an email configured"

    def test_send_mail_success(self, users, fake_smtp):
        sender = users["admin_user"]
        recipient = users["user"]
        sender.email = "sender@example.com"
        recipient.email = "recipient@example.com"

        with db.session.begin_nested():
            db.session.add(sender)
            db.session.add(recipient)

        set_logged_user(self.client, sender)
        url = url_for("gn_commons.send_mail_to_user", id_user=recipient.id_role)

        payload = {"subject": "Test Subject", "message": "Test Message"}
        resp = self.client.post(url, json=payload)

        assert resp.status_code == 204
        assert fake_smtp.called

    def test_send_mail_function_no_content_raises_error(self, app):
        """Test que ValueError est levée si ni msg_body ni msg_html"""
        with app.app_context():
            with pytest.raises(ValueError, match="Either msg_body or msg_html must be supplied"):
                send_mail(
                    recipients=["test@example.com"],
                    subject="Test Subject",
                    msg_html=None,
                    msg_body=None,
                )

    def test_send_mail_function_success(self, app):
        """Test avec contenu texte uniquement"""
        with app.app_context():
            app.config["MAIL_DEFAULT_SENDER"] = "test@example.com"
            with patch("geonature.utils.mail.utilsmails.MAIL.connect") as mock_connect:
                mock_conn = MagicMock()
                mock_connect.return_value.__enter__.return_value = mock_conn

                send_mail(
                    recipients=["test@example.com"],
                    subject="Test Subject",
                    msg_body="Test body",
                    msg_html="<p>HTML</p>",
                )

                mock_conn.send.assert_called_once()
                msg = mock_conn.send.call_args[0][0]
                assert msg.body == "Test body"
                assert msg.html == "<p>HTML</p>"

    def test_send_mail_function_fallback_to_mail_username(self, app):
        """Test fallback sur MAIL_USERNAME si MAIL_DEFAULT_SENDER non défini"""
        with app.app_context():
            app.config["MAIL_DEFAULT_SENDER"] = None
            app.config["MAIL_USERNAME"] = "user@example.com"

            with patch("geonature.utils.mail.utilsmails.MAIL.connect") as mock_connect:
                mock_conn = MagicMock()
                mock_connect.return_value.__enter__.return_value = mock_conn

                send_mail(recipients=["test@example.com"], subject="Test", msg_html="<p>Test</p>")

                msg = mock_conn.send.call_args[0][0]
                assert msg.sender == "user@example.com"

    def test_send_mail_function_with_reply_to_string(self, app):
        """Test avec reply_to en tant que chaîne"""
        with app.app_context():
            app.config["MAIL_USERNAME"] = "user@example.com"

            with patch("geonature.utils.mail.utilsmails.MAIL.connect") as mock_connect:
                mock_conn = MagicMock()
                mock_connect.return_value.__enter__.return_value = mock_conn

                send_mail(
                    recipients=["test@example.com"],
                    subject="Test",
                    msg_html="<p>Test</p>",
                    reply_to="support@example.com",
                )

                msg = mock_conn.send.call_args[0][0]
                assert msg.reply_to == "support@example.com"
