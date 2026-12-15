"""Maintain the blurred-area synthesis cache.

Revision ID: 9f3a7d2c8e41
Revises: f6a1feb3f297
Create Date: 2026-12-15
"""

from alembic import op
import sqlalchemy as sa


revision = "9f3a7d2c8e41"
down_revision = "f6a1feb3f297"
branch_labels = None
depends_on = None


def upgrade():
    # This index is built concurrently because synthese can be a large table.
    with op.get_context().autocommit_block():
        op.execute(
            """
            CREATE INDEX CONCURRENTLY
                idx_synthese_id_nomenclature_sensitivity
            ON gn_synthese.synthese (id_nomenclature_sensitivity)
            """
        )

    op.create_primary_key(
        "pk_cor_sensitivity_area_type",
        "cor_sensitivity_area_type",
        ["id_nomenclature_sensitivity", "id_area_type"],
        schema="gn_sensitivity",
    )
    op.create_unique_constraint(
        "uq_cor_sensitivity_area_type_sensitivity",
        "cor_sensitivity_area_type",
        ["id_nomenclature_sensitivity"],
        schema="gn_sensitivity",
    )

    op.create_table(
        "cor_area_synthese_blurred",
        sa.Column("id_synthese", sa.Integer(), nullable=False),
        sa.Column("id_area_blurred", sa.Integer(), nullable=False),
        sa.Column("id_area_intersected", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["id_synthese"],
            ["gn_synthese.synthese.id_synthese"],
            name="fk_cor_area_synthese_blurred_id_synthese",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["id_area_blurred"],
            ["ref_geo.l_areas.id_area"],
            name="fk_cor_area_synthese_blurred_id_area_blurred",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["id_area_intersected"],
            ["ref_geo.l_areas.id_area"],
            name="fk_cor_area_synthese_blurred_id_area_intersected",
            onupdate="CASCADE",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "id_synthese",
            "id_area_blurred",
            "id_area_intersected",
            name="pk_cor_area_synthese_blurred",
        ),
        schema="gn_synthese",
    )
    op.create_index(
        "idx_cor_area_synthese_blurred_filter_area",
        "cor_area_synthese_blurred",
        ["id_area_intersected"],
        schema="gn_synthese",
    )
    op.create_index(
        "idx_cor_area_synthese_blurred_blurred_area",
        "cor_area_synthese_blurred",
        ["id_area_blurred"],
        schema="gn_synthese",
    )

    op.execute(
        """
        WITH blurred_candidates AS (
            SELECT DISTINCT
                s.id_synthese,
                cas.id_area AS id_area_blurred
            FROM gn_synthese.synthese AS s
            JOIN gn_sensitivity.cor_sensitivity_area_type AS csat
                ON csat.id_nomenclature_sensitivity =
                    s.id_nomenclature_sensitivity
            JOIN gn_synthese.cor_area_synthese AS cas
                ON cas.id_synthese = s.id_synthese
            JOIN ref_geo.l_areas AS blurred_area
                ON blurred_area.id_area = cas.id_area
                AND blurred_area.id_type = csat.id_area_type
                AND blurred_area."enable" IS TRUE
            WHERE s.the_geom_4326 IS NOT NULL
                AND s.id_nomenclature_sensitivity IS NOT NULL
        )
        INSERT INTO gn_synthese.cor_area_synthese_blurred (
            id_synthese,
            id_area_blurred,
            id_area_intersected
        )
        SELECT DISTINCT
            bc.id_synthese,
            bc.id_area_blurred,
            filter_area.id_area
        FROM blurred_candidates AS bc
        JOIN ref_geo.l_areas AS blurred_area
            ON blurred_area.id_area = bc.id_area_blurred
        JOIN ref_geo.l_areas AS filter_area
            ON filter_area."enable" IS TRUE
        WHERE blurred_area.geom IS NOT NULL
            AND filter_area.geom IS NOT NULL
            AND public.ST_Intersects(blurred_area.geom, filter_area.geom)
        """
    )
    op.execute("ANALYZE gn_synthese.cor_area_synthese_blurred")

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                synthese_ids integer[]
            )
        RETURNS void
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            IF synthese_ids IS NULL OR cardinality(synthese_ids) = 0 THEN
                RETURN;
            END IF;

            DELETE FROM gn_synthese.cor_area_synthese_blurred
            WHERE id_synthese = ANY (synthese_ids);

            INSERT INTO gn_synthese.cor_area_synthese_blurred (
                id_synthese,
                id_area_blurred,
                id_area_intersected
            )
            SELECT DISTINCT
                s.id_synthese,
                blurred_area.id_area,
                filter_area.id_area
            FROM gn_synthese.synthese AS s
            JOIN gn_sensitivity.cor_sensitivity_area_type AS csat
                ON csat.id_nomenclature_sensitivity =
                    s.id_nomenclature_sensitivity
            JOIN ref_geo.l_areas AS blurred_area
                ON blurred_area.id_type = csat.id_area_type
                AND blurred_area."enable" IS TRUE
            JOIN ref_geo.l_areas AS filter_area
                ON filter_area."enable" IS TRUE
            WHERE s.id_synthese = ANY (synthese_ids)
                AND s.the_geom_4326 IS NOT NULL
                AND s.the_geom_local IS NOT NULL
                AND blurred_area.geom IS NOT NULL
                AND filter_area.geom IS NOT NULL
                AND public.ST_Intersects(s.the_geom_local, blurred_area.geom)
                AND (
                    public.ST_GeometryType(s.the_geom_local) = 'ST_Point'
                    OR NOT public.ST_Touches(
                        s.the_geom_local,
                        blurred_area.geom
                    )
                )
                AND public.ST_Intersects(
                    blurred_area.geom,
                    filter_area.geom
                )
            ON CONFLICT (
                id_synthese,
                id_area_blurred,
                id_area_intersected
            )
            DO NOTHING;
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                integer[]
            )
        IS 'Rebuilds blurred-area relations for the supplied synthese IDs using '
           'set-based DELETE and INSERT statements.'
        """
    )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_sensitivities(
                sensitivity_ids integer[]
            )
        RETURNS void
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            affected_synthese_ids integer[];
        BEGIN
            IF sensitivity_ids IS NULL OR cardinality(sensitivity_ids) = 0 THEN
                RETURN;
            END IF;

            SELECT array_agg(s.id_synthese)
            INTO affected_synthese_ids
            FROM gn_synthese.synthese AS s
            WHERE s.id_nomenclature_sensitivity = ANY (sensitivity_ids);

            PERFORM
                gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                    affected_synthese_ids
                );
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_sensitivities(
                integer[]
            )
        IS 'Collects synthese IDs with the supplied sensitivities and delegates '
           'their set-based refresh.'
        """
    )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_areas(
                area_ids integer[]
            )
        RETURNS void
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            affected_synthese_ids integer[];
        BEGIN
            IF area_ids IS NULL OR cardinality(area_ids) = 0 THEN
                RETURN;
            END IF;

            SELECT array_agg(affected.id_synthese)
            INTO affected_synthese_ids
            FROM (
                SELECT cab.id_synthese
                FROM gn_synthese.cor_area_synthese_blurred AS cab
                WHERE cab.id_area_blurred = ANY (area_ids)
                    OR cab.id_area_intersected = ANY (area_ids)

                UNION

                SELECT cas.id_synthese
                FROM gn_synthese.cor_area_synthese AS cas
                WHERE cas.id_area = ANY (area_ids)
            ) AS affected;

            PERFORM
                gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                    affected_synthese_ids
                );
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.refresh_cor_area_synthese_blurred_for_areas(integer[])
        IS 'Collects synthese IDs with the supplied areas and delegates their '
           'set-based refresh.'
        """
    )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.trg_refresh_blurred_after_synthese_insert()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            PERFORM
                gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                    ARRAY(SELECT id_synthese FROM new_rows)
                );
            RETURN NULL;
        END;
        $function$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER zz_refresh_cor_area_synthese_blurred_insert
        AFTER INSERT ON gn_synthese.synthese
        REFERENCING NEW TABLE AS new_rows
        FOR EACH STATEMENT
        EXECUTE FUNCTION
            gn_synthese.trg_refresh_blurred_after_synthese_insert()
        """
    )
    op.execute(
        """
        COMMENT ON TRIGGER zz_refresh_cor_area_synthese_blurred_insert
        ON gn_synthese.synthese IS
        'GeoNature calculates sensitivity in the AFTER INSERT for each statement '
        'trigger. The zz_ trigger runs after it because same-kind AFTER triggers '
        'run in alphabetical name order. It reads each current synthese row by ID.'
        """
    )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.trg_refresh_blurred_on_synthese_change()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            IF OLD.id_nomenclature_sensitivity IS DISTINCT FROM
                    NEW.id_nomenclature_sensitivity
                OR public.ST_AsEWKB(OLD.the_geom_local) IS DISTINCT FROM
                    public.ST_AsEWKB(NEW.the_geom_local)
                OR public.ST_AsEWKB(OLD.the_geom_4326) IS DISTINCT FROM
                    public.ST_AsEWKB(NEW.the_geom_4326)
            THEN
                PERFORM
                    gn_synthese.refresh_cor_area_synthese_blurred_for_syntheses(
                        ARRAY[NEW.id_synthese]
                    );
            END IF;
            RETURN NULL;
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.trg_refresh_blurred_on_synthese_change()
        IS 'Refreshes blurred-area relations only when sensitivity or either '
           'geometry changes. Geometries are compared as EWKB to detect '
           'representation changes.'
        """
    )
    op.execute(
        """
        CREATE TRIGGER
            tri_refresh_cor_area_synthese_blurred_synthese_update
        AFTER UPDATE OF
            id_nomenclature_sensitivity,
            the_geom_local,
            the_geom_4326,
            date_min,
            cd_nom,
            id_nomenclature_bio_status,
            id_nomenclature_behaviour
        ON gn_synthese.synthese
        FOR EACH ROW
        EXECUTE FUNCTION
            gn_synthese.trg_refresh_blurred_on_synthese_change()
        """
    )
    op.execute(
        """
        COMMENT ON TRIGGER
            tri_refresh_cor_area_synthese_blurred_synthese_update
        ON gn_synthese.synthese IS
        'Includes sensitivity input columns because the BEFORE UPDATE sensitivity '
        'trigger changes NEW.id_nomenclature_sensitivity in the same statement. '
        'UPDATE OF is based on columns targeted by the original UPDATE.'
        """
    )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.trg_refresh_blurred_on_area_type_change()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            changed_sensitivity_ids integer[];
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT array_agg(DISTINCT id_nomenclature_sensitivity)
                INTO changed_sensitivity_ids
                FROM new_rows
                WHERE id_nomenclature_sensitivity IS NOT NULL;
            ELSIF TG_OP = 'DELETE' THEN
                SELECT array_agg(DISTINCT id_nomenclature_sensitivity)
                INTO changed_sensitivity_ids
                FROM old_rows
                WHERE id_nomenclature_sensitivity IS NOT NULL;
            ELSIF TG_OP = 'UPDATE' THEN
                WITH old_changes AS (
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM old_rows
                    EXCEPT
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM new_rows
                ),
                new_changes AS (
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM new_rows
                    EXCEPT
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM old_rows
                )
                SELECT array_agg(DISTINCT changed.id_nomenclature_sensitivity)
                INTO changed_sensitivity_ids
                FROM (
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM old_changes
                    UNION
                    SELECT id_nomenclature_sensitivity, id_area_type
                    FROM new_changes
                ) AS changed_sensitivities
                WHERE changed_sensitivities.id_nomenclature_sensitivity
                    IS NOT NULL;
            END IF;

            IF changed_sensitivity_ids IS NOT NULL
                AND cardinality(changed_sensitivity_ids) > 0
            THEN
                PERFORM
                    gn_synthese.refresh_cor_area_synthese_blurred_for_sensitivities(
                        changed_sensitivity_ids
                    );
            END IF;
            RETURN NULL;
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.trg_refresh_blurred_on_area_type_change()
        IS 'Collects sensitivity IDs from statement transition tables and '
           'refreshes matching syntheses in a single batch when mapping rows change.'
        """
    )

    for operation, transition_tables in (
        ("insert", "REFERENCING NEW TABLE AS new_rows"),
        (
            "update",
            "REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows",
        ),
        ("delete", "REFERENCING OLD TABLE AS old_rows"),
    ):
        trigger_name = (
            f"tri_refresh_cor_area_synthese_blurred_area_type_{operation}"
        )
        op.execute(
            f"""
            CREATE TRIGGER {trigger_name}
            AFTER {operation.upper()}
            ON gn_sensitivity.cor_sensitivity_area_type
            {transition_tables}
            FOR EACH STATEMENT
            EXECUTE FUNCTION
                gn_synthese.trg_refresh_blurred_on_area_type_change()
            """
        )

    op.execute(
        """
        CREATE FUNCTION
            gn_synthese.trg_refresh_blurred_after_area_change()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        DECLARE
            changed_area_ids integer[];
        BEGIN
            IF TG_OP = 'INSERT' THEN
                SELECT array_agg(id_area)
                INTO changed_area_ids
                FROM new_areas;
            ELSIF TG_OP = 'UPDATE' THEN
                SELECT array_agg(new_area.id_area)
                INTO changed_area_ids
                FROM old_areas AS old_area
                JOIN new_areas AS new_area
                    ON new_area.id_area = old_area.id_area
                WHERE public.ST_AsEWKB(old_area.geom)
                        IS DISTINCT FROM public.ST_AsEWKB(new_area.geom)
                    OR old_area."enable" IS DISTINCT FROM new_area."enable";
            END IF;

            IF changed_area_ids IS NOT NULL
                AND cardinality(changed_area_ids) > 0
            THEN
                PERFORM
                    gn_synthese.refresh_cor_area_synthese_blurred_for_areas(
                        changed_area_ids
                    );
            END IF;

            RETURN NULL;
        END;
        $function$;
        """
    )
    op.execute(
        """
        COMMENT ON FUNCTION
            gn_synthese.trg_refresh_blurred_after_area_change()
        IS 'Refreshes blurred-area relations for inserted areas and for updated '
           'areas whose geometry or enable flag changed. After UPDATE or DELETE, '
           'ON ... CASCADE keeps referencing area IDs aligned with the current IDs. '
           'To keep blurred-area relations up to date, never simultaneously modify '
           'the id_area field and the geom or enable fields.'
        """
    )

    for operation, transition_tables in (
        ("insert", "REFERENCING NEW TABLE AS new_areas"),
        (
            "update",
            "REFERENCING OLD TABLE AS old_areas NEW TABLE AS new_areas",
        ),
    ):
        trigger_name = f"zz_refresh_cor_area_synthese_blurred_area_{operation}"
        op.execute(
            f"""
            CREATE TRIGGER {trigger_name}
            AFTER {operation.upper()} ON ref_geo.l_areas
            {transition_tables}
            FOR EACH STATEMENT
            EXECUTE FUNCTION
                gn_synthese.trg_refresh_blurred_after_area_change()
            """
        )

    op.execute(
        """
        COMMENT ON TRIGGER zz_refresh_cor_area_synthese_blurred_area_insert
        ON ref_geo.l_areas IS
        'PostgreSQL orders same-event AFTER triggers alphabetically. The zz_ '
        'prefix places this after tri_insert_cor_area_synthese so area links are '
        'updated before the blurred-area cache is refreshed.'
        """
    )
    op.execute(
        """
        COMMENT ON TRIGGER zz_refresh_cor_area_synthese_blurred_area_update
        ON ref_geo.l_areas IS
        'PostgreSQL orders same-event AFTER triggers alphabetically. The zz_ '
        'prefix places this after tri_update_cor_area_synthese so area links are '
        'updated before the blurred-area cache is refreshed.'
        """
    )


