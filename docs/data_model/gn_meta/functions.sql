CREATE OR REPLACE FUNCTION gn_meta.fct_trg_add_new_entry_in_cor_dataset_objectif()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
        BEGIN
            INSERT INTO gn_meta.cor_dataset_objectif (id_dataset)
            VALUES (NEW.id_dataset);
            RETURN NEW;
        END;
        $function$

