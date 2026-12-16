# Reprise des lignes non importées (#4583)

De GeoNature 2.15.3 à 2.17, un import pouvait ne pas insérer la dernière ligne de son fichier, ou
ses deux dernières. `recover_lost_rows.py` retrouve les imports concernés, contrôle à nouveau les
lignes perdues et les insère dans leur import d'origine. Il concerne la Synthèse, Occhab et les
sous-modules de Monitoring. Il peut être lancé sans risque sur toute instance : si aucun import
n'est concerné, il affiche « Aucun import avec des entités manquantes ».

La documentation complète, pour les administrateurs, est dans le manuel d'administration :
`docs/admin/import-recover-lost-rows-admin.rst` (section « Reprise des lignes non importées »).

**En bref**, depuis la racine de GeoNature, venv activé, après avoir sauvegardé la base :

```bash
python scripts/recover_lost_rows/recover_lost_rows.py check --batch-size 1000            # analyser
python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000 --dry-run  # simuler
python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000            # reprendre
```

où `1000` est la valeur de `IMPORT.INSERT_BATCH_SIZE` **au moment des imports**.

> [!WARNING]
> Avec l'import dans Monitoring, mettre à jour le module Monitoring en 1.4.1 ou plus avant `apply`.

## Comprendre le problème

### Les lignes perdues

Les données valides étaient insérées par lots de `INSERT_BATCH_SIZE` lignes. Les lots couvraient
les lignes `[0, ceil(sc / bs) * bs)` alors que les données vont des lignes 2 à `sc + 1` (`sc` :
nombre de lignes de données, `t_imports.source_count` ; `bs` : taille de lot ; l'en-tête est la
ligne 1). Étaient donc perdues :

- les lignes `sc` et `sc + 1` quand `sc % bs == 0` ;
- la ligne `sc + 1` quand `sc % bs == bs - 1`.

```text
bs = 1000, sc = 2000
lignes du fichier :  1        2 ─────────── 999   1000 ────────── 1999   2000   2001
                     en-tête  └── lot 1 ──────┘   └── lot 2 ────────┘    └ perdues ┘
```

Corrigé en 2.18.0 (Monitoring 1.4.0) pour les nouveaux imports.

### Détecter les imports concernés

```text
entités manquantes = import_count − entités présentes

import_count       = clé "import_count" du champ JSON statistics de gn_imports.t_imports :
                     entités valides comptées à la fin des contrôles, juste avant l'insertion,
                     jamais modifiée ensuite
entités présentes  = lignes de la destination dont id_import est celui de l'import, aujourd'hui,
                     toutes entités confondues (count_destination_rows)
```

Sont analysés les imports terminés (`date_end_import`), avec `source_count` et `import_count`
renseignés, non encore repris (pas de clé `recovered_line_no` dans `statistics`), et dont le nombre
d'entités manquantes est positif.

- Les lignes en erreur écartées à l'import ne sont pas dans `import_count` : elles ne sont jamais
  considérées comme manquantes.
- Des données supprimées depuis dans la destination ajoutent des manquantes : l'import est alors
  « à vérifier ».

