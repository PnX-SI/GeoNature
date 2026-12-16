"""[import] add SKIP_EXISTING_ENTITY error type

Revision ID: c2646cd2cb51
Revises: ed1de98c65aa
Create Date: 2026-12-14 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.schema import Table, MetaData

# revision identifiers, used by Alembic.
revision = "c2646cd2cb51"
down_revision = "ed1de98c65aa"
branch_labels = None
depends_on = None


def upgrade():
    metadata = MetaData()
    bib_errors_types = Table(
        "bib_errors_types", metadata, schema="gn_imports", autoload_with=op.get_bind()
    )
    op.execute(
        sa.insert(bib_errors_types).values(
            error_type="Ignorer les données existantes",
            name="SKIP_EXISTING_ENTITY",
            description=(
                "Les entités existant déjà dans la destination (selon leur identifiant source, "
                "pour l'import d'origine dans le cadre d'une reprise de données) sont ignorées."
            ),
            error_level="WARNING",
        )
    )


def downgrade():
    metadata = MetaData()
    bib_errors_types = Table(
        "bib_errors_types", metadata, schema="gn_imports", autoload_with=op.get_bind()
    )
    # Rows of gn_imports.t_user_errors referencing this error type are deleted by the
    # ON DELETE CASCADE foreign key fk_t_user_error_list_id_error
    op.execute(sa.delete(bib_errors_types).where(bib_errors_types.c.name == "SKIP_EXISTING_ENTITY"))
