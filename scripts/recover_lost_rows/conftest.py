"""
Fixtures de GeoNature pour lancer test_recover_lost_rows.py hors de l'arborescence de GeoNature
(ce dossier est hors de ``testpaths`` : la suite de GeoNature ne les lance pas).
"""

import pytest

from utils_flask_sqla.tests.fixtures import *
from geonature.tests.fixtures import *
from geonature.tests.fixtures import _app, _session, app, users
from geonature.tests.imports.fixtures import *
from pypnusershub.tests.fixtures import teardown_logout_user


@pytest.fixture(scope="session", autouse=True)
def _create_users_first(users):
    """Crée la fixture de session `users` avant toute transaction de test : créée dans le
    SAVEPOINT d'un test, elle serait annulée avec lui et manquerait aux suivants."""
    return users
