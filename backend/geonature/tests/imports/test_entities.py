import pytest
import sqlalchemy as sa

from geonature.core.imports.utils import (
    count_destination_rows,
    get_destination_entities,
    get_not_nullable_columns,
    get_transient_dataset_ids,
)
from geonature.utils.env import db
from geonature.core.imports.models import Destination, Entity, TImports

# The session-scoped ``users`` fixture must be set up before the other fixtures of the file
pytestmark = pytest.mark.usefixtures("users")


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


def get_destination(code):
    """A destination; skip the test if it is not installed."""
    destination = db.session.scalar(sa.select(Destination).filter_by(code=code))
    if destination is None:
        pytest.skip(f"destination {code} not installed")
    return destination


class TestDestinationUtils:
    """Helpers of ``geonature.core.imports.utils`` on the entities of a destination."""

    @pytest.mark.parametrize(
        "destination_code,expected_codes",
        [("synthese", ["observation"]), ("occhab", ["station", "habitat"])],
    )
    def test_get_destination_entities(self, destination_code, expected_codes):
        """Every entity of the destination, parents first (``Entity.order``)."""
        destination = get_destination(destination_code)
        entities = get_destination_entities(destination)
        assert [entity.code for entity in entities] == expected_codes
        assert [entity.order for entity in entities] == sorted(entity.order for entity in entities)
        assert {entity.id_entity for entity in entities} == set(
            db.session.scalars(
                sa.select(Entity.id_entity).where(
                    Entity.id_destination == destination.id_destination
                )
            )
        )

    @pytest.mark.parametrize("destination_code", ["synthese", "occhab"])
    def test_count_destination_rows_without_rows(self, users, destination_code):
        """A count (zero) for every given import and every entity, in ``Entity.order``."""
        destination = get_destination(destination_code)
        with db.session.begin_nested():
            imports = [TImports(destination=destination, authors=[users["user"]]) for _ in "ab"]
            db.session.add_all(imports)
        id_imports = [imprt.id_import for imprt in imports]
        codes = [entity.code for entity in get_destination_entities(destination)]

        assert count_destination_rows(destination, []) == {}
        counts = count_destination_rows(destination, iter(id_imports))
        assert counts == {id_import: {code: 0 for code in codes} for id_import in id_imports}
        assert all(list(entity_counts) == codes for entity_counts in counts.values())

    @pytest.mark.parametrize("destination_code", ["synthese", "occhab"])
    def test_get_transient_dataset_ids(self, users, datasets, destination_code):
        """
        The datasets of all the transient rows of the import, whatever their validity (sorted,
        distinct, without None).
        """
        destination = get_destination(destination_code)
        transient_table = destination.get_transient_table()
        dataset_column = destination.actions.get_dataset_transient_column_name()
        columns = destination.validity_columns
        with db.session.begin_nested():
            imprt, other = [
                TImports(destination=destination, authors=[users["user"]]) for _ in "ab"
            ]
            db.session.add_all([imprt, other])
        ids = {
            name: datasets[name].id_dataset
            for name in (
                "own_dataset",
                "associate_dataset",
                "stranger_dataset",
                "orphan_dataset",
                "belong_af_1",
            )
        }
        valid = {column: True for column in columns}
        erroneous = {column: False for column in columns}
        no_entity = {column: None for column in columns}
        rows = [
            (imprt, "own_dataset", valid),
            (imprt, "own_dataset", valid),  # same dataset twice
            (imprt, "associate_dataset", erroneous),
            (imprt, "stranger_dataset", no_entity),
            (imprt, None, valid),  # no dataset
            (other, "belong_af_1", valid),  # another import
        ]
        expected = {"own_dataset", "associate_dataset", "stranger_dataset"}
        if len(columns) > 1:
            # an erroneous entity and a valid one
            mixed = {**no_entity, columns[0]: False, columns[-1]: True}
            rows.append((imprt, "orphan_dataset", mixed))
            expected.add("orphan_dataset")
        db.session.execute(
            sa.insert(transient_table).values(
                [
                    {
                        "id_import": row_import.id_import,
                        "line_no": line_no,
                        dataset_column: ids[dataset] if dataset is not None else None,
                        **validity,
                    }
                    for line_no, (row_import, dataset, validity) in enumerate(rows, start=2)
                ]
            )
        )

        assert get_transient_dataset_ids(imprt) == sorted(ids[name] for name in expected)
