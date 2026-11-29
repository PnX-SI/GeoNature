import pytest
import sqlalchemy as sa

from geonature.core.imports.utils import get_not_nullable_columns
from geonature.utils.env import db
from geonature.core.imports.models import Entity


def _hierarchy():
    """Build a site -> visit -> observation hierarchy, plus an unrelated root entity."""
    site = Entity(id_entity=1, code="site")
    visit = Entity(id_entity=2, code="visit", parent=site)
    observation = Entity(id_entity=3, code="observation", parent=visit)
    other = Entity(id_entity=4, code="other")
    return site, visit, observation, other


class TestEntity:
    def test_ancestors(self):
        site, visit, observation, other = _hierarchy()
        assert site.get_ancestors() == []
        assert visit.get_ancestors() == [site]
        assert observation.get_ancestors() == [visit, site]
        assert other.get_ancestors() == []

    def test_is_descendant_of(self):
        site, visit, observation, other = _hierarchy()
        assert observation.is_descendant_of(visit)
        assert observation.is_descendant_of(site)
        assert visit.is_descendant_of(site)
        # an entity is not its own descendant, nor a descendant of its children
        assert not site.is_descendant_of(site)
        assert not site.is_descendant_of(observation)
        assert not observation.is_descendant_of(other)


@pytest.mark.usefixtures("temporary_transaction")
class TestNotNullableColumns:
    def test_get_not_nullable_columns(self):
        db.session.execute(sa.text("""
                CREATE TEMPORARY TABLE tmp_destination (
                    id serial PRIMARY KEY,
                    identity_col integer GENERATED ALWAYS AS IDENTITY,
                    required_col varchar NOT NULL,
                    default_col varchar NOT NULL DEFAULT 'x',
                    nullable_col varchar
                ) ON COMMIT DROP
                """))
        table = sa.Table("tmp_destination", sa.MetaData(), autoload_with=db.session.connection())
        assert get_not_nullable_columns(table) == {"required_col"}
