"""[monitoring] add id_import column to t_individuals and t_marking_events

Revision ID: 7e4b9d20a6f1
Revises: 65d922a77eb5
Create Date: 2026-12-16 10:00:00.000000

"""

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "7e4b9d20a6f1"
down_revision = "65d922a77eb5"
branch_labels = None
depends_on = None

schema = "gn_monitoring"
# Même convention que t_base_sites.id_import : entier nullable, sans clé étrangère ni index
tables = ["t_individuals", "t_marking_events"]
column = "id_import"


def upgrade():
    for table in tables:
        op.add_column(
            table,
            sa.Column(column, sa.Integer(), nullable=True),
            schema=schema,
        )


def downgrade():
    for table in tables:
        op.drop_column(table, column, schema=schema)
