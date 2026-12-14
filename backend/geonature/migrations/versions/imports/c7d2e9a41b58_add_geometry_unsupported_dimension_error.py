"""add_geometry_unsupported_dimension_error

Revision ID: c7d2e9a41b58
Revises: ed1de98c65aa
Create Date: 2026-12-11 16:30:00.000000

"""

from alembic import op

revision = "c7d2e9a41b58"
down_revision = "ed1de98c65aa"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        INSERT INTO gn_imports.bib_errors_types (error_type, name, description, error_level) VALUES
            (
                'Geométrie',
                'GEOMETRY_UNSUPPORTED_DIMENSION',
                'La géométrie (WKT) possède une dimension Z (altitude) et/ou M (mesure), ce qui n''est pas supporté. Fournissez une géométrie 2D, par exemple POINT(x y).',
                'ERROR'
            )
        ;
        """)


def downgrade():
    op.execute("""
        DELETE FROM gn_imports.bib_errors_types WHERE name = 'GEOMETRY_UNSUPPORTED_DIMENSION';
        """)