Pour chaque import listé, le script relit les lignes perdues dans `t_imports.source_file` (ou
`--lines`), les recontrôle, classe chaque entité (voir
[Classement des entités](#classement-des-entités)) et en déduit le statut (voir
[Statuts et résultats](#statuts-et-résultats)). Seul un import dont les entités perdues expliquent
**exactement** les manquantes est repris.

### Comment les lignes sont reprises

1. Les lignes perdues sont chargées dans un import temporaire T, copie des paramètres de l'import
   d'origine O (`create_recovery_import`), avec `insert_import_data_in_transient_table(T, chunks=…)`.
2. Elles sont contrôlées par la destination sous `allow_unavailable_datasets()` (JDD désactivés et
   CA fermés acceptés, après confirmation) et `match_existing_entities_in_imports([O])` (entités
   déjà insérées par O reconnues par leur identifiant source, ex. stations Occhab).
3. `apply` insère via T (`import_data_to_destination`), vérifie que les entités insérées sont
   exactement les entités perdues, rattache les lignes insérées à O avec la `meta_create_date` des
   autres lignes de O, puis supprime T.

T est nécessaire : `import_data_to_destination` agit sur **toutes** les lignes de destination de
l'import qu'on lui donne (rattachement des observateurs de la Synthèse, statistiques…), pas
seulement sur celles qu'il vient d'insérer.

## Reprendre les imports

1. **Sauvegarder la base de données.** Le script ne sait pas annuler une reprise enregistrée.
2. **Analyser** : `check --batch-size N`. `N` est la taille de lot au moment des imports, pas la
   valeur actuelle de la configuration (utilisée par défaut) ; si elle a changé entre deux
   imports, lancer le script une fois par valeur.
3. **Lire le rapport** : une ligne par import (statut, entités manquantes, lignes testées), les
   raisons, le détail par ligne pour les imports qui ne sont pas « ok » (tous avec `-v`), puis un
   bilan.
4. **Simuler** : `apply --batch-size N --dry-run`.
5. **Appliquer** : `apply --batch-size N`. Chaque import affiche son résultat
   (`ok → repris`, `en erreur → refusé`…), puis « Transaction validée. ».

## Traiter les imports non repris

### Import « en erreur » : corriger le fichier source

Une ligne perdue, valide à l'import, ne passe plus les contrôles. Le rapport donne, pour chaque
ligne, le code d'erreur et la colonne.

1. `export-source --id-import N --output corrige.csv` (ou téléchargement depuis le rapport de
   l'import, module Import).
2. Corriger seulement les lignes signalées, de préférence avec un éditeur de texte. Le fichier est
   refusé si l'encodage, le séparateur ou l'en-tête changent, si des lignes sont ajoutées ou
   supprimées, ou si une autre ligne que les lignes perdues est modifiée.
3. `check --id-import N --source-file corrige.csv` : l'import doit passer « ok ».
4. `apply --id-import N --source-file corrige.csv`.

> [!WARNING]
> Une fois la reprise faite, le fichier corrigé remplace `t_imports.source_file` de l'import.

### Import « à vérifier »

| Indice dans le rapport | Cause probable | Action |
| --- | --- | --- |
| « aucune ligne perdue attendue d'après la taille de lot », ou moins d'entités perdues que de manquantes | `--batch-size` différent de la taille de lot de cet import | Relancer avec la bonne `--batch-size`, ou `--id-import N --lines 2000,2001` |
| Moins d'entités perdues que de manquantes, avec la bonne taille de lot | Données supprimées à la main dans la destination après l'import | Rien à reprendre par le script |
| « plus d'entités perdues que de manquantes » | Une ligne perdue répète une entité déjà importée (site, visite, station…) non reconnue, faute d'UUID | Renseigner l'UUID de l'entité existante dans le fichier corrigé (`export-source`, `--source-file`) si la colonne UUID est mappée ; sinon, saisie manuelle |

### Import refusé : jeux de données indisponibles

Lignes dans un JDD désactivé ou un CA fermé depuis l'import : `apply` demande une confirmation
par import (non par défaut ; hors terminal, la réponse est « non »). `--yes` accepte d'office.

## Référence

### Commandes et options

```bash
python scripts/recover_lost_rows/recover_lost_rows.py {check,apply,export-source} [options]
```

| Option | Commandes | Description |
| --- | --- | --- |
| `--batch-size N` | toutes | Taille de lot au moment des imports (défaut : `IMPORT.INSERT_BATCH_SIZE` actuel) |
| `--destination CODE` | `check`, `apply` | Ne traiter que les imports d'une destination |
| `--id-import ID` | toutes | Ne traiter qu'un import ; obligatoire avec `export-source`, `--lines`, `--source-file` |
| `--lines 41,42` | `check`, `apply` | Lignes à reprendre (en-tête = ligne 1), à la place de celles déduites de la taille de lot |
| `--source-file F` | `check`, `apply` | Fichier source corrigé (voir [Import « en erreur »](#import--en-erreur---corriger-le-fichier-source)) |
| `--output F` | `export-source` | Fichier à écrire (défaut : `import_<id>_<nom du fichier>`, jamais écrasé) |
| `--dry-run` | `apply` | Tout annuler à la fin |
| `--yes` | `apply` | Confirmer les JDD inactifs et CA fermés |
| `-v` | `check`, `apply` | Détail des lignes pour tous les imports, et journal des contrôles |

### Classement des entités

- **perdue** : valide et absente de la destination, sera insérée ;
- **déjà présente** : erreur `EXISTING_UUID`, `SKIP_EXISTING_UUID` ou `SKIP_EXISTING_ENTITY` au
  recontrôle, non modifiée ;
- **vide** : validité `NULL`, la ligne ne contient pas cette entité ;
- **en erreur** : ne passe plus les contrôles ;
- **en erreur à l'import d'origine (ignorée)** : erreur de niveau ERROR enregistrée pour O sur
  cette ligne et cette entité ; jamais comptée dans `import_count`, validité remise à `NULL` dans T.

### Statuts et résultats

| Statut | Condition (`perdues`, `erreurs` : entités des lignes testées) |
| --- | --- |
| **ok** | `perdues == manquantes` |
| **en erreur** | `perdues < manquantes <= perdues + erreurs` |
| **à vérifier** | sinon, ou aucune ligne perdue attendue pour cette taille de lot |

| Résultat (`apply`) | Signification |
| --- | --- |
| **repris** | Lignes insérées |
| **refusé** | Import pas « ok », ou JDD indisponibles non confirmés |
| **échec** | Erreur inattendue ou `--source-file` refusé |

### Ce que modifie apply

- **destination** : entités perdues insérées, `id_import` = O, `meta_create_date` = min de celles
  de O (à défaut, `date_end_import`) ;
- `gn_imports.cor_import_datasets` : JDD des lignes reprises ajoutés à O ;
- `gn_imports.t_imports.statistics` : `compute_statistics(O)` fusionné (`import_count` conservé) et
  `recovered_line_no` = lignes reprises ; `date_update_import` inchangée ;
- `gn_imports.t_imports.source_file` : remplacé par le fichier corrigé (`--source-file` seulement).

T est supprimé (cascade : erreurs, données transitoires, JDD, auteurs).

### Transaction, relance et codes de sortie

- Un SAVEPOINT par import (annulé en `check`, ou si l'import n'est pas repris), le tout dans une
  seule transaction validée seulement par `apply` sans `--dry-run`. Ctrl-C annule tout.
- Idempotent : un import repris (`recovered_line_no`) n'est plus listé.
- Code de sortie : 0 ; 1 si un import est en échec ou si `export-source` échoue ; 2 si les options
  sont invalides.

## Limites et cas particuliers

- **Lignes sans identifiant** : une ligne sans UUID ni identifiant source est reprise dès que les
  comptes concordent ; seuls les comptes la désignent. Vérifier avec `check -v` avant `apply`.
- **Monitoring** : `id_base_site_origin` et `id_base_visit_origin` ne sont pas enregistrés en base.
  Une ligne perdue qui répète un site ou une visite identifié seulement par eux n'est pas reconnue
  (« à vérifier », plus d'entités perdues que de manquantes). Les statistiques ne sont recalculées
  correctement (`taxa_count`) qu'avec Monitoring 1.4.1 ou plus (`compute_statistics`).

## Tests

Les tests sont dans `test_recover_lost_rows.py`, avec `conftest.py`. Ils génèrent de vrais imports
touchés par le bug (scénarios de `fake_imports.py`), puis lancent la détection et la reprise. Tout
est annulé à la fin de chaque test. Ce dossier est hors des `testpaths` de GeoNature : la suite
habituelle ne lance pas ces tests.

```bash
cd scripts/recover_lost_rows
GEONATURE_CONFIG_FILE=../../config/test_config.toml pytest -p no:cacheprovider test_recover_lost_rows.py
```

## Dépendances au cœur de GeoNature

Le script s'appuie sur des éléments ajoutés au cœur dans la branche
`fix/add-command-import-lost-row`. Ils agissent à l'intérieur des contrôles et des actions
d'import :

- `allow_unavailable_datasets`, dans `checks/dataframe/core.py` ;
- `match_existing_entities_in_imports` et l'erreur `SKIP_EXISTING_ENTITY`, avec leur migration,
  ainsi que les adaptations de `set_id_parent_from_destination` et de
  `skip_existing_entities_from_source_id` (`checks/sql/parent.py`, `extra.py`) ;
- `ImportActions.get_source_identifier_field` (surchargée par Occhab pour `id_station_source`) ;
- le paramètre `chunks` de `insert_import_data_in_transient_table` ;
- `ImportActions.compute_statistics` (Synthèse, Occhab, Monitoring) ;
- `count_destination_rows` et `get_destination_entities`, qui servent aussi ailleurs dans
  l'import.
