.. _reprise-lignes-non-importees:

Reprise des lignes non importées (imports réalisés entre les versions 2.15.3 et 2.17)
""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""""

De GeoNature 2.15.3 à 2.17, un import pouvait ne pas insérer la dernière ligne de son fichier, ou ses deux dernières. Le script ``scripts/recover_lost_rows/recover_lost_rows.py``, fourni avec GeoNature, retrouve les imports concernés, contrôle à nouveau les lignes perdues et les insère dans leur import d'origine. Il concerne la Synthèse, Occhab et les sous-modules de Monitoring.

Le script peut être lancé sans risque sur toute instance : si aucun import n'est concerné, il affiche « Aucun import avec des entités manquantes ».

**En bref**, depuis le répertoire de GeoNature, environnement virtuel activé, après avoir sauvegardé la base de données :

.. code-block:: bash

    python scripts/recover_lost_rows/recover_lost_rows.py check --batch-size 1000            # analyser
    python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000 --dry-run  # simuler
    python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000            # reprendre

où ``1000`` est la valeur de ``INSERT_BATCH_SIZE`` au moment des imports. La procédure détaillée est décrite dans :ref:`Reprendre les imports <reprise-procedure>`.

.. warning::

   Si vous utilisez l'import dans Monitoring, mettez à jour le module Monitoring en version 1.4.1 ou supérieure **avant** de lancer ``apply`` (voir :ref:`Monitoring <reprise-monitoring>`).

Comprendre le problème
``````````````````````

Les lignes perdues
^^^^^^^^^^^^^^^^^^

De GeoNature 2.15.3 à 2.17, les données valides d'un import étaient insérées dans leur destination par lots de ``INSERT_BATCH_SIZE`` lignes (paramètre de la section ``[IMPORT]`` de la configuration, 1000 par défaut). Ce découpage oubliait la dernière ligne du fichier, ou ses deux dernières, lorsque le nombre de lignes de données était un multiple de la taille de lot, ou un multiple moins un. Les entités valides de ces lignes ont été comptées dans le rapport d'import mais n'ont **jamais été insérées** dans la destination.

Exemple avec une taille de lot de 1000 et un fichier de 2000 lignes de données (l'en-tête est la ligne 1, les données vont des lignes 2 à 2001) :

.. code-block:: text

    lignes du fichier :  1        2 ─────────── 999   1000 ────────── 1999   2000   2001
                         en-tête  └── lot 1 ──────┘   └── lot 2 ────────┘    └ perdues ┘

Les lots couvraient les lignes 0 à 999 puis 1000 à 1999 : les lignes 2000 et 2001 n'ont été insérées par aucun lot. Avec 1999 lignes de données, seule la dernière ligne (2000) était perdue ; dans les autres cas, aucune.

Le problème est corrigé depuis GeoNature 2.18.0 (et Monitoring 1.4.0) pour les nouveaux imports, mais les imports terminés avec une version concernée restent incomplets. L'import dans Monitoring est disponible à partir de Monitoring 1.3.0, avec GeoNature 2.17.

Détecter les imports concernés
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Le script analyse tous les imports terminés auxquels il manque des entités dans la destination, quelle que soit la version de GeoNature utilisée lors de l'import. Le nombre d'entités manquantes compare deux mesures :

.. code-block:: text

    entités manquantes = import_count − entités présentes

    import_count       = entités valides comptées à la fin des contrôles, juste avant l'insertion
                         (clé « import_count » du champ JSON statistics de la table
                         gn_imports.t_imports, jamais modifiée ensuite)
    entités présentes  = entités rattachées à l'import (id_import) dans la destination, aujourd'hui
                         (toutes entités confondues, par exemple stations + habitats pour Occhab)

Les lignes en erreur lors de l'import, écartées lorsque seules les données valides ont été importées, ne sont pas comptées dans ``import_count`` : elles ne sont pas considérées comme manquantes et ne sont jamais reprises. À l'inverse, des données de l'import supprimées depuis dans la destination augmentent le nombre d'entités manquantes.

Exemples pour un import dans la Synthèse (une observation par ligne) d'un fichier de 2000 lignes de données, avec une taille de lot de 1000 :

.. list-table::
   :header-rows: 1
   :widths: 40 12 12 12 24

   * - Situation
     - ``import_count``
     - Présentes
     - Manquantes
     - Résultat
   * - Import complet (pas de ligne perdue)
     - 2000
     - 2000
     - 0
     - non analysé
   * - 20 lignes en erreur écartées à l'import, dernières lignes valides
     - 1980
     - 1978
     - 2
     - **ok** : les lignes 2000 et 2001 expliquent les 2 manquantes
   * - Lignes 2000 et 2001 perdues
     - 2000
     - 1998
     - 2
     - **ok** : elles sont reprises
   * - Lignes 2000 et 2001 perdues, puis 3 observations supprimées à la main
     - 2000
     - 1995
     - 5
     - **à vérifier** : 2 entités perdues retrouvées pour 5 manquantes
   * - Ligne 2000 perdue, ligne 2001 valide à l'import mais en erreur aujourd'hui
     - 2000
     - 1998
     - 2
     - **en erreur** : 1 perdue + 1 en erreur

Pour chaque import listé, le script relit dans le fichier source, conservé en base, les lignes perdues d'après la taille de lot, et les contrôle à nouveau comme lors d'un import. Il classe chaque entité de ces lignes (voir :ref:`Classement des entités <reprise-classement-entites>`) et en déduit le statut de l'import (voir :ref:`Statuts et résultats <reprise-statuts>`) : l'import n'est repris que si les entités perdues retrouvées expliquent **exactement** les entités manquantes.

Comment les lignes sont reprises
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Pour un import au statut « ok », ``apply`` :

- charge les lignes perdues dans un import temporaire, copie des paramètres de l'import d'origine (mappings, encodage…), qui les contrôle et les insère dans la destination ; cet import temporaire est supprimé ensuite ;
- **rattache les données insérées à l'import d'origine** (son ``id_import``) : elles apparaissent dans son rapport et seront supprimées avec lui ;
- leur donne la date de création (``meta_create_date``) des autres données de l'import d'origine, ou à défaut sa date de fin d'import.

Les données déjà présentes dans la destination ne sont jamais modifiées. Une entité déjà importée par une autre ligne du fichier est reconnue par son UUID, ou, pour une station Occhab, par son identifiant source (``id_station_source``) : seules les entités réellement perdues sont insérées, par exemple l'habitat perdu d'une station déjà importée.

Les contrôles qui refusent les jeux de données désactivés et les cadres d'acquisition fermés sont levés pour la reprise, après confirmation (voir :ref:`Import refusé : jeux de données indisponibles <reprise-jdd-indisponibles>`). Les jeux de données et cadres d'acquisition ne sont pas modifiés.

La liste complète des écritures en base est donnée dans :ref:`Ce que modifie apply <reprise-modifications>`.

.. _reprise-procedure:

Reprendre les imports
`````````````````````

Les commandes sont à lancer depuis le répertoire de GeoNature, avec son environnement virtuel activé (``source backend/venv/bin/activate``). L'insertion est faite directement par le script : le worker Celery n'est pas utilisé.

1. **Sauvegarder la base de données** (voir :ref:`Sauvegarde et restauration <sauvegarde-restauration>`).

   .. danger::

      ``apply`` insère des données dans les destinations et modifie les imports repris (statistiques, jeux de données associés, fichier source avec ``--source-file``). Le script ne sait pas annuler une reprise enregistrée : seule une sauvegarde le permet.

2. **Analyser les imports**, sans rien écrire en base :

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py check --batch-size 1000

   .. warning::

      ``--batch-size`` doit être la valeur de ``INSERT_BATCH_SIZE`` **au moment des imports**, et non la valeur actuelle de la configuration, utilisée par défaut. Avec une mauvaise valeur, le script teste d'autres lignes que celles perdues : les imports concernés sont classés « à vérifier » ou ne sont pas repris. Si la valeur a changé entre deux imports, lancez le script une fois par valeur.

3. **Lire le rapport.** Chaque import concerné forme un bloc :

   - **Statut** : ✔ ok, ✖ en erreur ou ? à vérifier (en couleur dans un terminal) ;
   - **Lignes** : les lignes testées ;
   - **Entités** : le nombre d'entités manquantes, perdues et en erreur ;
   - **Motif** : la raison du statut ;
   - **Détail** : le classement des entités de chaque ligne testée, affiché pour les imports qui ne sont pas « ok » (pour tous avec ``-v``) ;
   - **À faire** : les étapes et commandes à lancer pour un import qui n'est pas « ok ». Les commandes sont complètes (numéro d'import, lignes, fichier) et peuvent être copiées telles quelles.

   Un bilan, puis la commande pour reprendre les imports « ok », terminent le rapport :

   .. code-block:: text

       Import 42 · synthese · observations.csv (2000 lignes)
         Statut       ✔ ok
         Lignes       2000, 2001
         Entités      2 manquantes · 2 perdues · 0 en erreur
         Motif        les entités perdues expliquent les entités manquantes

       Import 57 · synthese · releves.csv (999 lignes)
         Statut       ✖ en erreur
         Lignes       1000
         Entités      1 manquante · 0 perdue · 1 en erreur
         Motif        des entités des lignes perdues sont en erreur (voir le détail) :
                      les corriger dans le fichier source
         Détail
           - ligne 1000 : observation en erreur (COUNT_MIN_SUP_COUNT_MAX [nombre_min])
         À faire
           1. python scripts/recover_lost_rows/recover_lost_rows.py export-source --id-import 57
           2. corriger dans import_57_releves.csv seulement les données en erreur (ligne 1000)
           3. python scripts/recover_lost_rows/recover_lost_rows.py check --id-import 57 --lines 1000 --source-file import_57_releves.csv
           4. python scripts/recover_lost_rows/recover_lost_rows.py apply --id-import 57 --lines 1000 --source-file import_57_releves.csv

       Bilan (2 imports)
         ✔ ok           1
         ✖ en erreur    1

       Rien n'a été écrit en base (check).
       Reprendre les imports ok : python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000

   .. note::

      La couleur est désactivée hors terminal (sortie redirigée vers un fichier), avec ``--no-color`` ou avec la variable d'environnement ``NO_COLOR``.

   Seuls les imports « ok » seront repris. Les autres sont traités dans :ref:`Traiter les imports non repris <reprise-imports-non-repris>`.

4. **Simuler la reprise** : tout est fait, y compris les contrôles et l'insertion, puis annulé.

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000 --dry-run

   .. note::

      Cette étape est fortement conseillée : elle montre le résultat exact d'``apply`` (imports repris, refusés ou en échec) sans rien enregistrer.

5. **Appliquer la reprise** :

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000

   Le statut de chaque import affiche son résultat (par ex. ``ok → ✔ repris``, ``en erreur → ⊘ refusé``) et, pour un import repris, une ligne **Repris** (entités insérées et date de création). Le rapport se termine par le bilan et « Transaction validée : N imports repris. ». Le script peut être relancé : un import repris n'est plus analysé.

.. _reprise-imports-non-repris:

Traiter les imports non repris
``````````````````````````````

.. _reprise-corriger-fichier-source:

Import « en erreur » : corriger le fichier source
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Un import est « en erreur » lorsqu'au moins une de ses lignes perdues, valide lors de l'import, ne passe plus les contrôles (par exemple après une mise à jour d'un référentiel). Le rapport indique, pour chaque ligne, les entités en erreur, le code de l'erreur et la colonne concernée. Pour reprendre cet import, fournissez au script une version corrigée de son fichier source. La rubrique **À faire** du rapport reprend ces étapes avec les commandes exactes de l'import :

1. **Récupérer le fichier source** de l'import, exactement tel qu'il a été enregistré en base lors de l'import :

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py export-source --batch-size 1000 --id-import 57 --output releves_corrige.csv

   La commande rappelle l'encodage, le séparateur et les lignes perdues attendues. Le fichier peut aussi être téléchargé depuis le rapport de l'import, dans le module Import.

2. **Corriger uniquement les lignes en erreur** indiquées par le rapport (l'en-tête est la ligne 1, la première ligne de données la ligne 2).

   .. warning::

      Le script refuse le fichier si :

      - l'encodage, le séparateur ou l'en-tête ont changé ;
      - des lignes ont été ajoutées ou supprimées : les numéros de ligne doivent rester les mêmes ;
      - une autre ligne que les lignes perdues a été modifiée : ces lignes sont déjà importées, une modification ne serait pas répercutée dans la destination.

   .. note::

      Utilisez de préférence un éditeur de texte. Un tableur peut changer l'encodage, le séparateur ou le format des dates et des nombres de toutes les lignes, et le fichier serait alors refusé.

3. **Vérifier la correction**, sans rien écrire en base :

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py check --batch-size 1000 --id-import 57 --source-file releves_corrige.csv

   L'import doit passer au statut « ok ». S'il reste « en erreur », le rapport indique les erreurs restantes ; si le fichier est refusé, l'import est en « échec » et la raison est affichée.

4. **Reprendre l'import** :

   .. code-block:: bash

       python scripts/recover_lost_rows/recover_lost_rows.py apply --batch-size 1000 --id-import 57 --source-file releves_corrige.csv

   .. warning::

      Une fois la reprise faite, le fichier corrigé **remplace le fichier source enregistré** pour cet import : le fichier téléchargeable depuis son rapport correspond ainsi aux données présentes dans la destination. Le fichier d'origine n'est plus conservé en base (il reste dans la sauvegarde). Rien n'est remplacé si l'import n'est pas repris.

Import « à vérifier »
^^^^^^^^^^^^^^^^^^^^^

Un import est « à vérifier » lorsque les entités perdues retrouvées n'expliquent pas les entités manquantes. Rien n'est repris automatiquement. Les raisons affichées par le rapport orientent vers la cause :

.. list-table::
   :header-rows: 1
   :widths: 35 30 35

   * - Indice dans le rapport
     - Cause probable
     - Action
   * - « aucune ligne perdue attendue pour cette taille de lot », ou moins d'entités perdues que de manquantes
     - ``--batch-size`` différent de la taille de lot utilisée lors de cet import
     - Relancer avec la bonne ``--batch-size``, ou indiquer les lignes avec ``--id-import`` et ``--lines`` (par ex. ``check --id-import 42 --lines 2000,2001``).
   * - Moins d'entités perdues que de manquantes, avec la bonne taille de lot
     - Données de l'import supprimées à la main dans la destination après l'import
     - Rien à reprendre par le script : vérifier dans la destination si les données manquantes doivent être ressaisies.
   * - « plus d'entités perdues que de manquantes »
     - Une ligne perdue répète une entité déjà importée (site, visite, station…) qui n'a pu être reconnue, faute d'UUID
     - Si le fichier a une colonne d'UUID mappée pour cette entité, y renseigner l'UUID de l'entité existante sur la ligne perdue, puis reprendre l'import comme un import « en erreur » (``export-source``, ``--source-file``). Sinon, saisir les données manuellement (voir :ref:`Monitoring <reprise-monitoring>`).

.. _reprise-jdd-indisponibles:

Import refusé : jeux de données indisponibles
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

Lorsque des lignes à reprendre appartiennent à un jeu de données désactivé, ou dont le cadre d'acquisition a été fermé, depuis l'import, le rapport les signale (« JDD indisponibles ») et ``apply`` demande une confirmation pour chaque import concerné, avec **non par défaut**. Un import non confirmé est refusé ; ``--yes`` répond oui à toutes ces questions.

.. note::

   Lancé sans terminal (cron, redirection de l'entrée), le script répond **non** à ces questions : les imports concernés sont refusés. Utilisez ``--yes`` pour les reprendre dans ce cas.

Référence
`````````

Commandes et options
^^^^^^^^^^^^^^^^^^^^

.. code-block:: bash

    python scripts/recover_lost_rows/recover_lost_rows.py {check,apply,export-source} [options]

- ``check`` : analyse les imports, sans rien écrire en base ;
- ``apply`` : analyse les imports, puis reprend ceux au statut « ok » ;
- ``export-source`` : écrit le fichier source enregistré d'un import, pour le corriger.

.. list-table::
   :header-rows: 1
   :widths: 25 20 55

   * - Option
     - Commandes
     - Description
   * - ``--batch-size <n>``
     - toutes
     - Taille de lot (``INSERT_BATCH_SIZE``) au moment des imports. Par défaut, la valeur actuelle de la configuration.
   * - ``--destination <code>``
     - ``check``, ``apply``
     - Ne traiter que les imports d'une destination (par ex. ``synthese``, ``occhab`` ou le code d'un sous-module Monitoring).
   * - ``--id-import <id>``
     - toutes
     - Ne traiter qu'un import. Obligatoire avec ``export-source``, ``--lines`` et ``--source-file``.
   * - ``--lines <n,n>``
     - ``check``, ``apply``
     - Lignes du fichier source à reprendre (l'en-tête étant la ligne 1), à la place de celles déduites de la taille de lot.
   * - ``--source-file <fichier>``
     - ``check``, ``apply``
     - Fichier source corrigé, dont les lignes perdues sont relues à la place de celles du fichier enregistré (voir :ref:`Import « en erreur » : corriger le fichier source <reprise-corriger-fichier-source>`).
   * - ``--output <fichier>``
     - ``export-source``
     - Fichier à écrire. Par défaut ``import_<id>_<nom du fichier>`` dans le répertoire courant. Un fichier existant n'est jamais écrasé.
   * - ``--dry-run``
     - ``apply``
     - Tout annuler à la fin.
   * - ``--yes``
     - ``apply``
     - Accepter d'office la reprise dans des jeux de données inactifs ou des cadres d'acquisition fermés.
   * - ``-v``, ``--verbose``
     - ``check``, ``apply``
     - Afficher le détail des lignes testées pour tous les imports, et le journal des contrôles.
   * - ``--no-color``
     - ``check``, ``apply``
     - Rapport sans couleur (aussi hors terminal, ou avec la variable d'environnement ``NO_COLOR``).

.. _reprise-classement-entites:

Classement des entités
^^^^^^^^^^^^^^^^^^^^^^

Chaque entité (observation, station, habitat, site, visite…) d'une ligne testée reçoit l'un des classements suivants :

- **perdue** : valide et absente de la destination, elle sera insérée ;
- **déjà présente** : déjà dans la destination (reconnue par son UUID ou son identifiant source), elle n'est pas modifiée ;
- **vide** : la ligne ne contient pas cette entité ;
- **en erreur** : elle ne passe plus les contrôles (code d'erreur et colonne affichés) ;
- **en erreur à l'import d'origine (ignorée)** : déjà en erreur lors de l'import, elle n'a jamais été comptée dans ``import_count`` et n'est jamais reprise.

.. _reprise-statuts:

Statuts et résultats
^^^^^^^^^^^^^^^^^^^^

Statut d'un import, après analyse :

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Statut
     - Condition
   * - **ok**
     - Les entités perdues sont exactement aussi nombreuses que les entités manquantes.
   * - **en erreur**
     - Les entités manquantes ne s'expliquent qu'en comptant des entités en erreur.
   * - **à vérifier**
     - Les comptes ne concordent pas, ou aucune ligne perdue n'est attendue pour cette taille de lot.

Résultat d'un import avec ``apply`` :

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Résultat
     - Signification
   * - **repris**
     - Les lignes perdues ont été insérées.
   * - **refusé**
     - Import qui n'est pas « ok », ou reprise dans un jeu de données indisponible non confirmée : rien n'est inséré.
   * - **échec**
     - Erreur inattendue ou fichier ``--source-file`` refusé : rien n'est inséré, le message d'erreur est affiché.

.. _reprise-modifications:

Ce que modifie apply
^^^^^^^^^^^^^^^^^^^^

Pour chaque import repris :

- **destination** : insertion des entités perdues, rattachées à l'import d'origine (``id_import``) avec sa date de création (``meta_create_date``) ;
- ``gn_imports.cor_import_datasets`` : ajout des jeux de données des lignes reprises qui n'étaient pas encore associés à l'import ;
- ``gn_imports.t_imports.statistics`` : statistiques issues de la destination recalculées (``import_count`` est conservé) et ajout de ``recovered_line_no``, la liste des lignes reprises ; la date de modification de l'import n'est pas changée ;
- ``gn_imports.t_imports.source_file`` : remplacé par le fichier corrigé, avec ``--source-file`` uniquement.

L'import temporaire utilisé pour l'insertion est supprimé, avec ses données transitoires et ses erreurs.

Transaction, relance et codes de sortie
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

- **Transaction** : chaque import est traité séparément, un import refusé ou en échec n'empêche pas la reprise des autres. Le tout tient dans une seule transaction, enregistrée à la fin d'``apply`` (jamais avec ``check`` ni ``--dry-run``).
- **Relance** : un import repris porte la statistique ``recovered_line_no`` et n'est plus analysé ; le script peut être relancé sans risque.
- **Codes de sortie** : 0 en cas de succès ; 1 si un import est en échec (les imports repris dans la même exécution sont tout de même enregistrés) ou si ``export-source`` n'a pas pu écrire le fichier ; 2 si les options sont invalides (``--lines`` sans ``--id-import``, ``--batch-size`` inférieur à 1…).

.. note::

   Une interruption (Ctrl-C) avant la fin d'``apply`` annule toute l'exécution, y compris les imports déjà affichés comme « repris ».

Limites et cas particuliers
```````````````````````````

Lignes sans identifiant
^^^^^^^^^^^^^^^^^^^^^^^

Une entité perdue ne peut être reconnue de façon certaine que si la ligne l'identifie (UUID, ou identifiant source comme ``id_station_source`` pour Occhab). Sinon, la ligne est reprise dès que les comptes concordent : rien n'exclut alors des données supprimées à la main après l'import et compensées par d'autres.

.. warning::

   Pour les imports dont les lignes n'ont ni UUID ni identifiant source, vérifiez le détail des lignes dans le rapport (``check -v``) avant ``apply`` : leur reprise ne repose que sur la concordance des comptes.

.. _reprise-monitoring:

Monitoring
^^^^^^^^^^

Les sites et visites identifiés par leur UUID dans le fichier sont reconnus. En revanche, les identifiants ``id_base_site_origin`` et ``id_base_visit_origin``, qui relient dans le fichier les visites à leur site et les observations à leur visite lorsqu'aucun UUID n'est fourni, ne sont pas enregistrés en base. Une ligne perdue qui répète un site ou une visite déjà importé, identifié uniquement par ces identifiants, ne peut donc pas être rapprochée de ce site ou de cette visite : le script trouve plus d'entités perdues que d'entités manquantes et l'import est classé « à vérifier ».

Si le fichier de l'import comporte une colonne d'UUID mappée pour cette entité (par ex. ``uuid_base_site`` ou ``uuid_base_visit``), vide sur la ligne perdue, renseignez-y l'UUID du site ou de la visite existant, visible dans le module Monitoring, puis reprenez l'import avec ce fichier corrigé (voir :ref:`Import « en erreur » : corriger le fichier source <reprise-corriger-fichier-source>`) : l'entité existante est reconnue par son UUID et seules les données réellement perdues sont insérées. Sinon (colonne absente du fichier, qui ne peut pas être ajoutée), ces données sont à saisir manuellement dans le module Monitoring.

Le recalcul des statistiques de l'import après la reprise s'appuie sur la méthode ``compute_statistics`` du module Monitoring, ajoutée dans Monitoring 1.4.1. Avec une version antérieure, c'est le calcul par défaut de GeoNature qui est utilisé : il recompte les sites, visites et observations de l'import, mais pas le nombre de taxons (``taxa_count``), qui reste celui d'avant la reprise.

.. warning::

   Mettez le module Monitoring à jour en version 1.4.1 ou supérieure avant de lancer ``apply``.
