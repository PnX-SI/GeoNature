"""[monitoring] set t_base_visits.id_base_site NOT NULL

Revision ID: b7d2e9f4a1c8
Revises: 65d922a77eb5
Create Date: 2026-12-08 00:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "b7d2e9f4a1c8"
down_revision = "65d922a77eb5"
branch_labels = None
depends_on = None


def upgrade():
    # The "Orphelin" site is only created if some visits have no site.
    # Its geometry is mandatory but unknown: POINT(0 0) is a placeholder.
    op.execute("""
        DO $$
        DECLARE
            id_orphan_site integer;
        BEGIN
            IF EXISTS (SELECT 1 FROM gn_monitoring.t_base_visits WHERE id_base_site IS NULL) THEN
                INSERT INTO gn_monitoring.t_base_sites (base_site_name, geom)
                VALUES ('Orphelin', public.ST_SetSRID(public.ST_MakePoint(0, 0), 4326))
                RETURNING id_base_site INTO id_orphan_site;

                UPDATE gn_monitoring.t_base_visits
                SET id_base_site = id_orphan_site
                WHERE id_base_site IS NULL;
            END IF;
        END
        $$;
        """)
    op.alter_column("t_base_visits", "id_base_site", nullable=False, schema="gn_monitoring")


def downgrade():
    # The visits linked to the "Orphelin" site (named "Orphelin", located around POINT(0 0))
    # are detached from it, then the site is removed.
    op.alter_column("t_base_visits", "id_base_site", nullable=True, schema="gn_monitoring")
    op.execute("""
        WITH orphan_sites AS (
            SELECT s.id_base_site
            FROM gn_monitoring.t_base_sites s
            WHERE s.base_site_name = 'Orphelin'
                AND public.ST_DWithin(
                    s.geom,
                    public.ST_SetSRID(public.ST_MakePoint(0, 0), 4326),
                    0.000001
                )
        ),
        detached_visits AS (
            UPDATE gn_monitoring.t_base_visits
            SET id_base_site = NULL
            WHERE id_base_site IN (SELECT id_base_site FROM orphan_sites)
        )
        DELETE FROM gn_monitoring.t_base_sites
        WHERE id_base_site IN (SELECT id_base_site FROM orphan_sites);
        """)
