<!--- Fournissez un résumé général de vos modifications dans le Titre ci-dessus -->

## Description

<!--- Décrivez vos changements plus en détail -->

## Ticket associé

<!--- Si vous proposez une nouvelle fonctionnalité ou une évolution, veuillez d'abord en discuter dans un ticket -->
<!--- Si vous corrigez un bug, il devrait y avoir un ticket décrivant le problème avec les étapes pour le reproduire -->
<!--- Merci d'[associer le ticket](https://docs.github.com/en/issues/tracking-your-work-with-issues/linking-a-pull-request-to-an-issue) ici : -->

## Liste de vérifications

- [ ] J'ai suivi la [documentation de développement](https://docs.geonature.fr/development.html)
- [ ] J'ai suivi le [guide de contribution](https://github.com/PnX-SI/GeoNature/blob/master/CONTRIBUTING.md)
- [ ] Une entrée a été ajoutée au fichier `docs/CHANGELOG.md` dans la partie [Unreleased]
- [ ] La documentation (`docs/`) a été mise à jour si nécessaire
- [ ] J'ai ajouté des tests backend qui garantissent que mon développement est fonctionnel et sera maintenable dans le temps (pytest)
- [ ] J'ai documenté/commenté les nouvelles fonctions, classes ou bloc de codes complexes
- [ ] Si des évolutions de la bases de données sont nécessaires, j'utilise le système de migration Alembic
- [ ] Les nouvelles migrations fonctionnent sans droits super-utilisateur PostgreSQL et n'utilisent pas les modèles SQLAlchemy
- [ ] Le code est formaté (`black .` et `npm run format`)
- [ ] Ma PR mentionne le ticket associé

### Utilisation de l'IA

_Ignorez les cases à cocher ci-dessous 👇 si vous n'avez pas utilisé d'IA pour votre contribution._

- [ ] J'ai utilisé une assistance IA pour produire une partie ou la totalité de cette contribution
- [ ] J'ai lu, revu, compris et je peux expliquer le code que je soumets avec un mainteneur

<!-- ⚠️ IMPORTANT : Toutes les nouvelles lignes de code doivent être testées -->
<!-- ⚠️ Les PR sont toujours revues par au moins une personne avant d'être intégrées -->
<!-- Les pull requests doivent cibler la branche `develop` de ce dépôt -->
