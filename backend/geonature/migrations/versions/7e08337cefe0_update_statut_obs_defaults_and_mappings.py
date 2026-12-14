"""[data] update STATUT_OBS defaults and import mappings

Revision ID: 7e08337cefe0
Revises: b7e2c4d1a9f3
Create Date: 2026-12-14 00:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "7e08337cefe0"
down_revision = "b7e2c4d1a9f3"
branch_labels = None
depends_on = ("a4f7c2e913bd",)


def upgrade():
    # Valeur par défaut 'Pr' (utilisée par l'import via gn_synthese.get_default_nomenclature_value)
    op.execute("""
        INSERT INTO gn_synthese.defaults_nomenclatures_value
            (mnemonique_type, id_organism, regne, group2_inpn, id_nomenclature)
        SELECT
            'STATUT_OBS',
            (SELECT id_organisme FROM utilisateurs.bib_organismes WHERE nom_organisme = 'ALL'),
            '0', '0',
            ref_nomenclatures.get_id_nomenclature('STATUT_OBS', 'Pr')
        WHERE NOT EXISTS (
            SELECT 1 FROM gn_synthese.defaults_nomenclatures_value
            WHERE mnemonique_type = 'STATUT_OBS'
        )
        """)
    op.execute("""
        DO $$
        BEGIN
            IF to_regclass('pr_occtax.defaults_nomenclatures_value') IS NOT NULL THEN
                INSERT INTO pr_occtax.defaults_nomenclatures_value
                    (mnemonique_type, id_organism, regne, group2_inpn, id_nomenclature)
                SELECT
                    'STATUT_OBS',
                    (SELECT id_organisme FROM utilisateurs.bib_organismes WHERE nom_organisme = 'ALL'),
                    '0', '0',
                    ref_nomenclatures.get_id_nomenclature('STATUT_OBS', 'Pr')
                WHERE NOT EXISTS (
                    SELECT 1 FROM pr_occtax.defaults_nomenclatures_value
                    WHERE mnemonique_type = 'STATUT_OBS'
                );
            END IF;
        END $$;
        """)

    # Modèles de correspondance de nomenclatures (import) : les valeurs pointant
    # vers 'NSP' pointent désormais vers 'Pr'
    op.execute("""
        UPDATE gn_imports.t_contentmappings cm
        SET "values" = jsonb_set(
            cm."values"::jsonb,
            '{STATUT_OBS}',
            (
                SELECT jsonb_object_agg(
                    kv.key,
                    CASE WHEN kv.value = '"NSP"'::jsonb THEN '"Pr"'::jsonb ELSE kv.value END
                )
                FROM jsonb_each(cm."values"::jsonb -> 'STATUT_OBS') kv
            )
        )::json
        WHERE jsonb_typeof(cm."values"::jsonb -> 'STATUT_OBS') = 'object'
          AND EXISTS (
              SELECT 1 FROM jsonb_each(cm."values"::jsonb -> 'STATUT_OBS') kv
              WHERE kv.value = '"NSP"'::jsonb
          )
        """)


def downgrade():
    pass
