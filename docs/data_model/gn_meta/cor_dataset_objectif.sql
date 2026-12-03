

CREATE TABLE gn_meta.cor_dataset_objectif (
    id_dataset integer NOT NULL,
    id_nomenclature_objectif integer DEFAULT ref_nomenclatures.get_default_nomenclature_value('JDD_OBJECTIFS'::character varying) NOT NULL
);

COMMENT ON TABLE gn_meta.cor_dataset_objectif IS 'A dataset can have 0 or N "objective(s)".';

ALTER TABLE gn_meta.cor_dataset_objectif
    ADD CONSTRAINT check_cor_dataset_objectif CHECK (ref_nomenclatures.check_nomenclature_type_by_mnemonique(id_nomenclature_objectif, 'JDD_OBJECTIFS'::character varying)) NOT VALID;

ALTER TABLE ONLY gn_meta.cor_dataset_objectif
    ADD CONSTRAINT pk_cor_dataset_objectif PRIMARY KEY (id_dataset, id_nomenclature_objectif);

ALTER TABLE ONLY gn_meta.cor_dataset_objectif
    ADD CONSTRAINT fk_cor_dataset_objectif_id_dataset FOREIGN KEY (id_dataset) REFERENCES gn_meta.t_datasets(id_dataset) ON UPDATE CASCADE ON DELETE CASCADE;

ALTER TABLE ONLY gn_meta.cor_dataset_objectif
    ADD CONSTRAINT fk_cor_dataset_objectif_id_nomenclature_objectif FOREIGN KEY (id_nomenclature_objectif) REFERENCES ref_nomenclatures.t_nomenclatures(id_nomenclature) ON UPDATE CASCADE;


