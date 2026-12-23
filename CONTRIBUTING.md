# 🤝 CONTRIBUTING - Guide de Contribution IPPER

Ce document décrit les processus et conventions à suivre pour contribuer au projet IPPER.
Il vient en complément des GUIDELINES.md

---

## 📑 Table des Matières

1. [Prérequis](#-1-prérequis)
2. [Workflow Git](#-2-workflow-git)
3. [Conventions de Branches](#-3-conventions-de-branches)
4. [Conventions de Commits](#-4-conventions-de-commits)
5. [Processus de Pull Request](#-5-processus-de-pull-request)
6. [Code Review](#-6-code-review)
7. [Environnement de Développement](#-7-environnement-de-développement)

---

## 🔧 1. Prérequis

### Outils requis

| Outil          | Version | Rôle                                                    | Installation                                           |
| -------------- | ------- | ------------------------------------------------------- | ------------------------------------------------------ |
| Docker         | 24+     | Stack locale                                            | [docs.docker.com](https://docs.docker.com/get-docker/) |
| Docker Compose | 2.20+   | Inclus dans Docker Desktop (`docker-compose-plugin`)    |                                                        |
| Git            | 2.40+   |                                                         | [git-scm.com](https://git-scm.com/)                    |
| GitHub CLI     | 2.40+   | Clone du front, PR, GHCR (`gh auth login`)              | [cli.github.com](https://cli.github.com/)              |
| UV             | 0.5+    | Dépendances Python (Python 3.14 provisionné par uv)     | `curl -LsSf https://astral.sh/uv/install.sh \| sh`     |
| sops           | 3.9+    | Secrets ProConnect depuis SOPS (sinon saisie manuelle)  | `brew install sops` / binaire GitHub releases          |
| age            | 1.1+    | Optionnel : génération de clés (`make sops-keygen`)     | `brew install age` / `apt install age`                 |
| Node           | 24.15+  | Optionnel : tests e2e hors Docker (`make test-e2e*`)    | [nodejs.org](https://nodejs.org/)                      |

`make doctor` vérifie tout cela et affiche la commande d'installation adaptée (macOS, Linux, WSL)
pour chaque outil manquant.

### Configuration initiale

```bash
# 1. Cloner le repository
git clone git@github.com:FNCCR-ACTEE/ipper-back-public.git ipper-back
cd ipper-back

# 2. Lancer l'initialisation complète (prérequis, gh, SOPS, .env, front, Docker, DB)
make init-from-scratch

# 3. Vérifier que tout fonctionne
make up
curl http://localhost:8000/api/docs
```

### Configuration Git recommandée

```bash
# Identité
git config --global user.name "Prénom Nom"
git config --global user.email "prenom.nom@example.com"

# Comportement
git config --global pull.rebase true
git config --global fetch.prune true
git config --global diff.colorMoved zebra

# Alias utiles (ou les votre ou aucun ^^)
git config --global alias.co checkout
git config --global alias.br branch
git config --global alias.st status
git config --global alias.lg "log --oneline --graph --decorate -20"
```

---

## 🌿 2. Workflow Git

IPPER utilise le workflow **Git Flow** adapté :

```
                         (part de main)
                         ┌─hotfix/*───┐
                         │            ↓
main ─────●──●─────●─────●────────────●──●──► Staging
                                      │  ↑
                                      │  │ (no squash)
               (squash)               ↓  │
develop ──●──●─────●─────●────────────●──●───► Intégration
             │     ↑     │               ↑
             ↓     │     │         (fix  │ (squash)
feature/* ───●──●──┘     │        commit │
                         │      rebased) │
feature/* ───────────────●──●──●──●───●──┘
```

**Légende** :

-   `feature/*` : part de `develop`, merge vers `develop` (squash)
-   `hotfix/*` : **part de `main`**, merge vers `main` ET `develop` (pas de squash)
-   `develop` → `main` : **pas de squash** (historique complet préservé)

### Branches principales

| Branche   | Rôle                     | Déploiement |
| --------- | ------------------------ | ----------- |
| `main`    | Code en production       | Production  |
| `develop` | Intégration des features | Staging/Dev |

### Branches de travail

| Type       | Base      | Merge vers         | Usage                      |
| ---------- | --------- | ------------------ | -------------------------- |
| `hotfix/*` | `main`    | `main` + `develop` | Correction urgente (main → staging) |
| `feat/*`   | `develop` | `develop`          | Nouvelle fonctionnalité    |
| `fix/*`    | `develop` | `develop`          | Correction de bug          |
| `doc/*`    | `develop` | `develop`          | Documentation              |
| `chore/*`  | `develop` | `develop`          | Maintenance, refactoring   |
| `ci/*`     | `develop` | `develop`          | CI/CD                      |

### Cycle de vie d'une feature

```bash
# 1. Mettre à jour develop
git checkout develop
git pull origin develop

# 2. Créer la branche feature
git checkout -b feat/is-123-add-filtres-pdl

# 3. Développer (commits atomiques)
git add .
git commit -m "feat(pdl): add energy type filter"

# 4. Pousser régulièrement
git push origin feat/is-123-add-filtres-pdl

# 5. Avant la PR, rebaser sur develop
git fetch origin
git rebase origin/develop

# 6. Pousser (force si rebase)
git push origin feat/is-123-add-filtres-pdl --force-with-lease

# 7. Créer la Pull Request sur GitHub
# 8. Après approbation : Squash and merge (recommandé)
#    → Combine tous les commits en un seul dans develop
```

### Cycle de vie d'un hotfix

```bash
# 1. Partir de main
git checkout main
git pull origin main

# 2. Créer la branche hotfix
git checkout -b hotfix/is-456-fix-auth-crash

# 3. Corriger et commiter
git commit -m "fix(auth): resolve null pointer on token refresh"

# 4. Créer PR vers main
#    ⚠️ PAS de squash (préserver l'historique complet)

# 5. Après merge dans main, créer PR vers develop
#    ⚠️ PAS de squash (cohérence avec main)
```

---

## 🏷️ 3. Conventions de Branches

### Format

```
<type>/<initiales>_<ticket>_<description>
```

| Élément       | Description                      | Exemple                                       |
| ------------- | -------------------------------- | --------------------------------------------- |
| `type`        | Type de branche                  | `feat`, `fix`, `hotfix`, `doc`, `chore`, `ci` |
| `ticket`      | Numéro du ticket Jira            | `is-123`, `is-456`                            |
| `description` | Description courte en kebab-case | `add-filtres-pdl`                             |

### Exemples

```bash
# ✅ BON
feat/is-123-add-filters-pdl
fix/is-456-correction-calcul_kwh
hotfix/is-789-fix-auth-crash

# ❌ MAUVAIS
feature/add_filters              # Pas le bon format
feat/is-123/pdl-filters          # Pas d'arbo poussée
feat/123                         # Pas de description
FEAT/IS-123-FILTRES              # Pas de majuscules
```

---

## 📝 4. Conventions de Commits

IPPER utilise la spécification [Conventional Commits](https://www.conventionalcommits.org/).
A respecter au moins pour le commit principal des braches sur lequel on squash !

### Format

```
<type>(<scope>): <description>

[body]

[footer]
```

### Types autorisés

| Type       | Emoji | Description                                  | Exemple                                  |
| ---------- | ----- | -------------------------------------------- | ---------------------------------------- |
| `feat`     | ✨    | Nouvelle fonctionnalité                      | `feat(pdl): add energy filter`           |
| `fix`      | 🐛    | Correction de bug                            | `fix(auth): resolve token refresh`       |
| `docs`     | 📝    | Documentation                                | `docs(readme): update install steps`     |
| `style`    | 💄    | Formatage (pas de changement de code)        | `style(api): format with ruff`           |
| `refactor` | ♻️    | Refactoring (pas de nouvelle feature ni fix) | `refactor(services): extract validation` |
| `perf`     | ⚡    | Amélioration de performance                  | `perf(db): add index on site_id`         |
| `test`     | ✅    | Ajout ou modification de tests               | `test(pdl): add filter tests`            |
| `build`    | 📦    | Build, dépendances                           | `build(deps): upgrade pydantic to 2.10`  |
| `ci`       | 👷    | CI/CD                                        | `ci(github): add coverage report`        |
| `chore`    | 🔧    | Maintenance                                  | `chore(scripts): cleanup old migrations` |
| `revert`   | ⏪    | Revert d'un commit                           | `revert: feat(pdl): add energy filter`   |

### Scopes courants

| Scope      | Domaine                       |
| ---------- | ----------------------------- |
| `api`      | Routes, controllers           |
| `db`       | Database, migrations          |
| `auth`     | Authentication, authorization |
| `pdl`      | Points de livraison           |
| `site`     | Sites inventaire              |
| `batiment` | Bâtiments                     |
| `user`     | Utilisateurs                  |
| `vehicule` | Consommations véhicules       |
| `deps`     | Dépendances                   |
| `docker`   | Docker, containers            |
| `ci`       | CI/CD                         |

### Exemples

```bash
# ✅ BON - Commits atomiques et descriptifs
feat(pdl): add energy type filter to list endpoint
fix(auth): resolve null pointer on token refresh
docs(api): add swagger examples for vehicle consumption
test(site): add integration tests for create endpoint
refactor(services): extract kWh calculation to utility
perf(db): add composite index on (op_id, annee)
build(deps): upgrade fastapi from 0.115.0 to 0.115.13
ci(github): add parallel test execution

# ✅ BON - Avec body explicatif
feat(pdl): add batch creation endpoint

Allows creating multiple PDLs in a single transaction.
All items succeed or all fail (atomic operation).

Closes #123

# ❌ MAUVAIS
update code                      # Pas de type, trop vague
feat: stuff                      # Pas de scope, description vague
feat(pdl)add filter              # Manque le ":"
FEAT(PDL): Add Filter            # Pas de majuscule, pas de casse correcte
feat(pdl): Add energy type filter to the list endpoint for filtering by type  # Trop long (>72 chars)
```

### Règles

| Règle           | Description                                               |
| --------------- | --------------------------------------------------------- |
| **Longueur**    | Header ≤ 72 caractères                                    |
| **Casse**       | Header en minuscules (sauf noms propres)                  |
| **Ponctuation** | Pas de point à la fin du header                           |
| **Impératif**   | Utiliser l'impératif (`add`, `fix`, pas `added`, `fixed`) |
| **Langue**      | Anglais pour les commits                                  |
| **Body**        | Ligne vide entre header et body                           |
| **Footer**      | `Closes #123` pour lier aux tickets                       |

### Hooks de validation

Les commits sont validés automatiquement par un hook `commit-msg` (via prek) :

```bash
# Installation des hooks
make install-prek

# Le hook rejette les commits non conformes
$ git commit -m "update stuff"
❌ Commit message does not follow Conventional Commits format
```

---

## 🚀 5. Processus de Pull Request

### Avant de créer une PR

```bash
# 1. Vérifier que les tests passent
make test-back

# 2. Vérifier le linting
make lint-back

# 3. Rebaser sur develop
git fetch origin
git rebase origin/develop

# 4. Résoudre les conflits si nécessaire
# 5. Pousser
git push origin <branch> --force-with-lease
```

### Création de la PR

1. **Aller sur GitHub** : `https://github.com/FNCCR-ACTEE/ipper-back-public/compare`
2. **Sélectionner** : Source branch → Target branch (`develop`)
3. **Remplir le template** (voir section suivante)
4. **Assigner** : Vous-même comme assignee
5. **Reviewer** : Au moins 1 reviewer de l'équipe
6. **Labels** : Ajouter les labels appropriés

### Template de PR

Le template complet est disponible dans `.github/pull_request_template.md`.

Structure minimale :

```markdown
## Objective

<!-- Description brève de la feature -->

Closes #<ticket>
```

### Titre de la PR

Format : `<type>(<scope>): <description>`

```bash
# ✅ BON
feat(pdl): add energy type filter
fix(auth): resolve token refresh issue
docs(api): add swagger examples

# ❌ MAUVAIS
Add filter                       # Pas de type/scope
WIP: working on stuff            # WIP pas dans le titre final
```

### Labels recommandés

| Label           | Usage                       |
| --------------- | --------------------------- |
| `feature`       | Nouvelle fonctionnalité     |
| `bugfix`        | Correction de bug           |
| `hotfix`        | Correction urgente          |
| `documentation` | Documentation               |
| `needs-review`  | En attente de review        |
| `wip`           | Work in progress (Draft PR) |
| `blocked`       | Bloqué par une dépendance   |

### Draft PR (WIP)

Pour une PR en cours de développement :

-   Préfixer le titre avec `Draft:` ou utiliser le bouton "Mark as draft"
-   Permet de partager le travail en cours sans déclencher de review

---

## 🔍 6. Code Review

### Rôles

| Rôle         | Responsabilité                                                                |
| ------------ | ----------------------------------------------------------------------------- |
| **Author**   | Crée la PR, répond aux commentaires, applique les corrections                 |
| **Reviewer** | Examine le code, laisse des commentaires, approuve ou demande des changements |
| **Author**   | Merge la PR après approbation                                                 |

### Checklist du Reviewer

#### Code Quality

-   [ ] Le code suit les conventions de [GUIDELINES.md](GUIDELINES.md)
-   [ ] Pas de code mort, commenté ou debug (`print`, `console.log`)
-   [ ] Pas de `FIXME` ou `TODO` bloquants
-   [ ] Nommage clair et cohérent
-   [ ] Fonctions courtes et focalisées (single responsibility)

#### Architecture

-   [ ] Séparation des responsabilités (controller → service → model)
-   [ ] Pas de logique métier dans les controllers
-   [ ] Pas d'accès direct à la DB dans les controllers
-   [ ] Dependencies injectées correctement

#### API (si applicable)

-   [ ] URLs en kebab-case, pluriel, flat design
-   [ ] `response_model` et `status_code` appropriés
-   [ ] Swagger documenté (summary, examples)
-   [ ] Codes d'erreur gérés (404, 422, etc.)

#### Database (si applicable)

-   [ ] Migration réversible (`downgrade()` fonctionnel)
-   [ ] Index appropriés
-   [ ] Contraintes CHECK si nécessaire
-   [ ] Fixtures mises à jour

#### Tests

-   [ ] Tests unitaires pour la logique métier
-   [ ] Tests d'intégration pour les endpoints
-   [ ] Cas d'erreur couverts
-   [ ] Assertions significatives (pas juste `status_code == 200`)

#### Sécurité

-   [ ] Pas de secrets hardcodés
-   [ ] Validation des entrées utilisateur
-   [ ] Autorisations vérifiées

### Processus de Review

```
┌─────────────────────────────────────────────────────────────────┐
│  1. Author crée la PR                                           │
│     ↓                                                           │
│  2. Reviewer assigné reçoit notification (Teams)                │
│     ↓                                                           │
│  3. Reviewer examine le code -> émoticone Yeux sur le msg       │
│     ├─► Approve ────────────────────────────► 5. Author Merge   │
│     └─► Request Changes ──► 4. Author corrige ──► 3. Re-review  │
└─────────────────────────────────────────────────────────────────┘
```

### Bonnes pratiques de Review

#### Pour le Reviewer

| ✅ Faire                          | ❌ Ne pas faire             |
| --------------------------------- | --------------------------- |
| Être constructif et respectueux   | Critiquer la personne       |
| Expliquer le "pourquoi"           | Juste dire "c'est faux"     |
| Proposer des alternatives         | Imposer son style personnel |
| Distinguer bloquant vs suggestion | Tout traiter comme bloquant |
| Répondre rapidement (<24h)        | Laisser traîner les reviews |

#### Format des commentaires

```markdown
# Bloquant (doit être corrigé)

🔴 **Bloquant** : Cette requête N+1 va causer des problèmes de performance.
Suggestion : utiliser `selectinload()` pour eager loading.

# Suggestion (amélioration optionnelle)

💡 **Suggestion** : On pourrait extraire cette logique dans une fonction utilitaire.

# Question (demande de clarification)

❓ **Question** : Pourquoi ce choix plutôt que X ?

# Nitpick (détail mineur)

🔍 **Nitpick** : Typo dans le commentaire ligne 42.
```

#### Pour l'Author

| ✅ Faire                            | ❌ Ne pas faire             |
| ----------------------------------- | --------------------------- |
| Répondre à tous les commentaires    | Ignorer des commentaires    |
| Expliquer vos choix si pertinent    | Se justifier défensivement  |
| Appliquer les corrections           | Argumenter sans fin         |
| Demander des clarifications         | Supposer avoir compris      |
| Marquer "Resolved" après correction | Laisser les threads ouverts |

### Approbation et Merge

**Règles de merge :**

-   ✅ Au moins 1 approbation requise
-   ✅ Pipeline CI passant (tests + lint)
-   ✅ Pas de conversations non résolues
-   ✅ Branche à jour avec `develop`

**Stratégie de merge (importante) :**

| Source → Destination    | Squash ?                 | Raison                                          |
| ----------------------- | ------------------------ | ----------------------------------------------- |
| `feature/*` → `develop` | ✅ **Oui (obligatoire)** | Historique develop propre, 1 commit = 1 feature |
| `develop` → `main`      | ❌ **Non (interdit)**    | Préserver l'historique complet des releases     |
| `hotfix/*` → `main`     | ❌ **Non (interdit)**    | Traçabilité des corrections urgentes            |
| `hotfix/*` → `develop`  | ❌ **Non (interdit)**    | Cohérence avec le merge main                    |

**Options disponibles :**

-   **Squash and merge** : Combine tous les commits en un seul (pour `feature/*` uniquement)
-   **Merge commit** : Préserve tous les commits (pour `develop` → `main` et `hotfix/*`)

---

## 💻 7. Environnement de Développement

### IDE Recommandé

**VS Code ou Cursor** avec les extensions :

| Extension      | Usage                     |
| -------------- | ------------------------- |
| Python         | Support Python            |
| Pylance        | IntelliSense avancé       |
| Ruff           | Linting et formatting     |
| GitLens        | Git intégré avancé        |
| autoDocstring  | Génération de docstrings  |
| indent-rainbow | Visualisation indentation |

### Configuration VS Code

```json
// .vscode/settings.json
{
    "python.defaultInterpreterPath": ".venv/bin/python",
    "python.analysis.typeCheckingMode": "basic",
    "[python]": {
        "editor.defaultFormatter": "charliermarsh.ruff",
        "editor.formatOnSave": true,
        "editor.codeActionsOnSave": {
            "source.fixAll.ruff": "explicit",
            "source.organizeImports.ruff": "explicit"
        }
    },
    "files.exclude": {
        "**/__pycache__": true,
        "**/.pytest_cache": true,
        ".venv": true
    }
}
```

### Commandes Make utiles

| Commande          | Description                |
| ----------------- | -------------------------- |
| `make up`         | Démarrer tous les services |
| `make down`       | Arrêter tous les services  |
| `make test-back`  | Lancer les tests           |
| `make lint-back`  | Linter le code             |
| `make logs-back`  | Voir les logs backend      |
| `make flogs-back` | Suivre les logs backend    |
| `make migrate-db` | Appliquer les migrations   |
| `make backup-db`  | Sauvegarder la DB          |

### Workflow quotidien

```bash
# Matin - Mise à jour
git checkout develop
git pull origin develop

# Si on récupère des migrations et qu'on en a une en cours : la replacer derrière la head de develop
# (make check-migrations dit quoi changer ; détail dans GUIDELINES.md, « Collision de migrations »)
make check-migrations
# soit corriger down_revision (et l'id s'il est pris), soit régénérer la migration :
rm app/migrations/versions/2025_..._my_migration.py
make revise-db MSG="My migration"
# ⚠️  Complete DB reset: down → delete last backup (yours) → rebuild → migrate (apply yours) → backup
make new-backup-after-rebase

# Développement
git checkout -b feat/is-123-ma-feature
# ... coder ...
make test-back
make lint-back
git add .
git commit -m "feat(scope): description"

# Fin de journée - Push
git push origin feat/is-123-ma-feature
```

---

## 📚 Ressources

-   [GUIDELINES.md](GUIDELINES.md) - Conventions de code
-   [README.md](README.md) - Documentation projet
-   [Conventional Commits](https://www.conventionalcommits.org/)
-   [Git Flow](https://nvie.com/posts/a-successful-git-branching-model/)

---

_Document maintenu par l'équipe IPPER. Pour toute suggestion d'amélioration, créer une issue ou une PR._