def downgrade():
    for trigger_name, table_name in (
        (
            "zz_refresh_cor_area_synthese_blurred_insert",
            "gn_synthese.synthese",
        ),
        (
            "tri_refresh_cor_area_synthese_blurred_synthese_update",
            "gn_synthese.synthese",
        ),
        (
            "tri_refresh_cor_area_synthese_blurred_area_type_insert",
            "gn_sensitivity.cor_sensitivity_area_type",
        ),
        (
            "tri_refresh_cor_area_synthese_blurred_area_type_update",
            "gn_sensitivity.cor_sensitivity_area_type",
        ),
        (
            "tri_refresh_cor_area_synthese_blurred_area_type_delete",
            "gn_sensitivity.cor_sensitivity_area_type",
        ),
        (
            "zz_refresh_cor_area_synthese_blurred_area_insert",
            "ref_geo.l_areas",
        ),
        (
            "zz_refresh_cor_area_synthese_blurred_area_update",
            "ref_geo.l_areas",
        ),
    ):
        op.execute(f"DROP TRIGGER {trigger_name} ON {table_name}")

    for function_name, signature in (
        (
            "refresh_cor_area_synthese_blurred_for_syntheses",
            "integer[]",
        ),
        (
            "refresh_cor_area_synthese_blurred_for_sensitivities",
            "integer[]",
        ),
        ("refresh_cor_area_synthese_blurred_for_areas", "integer[]"),
        ("trg_refresh_blurred_after_synthese_insert", ""),
        ("trg_refresh_blurred_on_synthese_change", ""),
        ("trg_refresh_blurred_on_area_type_change", ""),
        ("trg_refresh_blurred_after_area_change", ""),
    ):
        op.execute(f"DROP FUNCTION gn_synthese.{function_name}({signature})")

    op.drop_table("cor_area_synthese_blurred", schema="gn_synthese")
    op.drop_constraint(
        "uq_cor_sensitivity_area_type_sensitivity",
        "cor_sensitivity_area_type",
        schema="gn_sensitivity",
        type_="unique",
    )
    op.drop_constraint(
        "pk_cor_sensitivity_area_type",
        "cor_sensitivity_area_type",
        schema="gn_sensitivity",
        type_="primary",
    )

    with op.get_context().autocommit_block():
        op.execute(
            """
            DROP INDEX CONCURRENTLY
                gn_synthese.idx_synthese_id_nomenclature_sensitivity
            """
        )
