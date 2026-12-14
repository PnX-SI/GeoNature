"""[nomenclatures] remove 'NSP' from STATUT_OBS (data migrated to 'Pr') and rename ETA_BIO labels

- STATUT_OBS : toutes les références à 'NSP' (Ne Sait Pas) sont basculées sur 'Pr' (Présent),
  puis la valeur 'NSP' est supprimée. La valeur par défaut (synthèse/import et Occtax) est 'Pr'.
- ETA_BIO : 'Observé vivant' -> 'Vivant', 'Trouvé mort' -> 'Mort'.

Revision ID: 7e08337cefe0
Revises: b7e2c4d1a9f3
Create Date: 2026-12-14 00:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "7e08337cefe0"
down_revision = "b7e2c4d1a9f3"
branch_labels = None
depends_on = ("b19f75d0e9a3",)  # branche imports (gn_imports.t_contentmappings)


def upgrade():
    # --- STATUT_OBS : NSP -> Pr, puis suppression de NSP ---
    op.execute("""
        DO $$
        DECLARE
            v_id_nsp integer;
            v_id_pr integer;
            r record;
        BEGIN
            SELECT id_nomenclature INTO v_id_nsp
            FROM ref_nomenclatures.t_nomenclatures
            WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('STATUT_OBS')
              AND cd_nomenclature = 'NSP';

            IF v_id_nsp IS NULL THEN
                RETURN;
            END IF;

            v_id_pr := ref_nomenclatures.get_id_nomenclature('STATUT_OBS', 'Pr');

            -- Correspondance taxonomique : 'Pr' y est déjà défini, on supprime simplement NSP
            DELETE FROM ref_nomenclatures.cor_taxref_nomenclature
            WHERE id_nomenclature = v_id_nsp;

            -- Toutes les colonnes ayant une clé étrangère vers t_nomenclatures
            -- (synthese, occtax, imports, valeurs par défaut, modules...)
            FOR r IN
                SELECT
                    n.nspname AS schema_name,
                    cl.relname AS table_name,
                    a.attname AS column_name
                FROM pg_constraint c
                JOIN pg_class cl ON cl.oid = c.conrelid
                JOIN pg_namespace n ON n.oid = cl.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1]
                WHERE c.contype = 'f'
                  AND c.confrelid = 'ref_nomenclatures.t_nomenclatures'::regclass
                  AND array_length(c.conkey, 1) = 1
                  AND c.conrelid <> 'ref_nomenclatures.cor_taxref_nomenclature'::regclass
            LOOP
                EXECUTE format(
                    'UPDATE %I.%I SET %I = $1 WHERE %I = $2',
                    r.schema_name, r.table_name, r.column_name, r.column_name
                ) USING v_id_pr, v_id_nsp;
            END LOOP;

            DELETE FROM ref_nomenclatures.t_nomenclatures
            WHERE id_nomenclature = v_id_nsp;
        END $$;
        """)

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

    # --- ETA_BIO : renommage des libellés ---
    op.execute("""
        UPDATE ref_nomenclatures.t_nomenclatures
        SET label_default = 'Vivant', label_fr = 'Vivant'
        WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('ETA_BIO')
          AND cd_nomenclature = '2'
        """)
    op.execute("""
        UPDATE ref_nomenclatures.t_nomenclatures
        SET label_default = 'Mort', label_fr = 'Mort'
        WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('ETA_BIO')
          AND cd_nomenclature = '3'
        """)
    # Ajout des nouveaux libellés dans les modèles de correspondance par libellés
    # (les anciens libellés restent acceptés)
    op.execute("""
        UPDATE gn_imports.t_contentmappings
        SET "values" = jsonb_set(
            "values"::jsonb,
            '{ETA_BIO}',
            ("values"::jsonb -> 'ETA_BIO') || '{"Vivant": "2", "Mort": "3"}'::jsonb
        )::json
        WHERE ("values"::jsonb -> 'ETA_BIO') ? 'Observé vivant'
           OR ("values"::jsonb -> 'ETA_BIO') ? 'Trouvé mort'
        """)


def downgrade():
    # Les données passées de 'NSP' à 'Pr' ne peuvent pas être restaurées.
    op.execute("""
        UPDATE gn_imports.t_contentmappings
        SET "values" = jsonb_set(
            "values"::jsonb,
            '{ETA_BIO}',
            ("values"::jsonb -> 'ETA_BIO') - 'Vivant' - 'Mort'
        )::json
        WHERE jsonb_typeof("values"::jsonb -> 'ETA_BIO') = 'object'
        """)
    op.execute("""
        UPDATE ref_nomenclatures.t_nomenclatures
        SET label_default = 'Observé vivant', label_fr = 'Observé vivant'
        WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('ETA_BIO')
          AND cd_nomenclature = '2'
        """)
    op.execute("""
        UPDATE ref_nomenclatures.t_nomenclatures
        SET label_default = 'Trouvé mort', label_fr = 'Trouvé mort'
        WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('ETA_BIO')
          AND cd_nomenclature = '3'
        """)
    op.execute("""
        INSERT INTO ref_nomenclatures.t_nomenclatures (
            id_type, cd_nomenclature, mnemonique, label_default, definition_default,
            label_fr, definition_fr, source, statut, id_broader, hierarchy, active
        )
        SELECT
            ref_nomenclatures.get_id_nomenclature_type('STATUT_OBS'),
            'NSP', 'NSP', 'Ne Sait Pas', 'Ne Sait Pas : l''information n''est pas connue',
            'Ne Sait Pas', 'Ne Sait Pas : l''information n''est pas connue',
            'SINP', 'Validé', 0, '018.003', true
        WHERE NOT EXISTS (
            SELECT 1 FROM ref_nomenclatures.t_nomenclatures
            WHERE id_type = ref_nomenclatures.get_id_nomenclature_type('STATUT_OBS')
              AND cd_nomenclature = 'NSP'
        )
        """)
    op.execute("""
        INSERT INTO ref_nomenclatures.cor_taxref_nomenclature (id_nomenclature, regne, group2_inpn)
        SELECT ref_nomenclatures.get_id_nomenclature('STATUT_OBS', 'NSP'), 'all', 'all'
        WHERE NOT EXISTS (
            SELECT 1 FROM ref_nomenclatures.cor_taxref_nomenclature
            WHERE id_nomenclature = ref_nomenclatures.get_id_nomenclature('STATUT_OBS', 'NSP')
        )
        """)
