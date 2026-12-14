"""[metadata] add 'Mo' (Modélisation) to STATUT_SOURCE and reference_source to t_datasets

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
    op.execute("""
        INSERT INTO ref_nomenclatures.t_nomenclatures (
            id_type, cd_nomenclature, mnemonique, label_default, definition_default,
            label_fr, definition_fr, source, statut, id_broader, hierarchy, active
        )
        SELECT
            ref_nomenclatures.get_id_nomenclature_type('STATUT_SOURCE'),
            'Mo', 'Mo', 'Modélisation',
            'Modélisation : l''observation est issue d''une modélisation.',
            'Modélisation',
            'Modélisation : l''observation est issue d''une modélisation.',
            'GEONATURE', 'Non validé', 0, '019.004', true
        WHERE NOT EXISTS (
            SELECT 1 FROM ref_nomenclatures.t_nomenclatures
            WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('STATUT_SOURCE')
              AND cd_nomenclature = 'Mo'
        )
        """)
    op.add_column(
        "t_datasets",
        sa.Column("reference_source", sa.Unicode(), nullable=True),
        schema="gn_meta",
    )


def downgrade():
    op.drop_column("t_datasets", "reference_source", schema="gn_meta")
    op.execute("""
        DELETE FROM ref_nomenclatures.t_nomenclatures
        WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('STATUT_SOURCE')
          AND cd_nomenclature = 'Mo'
        """)
