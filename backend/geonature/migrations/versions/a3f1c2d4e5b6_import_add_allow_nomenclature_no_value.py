"""[import] add allow_nomenclature_no_value to bib_destinations

Revision ID: a3f1c2d4e5b6
Revises: 05288e58df3e
Create Date: 2026-11-29 15:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "a3f1c2d4e5b6"
down_revision = "05288e58df3e"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "bib_destinations",
        sa.Column(
            "allow_nomenclature_no_value",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
            comment=(
                "Allow the empty value of single-valued nomenclature fields to be mapped to "
                "'no value' (empty cells are left empty) during the content mapping step"
            ),
        ),
        schema="gn_imports",
    )


def downgrade():
    op.drop_column("bib_destinations", "allow_nomenclature_no_value", schema="gn_imports")
