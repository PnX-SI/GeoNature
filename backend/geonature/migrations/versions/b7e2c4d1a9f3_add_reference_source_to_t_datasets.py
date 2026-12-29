"""[metadata] add reference_source to t_datasets

Revision ID: b7e2c4d1a9f3
Revises: 430b91e18efa
Create Date: 2026-12-14 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "b7e2c4d1a9f3"
down_revision = "430b91e18efa"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "t_datasets",
        sa.Column("reference_source", sa.Unicode(), nullable=True),
        schema="gn_meta",
    )


def downgrade():
    op.drop_column("t_datasets", "reference_source", schema="gn_meta")
