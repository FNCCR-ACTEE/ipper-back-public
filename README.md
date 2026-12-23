# Bienvenue sur le projet API IPPER 👋

Bienvenue sur l'API de l'application **IPPER**: Inventaire Public du Patrimoine, de l'Energie et de la Renovation. Cette application est destinée à être utilisée par les administrations publiques.

## 🚀 Commandes Make Essentielles

### Démarrage Rapide

```bash
# Démarrer tous les services (DB + Backend + Frontend)
make up-build
make up

# Démarrer individuellement sans build
make up-back               # Backend (+ DB)
make up-front              # Frontend
make up-db                 # Base de données uniquement
make up-pgadmin            # PgAdmin
```

### Gestion des Services

```bash
# Redémarrer
make restart-back          # Redémarrer le backend
make restart-front         # Redémarrer le frontend
make restart-db            # Redémarrer le db

# Arrêter
make down                  # Arrêter tous les services
make clean                 # Nettoyer les conteneurs
make clean-all             # Nettoyer conteneurs + volumes
make prune                 # Nettoyer TOUTES les ressources Docker ⚠️
```

### Import automatique des utilisateurs

Les utilisateurs sont importés automatiquement au démarrage de la base de données depuis `app/fixtures/data/users.yaml` :

```bash
# Modifier la configuration utilisateurs
vim app/fixtures/data/users.yaml

# Appliquer les changements (restore d'un db + mise à jour des users depuis YAML)
# Note: Les users du backup sont préservés, seuls les nouveaux/modifiés sont ajoutés
make clean-all && make up-db && make setup-db

# Voir les logs d'import
make logs-db
```

Voir `app/config/README.md` pour la documentation complète de la configuration.

### Logs et Monitoring

```bash
make logs                  # Derniers 100 logs (tous services)
make flogs                 # Suivre les logs en temps réel

make logs-back            # Logs du backend
make flogs-back           # Suivre logs backend

make logs-front           # Logs du frontend
make flogs-front          # Suivre logs frontend

make logs-db
make flogs-db
```

### Développement Local

```bash
# Backend avec hot-reload + DB Docker
make run-back-local

# Linting et formatage
make lint-back             # Ruff linting et formatage
```

### Stockage de fichiers (S3) et antivirus

```bash
make up                         # lance aussi le S3 local (RustFS) et crée le bucket ipper-local
                                # console : http://localhost:9001/rustfs/console/ (S3_ACCESS_KEY / S3_SECRET_KEY du .env)
make up-antivirus               # antivirus ADEME av-scanner, moteur factice scanner-ok (http://localhost:9005/status)
make up-antivirus CLAMD=1       # avec le vrai ClamAV (~1,1 Go de RAM), détecte le fichier de test EICAR
make antivirus-smoke [CLAMD=1]  # test de bout en bout : quarantaine/ -> scan -> fichiers/
make down-antivirus             # arrêter l'antivirus
```

Les images av-scanner sont sur le registre GitLab ADEME : il faut le rôle Reporter sur
`ademe-group/avscanner/avscanner` et un `docker login cr-gitlab.ademe.fr` avec un token `read_registry`.
Les ports sont décalés dans un worktree (`make info`).

### Gestion PgAdmin

```bash
# Démarrer PgAdmin
make up-pgadmin            # Démarrer pgAdmin (http://localhost:5050)
                          # Login: admin@ipper.fr / Password: admin

# Gestion PgAdmin
make restart-pgadmin       # Redémarrer pgAdmin
make down-pgadmin         # Arrêter pgAdmin
make clean-pgadmin        # Nettoyer pgAdmin + volumes

# Logs PgAdmin
make logs-pgadmin         # Derniers logs pgAdmin
make flogs-pgadmin        # Suivre logs pgAdmin
```

## 📚 Documentation Complète

IPPER dispose d'une documentation complète organisée en plusieurs fichiers :

| Fichier | Description | Public visé |
|---------|-------------|-------------|
| [**README.md**](README.md) | Guide utilisateur : installation, commandes Make, démarrage rapide | Tous les développeurs |
| [**CONTRIBUTING.md**](CONTRIBUTING.md) | Guide de contribution : Git workflow, conventions de branches/commits, PR, code review | Contributeurs |
| [**GUIDELINES.md**](GUIDELINES.md) | Conventions de code : structure projet, nommage, API, base de données, schemas | Développeurs |

### 📖 Par où commencer ?

1. **Nouveau sur le projet** → Lisez d'abord [README.md](README.md) (ce fichier) pour l'installation et les commandes de base
2. **Avant de contribuer** → Consultez [CONTRIBUTING.md](CONTRIBUTING.md) pour le workflow Git et les conventions
3. **Pendant le développement** → Référez-vous à [GUIDELINES.md](GUIDELINES.md) pour les conventions de code

## ✏️ Requirements

Vous trouverez ici les dépendances du back-end:

[![python official](https://img.shields.io/static/v1?label=Python&color=FFE873&message=3.14&style=flat&logo=Python&labelColor=306998&logoColor=fff)](https://www.python.org/downloads/release/python-3140/)
[![UV](https://img.shields.io/static/v1?color=blue&message=0.9.x&style=flat&label=UV&labelColor=FF6B6B&logo=python&logoColor=fff)](https://docs.astral.sh/uv/)
[![fastAPI official](https://img.shields.io/static/v1?color=grey&message=0.123.x&style=flat&label=FastAPI&labelColor=000&logo=FastAPI&logoColor=fff)](https://fastapi.tiangolo.com/)
[![gunicorn official](https://img.shields.io/static/v1?color=grey&message=x.x.x&style=flat&label=Gunicorn&labelColor=138b44&logo=gunicorn&logoColor=fff)](https://www.uvicorn.org/)
[![PostgreSQL](https://img.shields.io/static/v1?color=blue&message=18&style=flat&label=PostgreSQL&labelColor=336791&logo=postgresql&logoColor=fff)](https://www.postgresql.org/)
[![PostGIS](https://img.shields.io/static/v1?color=blue&message=y.y.y&style=flat&label=PostGIS&labelColor=008000&logo=postgresql&logoColor=fff)](https://postgis.net/)

Pipeline

La pipeline GitHub Actions comprend des processus automatisés pour le linting, les tests et le reporting de couverture.

API Rest développée avec le framework FastAPI.

## Structure de projet

```
📦ipper
 ┣ 📂.github
 ┣ 📜Makefile
 ┣ 📜README.md
 ┣ 📂app
 ┃ ┣ 📜main.py
 ┃ ┣ 📂config               # Configuration centralisée
 ┃ ┃ ┣ 📜README.md          # Documentation configuration
 ┃ ┃ ┗ 📂postgis
 ┃ ┃   ┣ 📜extra.conf       # Configuration PostGIS
 ┃ ┃   ┗ 📜import-users.sh  # Script import utilisateurs
 ┃ ┗ ...
 ┣ 📜pyproject.toml
 ┣ 📜uv.lock
 ┗ 📜.gitignore

```

-   📦IPPER: Le projet de base
-   📂.github: GitHub Actions workflows et PR templates
-   📂app: Backend Python avec configuration centralisée

## 🔧 Development

Commencez par cloner le dépôt depuis GitHub à l'aide de la commande suivante :

```bash
git clone https://github.com/FNCCR-ACTEE/ipper-back-public.git ipper-back
cd ipper-back
make init-from-scratch   # ou make doctor pour ne vérifier que les prérequis
```

Le script d'initialisation fonctionne sur macOS, Linux et Windows/WSL : il vérifie les prérequis
(Docker, git, gh, uv, sops…), affiche la commande d'installation adaptée à la plateforme pour ceux
qui manquent, s'authentifie sur GitHub avec `gh`, construit le `.env`, clone le front dans
`../ipper-front`, démarre la stack Docker et restaure la base.

### 🔐 UpSignOn et la clé `sopskeys.txt`

**UpSignOn** est le coffre de secrets de l'équipe IPPER. Pour le poste de dev, une seule chose y est
indispensable : la **clé age partagée FNCCR**, un petit fichier texte nommé `sopskeys.txt`. Elle
déchiffre les fichiers `deployment/env/*.env.enc.yaml`, dont `local.env.enc.yaml` (ProConnect
sandbox, clé Brevo, feature flags, identifiants des API partenaires) : avec elle,
`make init-from-scratch` et `make setup-env` recopient toutes ses clés dans le `.env` sans rien
demander. Sans elle, le script demande les trois valeurs ProConnect à la main (elles sont
aussi dans UpSignOn, en clair).

**1. Récupérer la clé**

1. Installez l'application UpSignOn : <https://upsignon.eu/fr/downloads>
2. Demandez l'accès au coffre IPPER à votre responsable technique, puis ouvrez-le :
   <https://pro.upsignon.eu/7590b24b-488e-474b-815b-eea8a30d2590>
3. Ouvrez l'entrée **`sopskeys.txt`** (clé age FNCCR) et copiez son contenu tel quel. Il ressemble à :

    ```text
    # created: 2025-01-01T00:00:00Z - fnccr-shared
    # public key: age19ugyg2sjvzqcqu4upwd28m0xwnl2nfcj3wzgu4rehmukteqmky6q8hansu
    AGE-SECRET-KEY-1...
    ```

    Le fichier peut contenir plusieurs clés (une par bloc) : gardez tout.

**2. Placer la clé** (au choix, les deux emplacements sont lus par les scripts, le fichier est git-ignoré)

| Emplacement                        | Portée                                                        |
| ---------------------------------- | ------------------------------------------------------------- |
| `ipper-back/sopskeys.txt`          | ce dépôt et ses worktrees créés par `make worktree`           |
| `~/.config/sops/age/keys.txt`      | tous vos clones (emplacement par défaut de `sops`, recommandé) |

```bash
# exemple : depuis le contenu copié dans le presse-papier (macOS)
mkdir -p ~/.config/sops/age && pbpaste > ~/.config/sops/age/keys.txt
```

**3. Vérifier**

```bash
make doctor            # la dernière ligne « Clé age : … » indique le fichier trouvé
make setup-env         # ou make init-from-scratch : plus aucune saisie ProConnect
```

Ne commitez jamais ce fichier et ne le collez pas dans un ticket ou un chat : il ouvre les secrets de
tous les environnements FNCCR (develop, review, staging…).

### 🔑 Configuration GitHub

L'onboarding s'appuie sur [GitHub CLI](https://cli.github.com/) (`gh auth login`, scopes `repo`
et `read:packages`) : clone du front, création de pull request, génération du `.npmrc` du front
(paquets `@fnccr-actee` sur GitHub Packages, requis par `npm ci`) et accès optionnel au registre
d'images `ghcr.io` (`make login`). Le token reste dans le trousseau du système.

Pour cloner le repository :

**Clone SSH (recommandé) :**

```bash
git clone git@github.com:FNCCR-ACTEE/ipper-back-public.git
```

**Clone HTTPS :**

```bash
git clone https://github.com/FNCCR-ACTEE/ipper-back-public.git
```

### 👤 Comptes de connexion en local

La base locale (`make setup-db`) et `app/fixtures/data/users.yaml` ne contiennent que des **comptes
fictifs `@example.org`**, un par rôle. Les comptes par rôle sont rattachés à Vincennes, qui a des
sites et des bâtiments dès la restauration. Tous ont le mot de passe **`ipper`** sur le Keycloak
local.

| Compte | Rôle(s) | Pour tester |
|--------|---------|-------------|
| `ipper-admin@example.org` | administrateur IPPER | back-office, toutes les collectivités |
| `ipper-editor@example.org` | éditeur IPPER | saisie transverse sans administration |
| `admin@example.org` | administrateur de Vincennes, Malakoff, Île-de-France | gestion des membres, demandes d'accès, déclaration |
| `editor@example.org` | éditeur de Vincennes et Malakoff | saisie de toutes les données |
| `reader@example.org` | lecteur de Vincennes | consultation seule |
| `editor-sites-pdl@example.org` | éditeur sites et PDL (Vincennes) | droits par domaine |
| `editor-eclairage-pdl@example.org` | éditeur éclairage et PDL (Vincennes) | droits par domaine |
| `editor-vehicules@example.org` | éditeur véhicules (Vincennes) | droits par domaine |
| `editor-sites-pdl-eclairage@example.org` | éditeur sites, PDL, éclairage (Vincennes) | droits par domaine |
| `editor-sites-pdl-vehicules@example.org` | éditeur sites, PDL, véhicules (Vincennes) | droits par domaine |
| `nouveau@example.org` | aucun | arrivée d'un nouvel utilisateur, demande d'accès |
| `prive@example.org` | aucun, prestataire privé en attente | demande d'accès d'un privé |
| `prive-editor@example.org` | éditeur de Vincennes, prestataire privé | privé à qui une collectivité a donné un rôle |
| `e2e-user@example.org` | administrateur IPPER et de plusieurs collectivités | compte technique des tests E2E |

**Connexion par le fournisseur d'identité du compose** (`OIDC_PROVIDER_NAME=Keycloak`, défaut de
`.env.example`, du fichier SOPS local et des worktrees : `make setup-env` et `make worktree`
écrivent tout le bloc `OIDC_*`) : `make up` démarre aussi un Keycloak
(`http://localhost:8180`, port décalé dans un worktree : `make info`). Le bouton de connexion du
front y mène : saisissez un des comptes ci-dessus et le mot de passe **`ipper`**. Pour un appel
d'API sans navigateur, générez un token d'un compte (la base de la stack doit tourner) :

```bash
DATABASE_HOST=localhost DATABASE_PORT=$(make -s print-var VAR=DATABASE_HOST_PORT) ENVIRONMENT=e2e \
  uv run python -m app.cli.generate_token --email editor@example.org
```

La console d'administration de Keycloak (`/admin`, `admin` / `admin`) sert à inspecter le realm `ipper`, chargé au démarrage depuis
`app/config/keycloak/ipper-realm.json` : un compte ajouté à `users.yaml` doit l'être aussi dans
le realm (un test vérifie qu'ils restent alignés). Pour passer au sandbox ProConnect sur le
stack de base (port 4200, VPN ACTEE), remplacez le bloc `OIDC_*` de `.env` par les valeurs
ProConnect (voir [docs/fournisseur-identite.md](docs/fournisseur-identite.md)), puis
`docker compose restart backend`. Le fonctionnement et le branchement d'un autre fournisseur sont décrits dans
[docs/fournisseur-identite.md](docs/fournisseur-identite.md).

**Connexion par lien magique** (second chemin, quel que soit le fournisseur) : saisissez l'adresse
sur la page de connexion. En `ENVIRONMENT=local`, aucun e-mail n'est envoyé : le lien s'affiche
dans les logs du worker.

```bash
make flogs-worker   # chercher "Magic link for admin@example.org (local only): http://…"
```

**Garder votre compte réel** (sandbox ProConnect, VPN ACTEE) : copiez
`app/fixtures/data/users.local.yaml.example` en `app/fixtures/data/users.local.yaml` (non suivi
par git), mettez-y l'e-mail de votre compte ProConnect et vos rôles, puis `make update-users`.
La connexion retrouve le compte par e-mail : aucun identifiant du fournisseur n'est à recopier.

**Dump de la base** : `make backup-db` anonymise une copie temporaire de la base
(`app/db/anonymize_dump.sql`) avant de l'exporter, et refuse le dump s'il contient encore une
adresse e-mail hors `@example.org`. Votre base locale n'est pas modifiée.

### Backend

#### Gestion des variables d'environnement

L'application charge les variables d'environnement à partir du fichier `.env` unique à la racine du projet (complété par les variables du shell, qui ont priorité).

#### Sélection de l'environnement

L'environnement actif est défini via la variable `ENVIRONMENT`. Les valeurs acceptées sont les noms canoniques : `local`, `ci`, `develop`, `staging`, `e2e`, `review`, `ademe-integration`, `ademe-recette`, `ademe-preproduction`, `ademe-production` (toute autre valeur est rejetée au démarrage).

Pour les terminaux bash :

```bash
export ENVIRONMENT=local
```

Pour les terminaux PowerShell :

```powershell
$env:ENVIRONMENT = "local"
```

#### Configuration centralisée

La configuration de l'application est centralisée dans `app/config/` :

```
📦ipper
 ┣ 📂app
 ┃ ┣ 📂config
 ┃ ┃ ┣ 📜README.md          # Documentation configuration
 ┃ ┃ ┣ 📜logging.conf       # Configuration logs
 ┃ ┃ ┗ 📂postgis
 ┃ ┃   ┣ 📜extra.conf       # Configuration PostGIS
 ┃ ┃   ┗ 📜import-users.sh  # Script import utilisateurs
```

Les fichiers `.env*` sont git-ignorés.
Pour connaître les valeurs à définir dans chaque environnement, consultez les variables CI/CD ou les responsables de chaque environnement.

Les fichiers d'environnement sont maintenant gérés automatiquement :

-   `.env.example` : Versionné avec les valeurs par défaut
-   `.env` : Généré automatiquement par `make init-from-scratch` ou `make setup-env`

Exemple de fichier `.env`

```shell
#   de la base de données
DATABASE_USER=xxx            # Nom d'utilisateur pour la base de données
DATABASE_PASSWORD=xxx        # Mot de passe de l'utilisateur
DATABASE_HOST=xxx            # Hôte de la base de données (ex : localhost ou une adresse IP)
DATABASE_PORT=xxx            # Port utilisé par la base de données (ex : 5432 pour PostgreSQL)
DATABASE_NAME=xxx            # Nom de la base de données

# Configuration générale
DEBUG=xxx                    # Mode debug (true/false ou 1/0 selon le framework)
AUDIT=xxx                    # Mode audit - Active/désactive le logging des actions HTTP, SQL et métier (true/false, défaut: false)
                              # Note: Les listeners SQL sont enregistrés via enable_sql_audit() au démarrage.
                              # Avec AUDIT=false, chaque listener fait un early return (pas d'exécution).

# Paramètres de cryptographie
SECRET_KEY=xxx               # Clé secrète pour le chiffrement et la signature des tokens
ALGORITHM=xxx
TOKEN_DURATION=xxx
ENVIRONMENT=xxx

# Fournisseur d'identité OpenID Connect (ProConnect, Keycloak...)
OIDC_PROVIDER_NAME=xxxxx     # « ProConnect » : bouton ProConnect du front ; sinon bouton générique
OIDC_DISCOVERY_URL=xxxxx     # .well-known/openid-configuration, vue du backend
OIDC_CLIENT_ID=xxxxx
OIDC_CLIENT_SECRET=xxxxx
OIDC_SCOPES=xxxxx

```

#### SOPS

Les variables d'environnement des environnements déployés (FNCCR : `develop`,
`staging`, `e2e`, `review` — ADEME : `ademe-integration`, `ademe-recette`,
`ademe-preproduction`, `ademe-production`) sont gérées par [SOPS](https://getsops.io/). Les
fichiers .env sont commités, sous forme chiffrée, dans `deployment/env/` (un fichier par
environnement, du même nom). Ils sont déchiffrés au runtime par `deployment/entrypoint.sh`
(`sops exec-env`), à l'aide de la clé AGE privée fournie au conteneur via la variable
`SOPS_AGE_KEY` (`SECRET_KEY` reste accepté pour les anciens déploiements).

Le poste de développement utilise le même mécanisme : `deployment/env/local.env.enc.yaml`
contient le bloc `OIDC_*` du Keycloak du compose ainsi que
`BREVO_API_KEY` et `OVERRIDE_EMAIL_TO=dev@ipper.fr`, comme develop et les review apps : tous les
emails envoyés depuis une stack locale (dont le lien magique des worktrees) arrivent dans la boîte
dev@ipper.fr. `make setup-env` déchiffre **toutes** les clés du fichier dans `.env` (feature flags,
identifiants des API partenaires compris), sauf celles qu'il calcule lui-même (ports, `SECRET_KEY`,
`FRONT_DIR`) : ajouter une clé au fichier suffit, aucun script à modifier. Le fichier est créé par
un mainteneur avec `make bootstrap-env-local` (depuis les valeurs de develop), puis édité avec
`make edit-env-local`.

Les environnements ADEME utilisent une clé AGE par environnement ; les environnements FNCCR
partagent une même clé AGE (publiée dans UpSignOn).

Pour éditer ces fichiers, vous devez:
* avoir placé `sopskeys.txt` comme décrit dans [UpSignOn et la clé `sopskeys.txt`](#-upsignon-et-la-clé-sopskeystxt)
* installer sops et age (`brew install age sops` sur mac ; `make doctor` donne la commande sur Linux/WSL)
* utiliser `make edit-env-ademe-production` ou `make edit-env-develop` (ou similaire) pour éditer le fichier.

#### Worktrees : une stack par branche

`make worktree BRANCH=feat/is-123-x` crée un worktree git de `ipper-back` **et** de `ipper-front`
sur la même branche (comme les review apps), dans des dossiers frères (`../ipper-back-<slug>`,
`../ipper-front-<slug>`), avec un `.env` dédié : projet compose `ipper-<slug>` (conteneurs et
volumes isolés) et ports décalés (+10 par worktree : API 8010, front 4210, DB 5442, IdP 8190…).
La connexion passe par le Keycloak du compose (comptes `@example.org`, mot
de passe `ipper`), les redirect URIs ProConnect ne couvrant que le port 4200 ; le lien magique
(`MAGIC_LINK_ENABLED=true`) reste disponible.

```bash
make worktree BRANCH=feat/is-123-x        # crée les deux worktrees et le .env
cd ../ipper-back-feat-is-123-x && make up-build && make setup-db
make worktree-list                        # worktrees et ports
make worktree-remove BRANCH=feat/is-123-x DELETE_BRANCH=yes   # arrête la stack : conteneurs, volumes et images construites

# Depuis un worktree créé autrement (git worktree add, EnterWorktree de Claude Code) :
make worktree-env && make up-build && make setup-db
```



#### Lancer les tests

1ére façon

```bash
# Installer UV (si nécessaire)
curl -LsSf https://astral.sh/uv/install.sh | sh
# ou avec pip
pip install uv

# Installer les prérequis (y compris dev)
uv sync

# Lancer le backend
uv run uvicorn app.main:ipper --host 0.0.0.0 --port 8000 --reload

# Ajouter une bibliothèque avec UV
uv add <lib>

# Ajouter une bibliothèque de dev avec UV
uv add --dev <lib>
# Lancer le lint et le format avec cette commande
uv run ruff check --fix && uv run ruff format

#Exécuter les tests unitaires en mesurant la couverture
uv run pytest --cov .
```

2ème façon Utiliser le script start.sh

```shell
# Lancer le backend (en choissant l'environnement dans une liste)
./start.sh
# Lancer le backend (en spécifiant l'environnement depuis la ligne de commande) :
# par exemple pour lancer sur l'environnement de `dev` :
./start.sh dev
# ou encore :
./start.sh local

```

Pour vérifier si le format et le style sont corrects.

```shell
# Exécuter
uv run ruff format --check
uv run ruff check
```

Pour corriger le format et le style sont corrects.

```shell
# Exécuter
uv run ruff format
uv run ruff check --fix
```

### 🔐 Analyse de sécurité avec Bandit

Pour analyser les potentielles vulnérabilités dans le code Python du backend, nous utilisons [Bandit](https://bandit.readthedocs.io/en/latest/).
Lance l'analyse avec la commande suivante :

```bash
uv run bandit -r app
```

### Pourquoi Bandit ?

Bandit permet d'identifier les failles courantes dès le développement, telles que :

-   Mots de passe ou tokens codés en dur
-   Appels à des API externes sans `timeout`
-   Accès non sécurisé à des fichier
    ...

### 📋 Système d'Audit

Le système d'audit IPPER capture automatiquement trois niveaux de logs pour chaque requête HTTP :

```
┌─────────────────────────────────────────────────────────────┐
│                   REQUÊTE HTTP UTILISATEUR                   │
└──────────────────────┬──────────────────────────────────────┘
                       │
                       ↓
        ┌──────────────────────────────┐
        │  1️⃣ AUDIT HTTP               │  ← Middleware automatique
        │  (audit_http_log)            │     Capture TOUTES les requêtes
        │  - method, path, status      │
        │  - request/response body     │
        │  - duration, IP, user_agent  │
        └──────────────┬───────────────┘
                       │ request_id (UUID)
                       ↓
        ┌──────────────────────────────┐
        │  2️⃣ AUDIT ACTIVITY           │  ← Service layer manuel
        │  (audit_activity)            │     Logs MÉTIER (CRUD)
        │  - action: CREATE/UPDATE/... │
        │  - entity_type, entity_id    │
        │  - old_values, new_values    │
        │  - description (français)    │
        └──────────────┬───────────────┘
                       │ request_id (UUID)
                       ↓
        ┌──────────────────────────────┐
        │  3️⃣ AUDIT SQL                │  ← SQLAlchemy events automatique
        │  (audit_sql_log)             │     Logs TECHNIQUES
        │  - operation: SELECT/INSERT  │
        │  - table_name, statement     │
        │  - duration_ms, parameters   │
        └──────────────────────────────┘
```

**Suppressions** : chaque entrée `DELETE` de `audit_activity` porte dans `old_values` une copie de
l'objet supprimé (colonnes hors `id` / dates / géométries via `extract_values`, plus les liens
dénormalisés que la cascade SQL efface : distribution des PDL, identifiants RNB, compteurs de
données). `log_delete_audit` exige ce snapshot : il doit être construit **avant** le `DELETE`.

#### Pattern "Buffer-After-Commit" pour les logs SQL

Les logs SQL utilisent un pattern de buffer en 2 étapes basé sur l'architecture SQLAlchemy.

##### 🔍 Architecture SQLAlchemy en couches

```
┌────────────────────────────────────────────────────────────┐
│  Couche ORM (Haut niveau)                                  │
│  ─────────────────────────                                 │
│  Session, flush(), commit()                                │
│  ↓                                                          │
│  Événements: after_flush, after_commit, after_rollback     │
│  Paramètres: session, flush_context                        │
│  → Ont accès à: session_id ✅                              │
└────────────────────────────────────────────────────────────┘
                       ↓ traduit en SQL
┌────────────────────────────────────────────────────────────┐
│  Couche Engine/Connection (Bas niveau)                     │
│  ──────────────────────────────────                        │
│  Connection, cursor, execute()                             │
│  ↓                                                          │
│  Événements: before_cursor_execute, after_cursor_execute   │
│  Paramètres: conn, cursor, statement, parameters           │
│  → Ont accès à: conn_id ✅ (mais PAS session_id ❌)        │
└────────────────────────────────────────────────────────────┘
```

##### 🛡️ Protection anti-récursion vs 📦 Buffers

**Deux mécanismes distincts avec des rôles différents** :

1. **`EXCLUDED_TABLES`** → Protection contre la récursion infinie
   - Liste noire des tables qui ne doivent PAS être auditées
   - Contient `audit_sql_log`, `audit_http_log`, `audit_activity`
   - Quand on écrit dans `audit_sql_log` → early return → pas de nouveau log
   - **Rôle** : Éviter la boucle infinie

2. **Buffers (`_sql_buffer` + `_session_buffer`)** → Atomicité transactionnelle
   - Stockage temporaire des logs en RAM Python
   - Logs écrits SEULEMENT si la transaction métier réussit (commit)
   - Si rollback → buffer vidé sans écriture
   - **Rôles** :
     - ✅ Atomicité : Pas de logs pour transactions échouées
     - ✅ Performance : Bulk insert au lieu de N inserts
     - ✅ Cohérence : Logs groupés par transaction

##### 🔄 Cycle de vie complet

1. **after_cursor_execute** : Capture chaque requête SQL → stockage dans `_sql_buffer` (indexé par `conn_id`)
   - Filtre via `EXCLUDED_TABLES` pour éviter la récursion
2. **after_flush** : Transfert `_sql_buffer` → `_session_buffer` (indexé par `session_id`)
   - *Nécessaire car après commit, on n'a plus accès à la connexion (`conn_id`)*
3. **after_commit** : Persistence des logs via une **nouvelle session** séparée
   - ✅ Logs écrits SEULEMENT si la transaction métier réussit
   - ✅ Bulk insert (performance)
4. **after_rollback** : Nettoyage du buffer sans persistence
   - ✅ Pas de logs pour les transactions échouées

**Activation** : `AUDIT=true` dans `.env` (désactivé par défaut)

##### ⚠️ Limitation connue : ordre des SQL logs intra-transaction

Les logs SQL d'une même transaction sont persistés via `bulk_save_objects` dans une seule transaction d'audit. PostgreSQL assigne le même `created_at` (`now()` = `transaction_timestamp()`) à toutes les rows d'un même batch. Conséquence : l'ordre d'affichage des queries au sein d'une même transaction est **indéterminé** (ex: un DELETE + INSERT peut apparaître dans le désordre). Les transactions différentes ne sont pas affectées. Un fix possible serait d'ajouter un champ `executed_at` rempli côté Python au moment de la capture (`after_cursor_execute`).

### ALEMBIC ⚗

Alembic est un outil de migration de base de données pour Python, conçu pour fonctionner avec SQLAlchemy, permettant de gérer et d'appliquer les modifications des schémas tout en suivant l'évolution des modèles.

Si vous êtes sur Pgadmin :

-   Télécharger PostGreSQL
-   Lors de l'installation choisir tous les éléments par défaut, mais un mot de passe perso
-   Sur StackBuilder sélectionner Postgis
-   Sur Pgadmin créer une base de données `ipper_api`
-   Dans ipper_api/public > Query Tool entrez `CREATE EXTENSION postgis`

Ce projet utilise `Alembic` pour la gestion des migrations. Vous pourrez exécuter les commandes de base suivantes :
(click to expand)

<details>
<summary><b> Lister les migrations appliquées dans la base de données</b></summary>

```shell
uv run alembic current
```

</details>
<details>
<summary><b> Lister les migrations appliquées dans la base de données</b></summary>

```shell
uv run alembic stamp head
```

</details>

<details>
<summary><b>Check history</b></summary>

```shell
uv run alembic history
```

</details>

<details>
<summary><b>Ajouter une nouvelle migration (vide) manuellement</b></summary>

```shell
uv run alembic revision -m "migration message"
```

> Cela générera un script de migration comme celui-ci :

```python
"""migration message

Revision ID: 3487cab3febf
Revises:
Create Date: 2021-11-03 18:00:25.288281

"""

# revision identifiers, used by Alembic.
revision = '3487cab3febf'  # pragma: allowlist secret
down_revision = None
branch_labels = None

from alembic import op
import sqlalchemy as sa

def upgrade():
    pass

def downgrade():
    pass
```

</details>
<details>
<summary><b>Ajouter une nouvelle migration autogénérée</b></summary>

```shell
uv run alembic revision --autogenerate -m "migration message"  --rev="2025_02_03"
```

</details>
<details>
<summary><b>Pour appliquer les migrations :</b></summary>

```shell
uv run alembic upgrade head
```

</details>

### Backup et Restore de la db

| Commande            | Description                                   |
| ------------------- | --------------------------------------------- |
| `make backup-db`    | Créer un backup complet de la base de données |
| `make list-backups` | Lister tous les backups disponibles           |
| `make restore-db`   | Restore le dernier backup                     |

Le backup ne contient **pas** les données géographiques de référence
(`referentiel_rnb`, `referentiel_adresse`, `referentiel_adresse_bdnb`,
`referentiel_parcelle` : des dizaines de Go en production). Sur une base à jour
(`make setup-db`, ou `make restore-db` puis `make migrate-db`), charger
l'échantillon local — les parcelles, bâtiments et adresses que l'app référence,
plus le territoire des organismes publics les plus utilisés (leur `emprise`, ou
les communes de leurs sites quand elle n'est pas renseignée) — avec
`make referentiel-sample-dev`.

Un environnement sans aucune source — l'e2e — charge le jeu de données versionné
(`app/fixtures/referentiel/dataset.json` : les bâtiments, adresses et parcelles
que les tests e2e du front référencent par leurs clés) avec
`make referentiel-dataset-dev`. Sur une base vide,
`docker compose run --rm backend uv run python -m app.cli.load_e2e_data --force`
enchaîne les trois étapes de cet environnement en une commande : les fixtures de
l'application, les utilisateurs, puis ce jeu de données (les migrations restent à
part, `make migrate-db` avant).

Les autres environnements chargent l'échantillon construit sur des données
complètes :

```bash
# dans le conteneur backend, qui embarque le client PostgreSQL 18 : `pg_dump` et
# `pg_restore` doivent avoir la même majeure que le serveur, celui de l'hôte ne
# convient pas
#
# exporte les clés d'une base applicative, construit l'artefact depuis la source
# complète, puis le charge dans la base de cet environnement
# (sans --load-into/--load-into-app, la commande s'arrête à l'artefact)
docker compose exec backend uv run python -m app.cli.referentiel_sample refresh \
  --keys-from postgresql://…/develop \
  --source-url postgresql://…/referentiels \
  --output .local/referentiel-sample/sample.dump \
  --load-into-app --force
```

Le chargement remplace `public.referentiel_*` de sa cible : la commande nomme la
cible (`hôte/base`) et demande confirmation avant de commencer, `--force`
répondant oui à sa place (c'est ce que font les exemples de cette section et un
job scripté). Elle refuse par ailleurs un environnement qui sert le jeu
complet :
seuls `local`, `ci`, `develop`, `staging`, `e2e` et `review` tournent
sur un échantillon. L'artefact vit dans le conteneur, sous le chemin donné à
`--output` (relatif à `/code`), et `docker compose cp backend:/code/<chemin> .`
le récupère.

Les clés sont écrites dans `keys.json` à côté de l'artefact : `--keys keys.json`
reconstruit l'échantillon sans relire la base applicative, avec la géographie que
le fichier porte (les options de classement sont alors ignorées). La géographie se
choisit : `--rank-by ops` (défaut, les organismes publics qui portent le plus de
droits utilisateur), `--op 219400801` (une liste d'OP explicite, répétable),
`--no-op-emprise` (toujours passer par les communes d'un OP, jamais par son
`emprise` ou son `bbox`) et `--cap-mb` (le plafond de la géographie). Une base
sans aucun droit n'a nulle part où prendre la géographie : la commande le dit et
s'arrête, plutôt que de livrer un artefact réduit à la clôture.

Une autre approche remplace le classement : `--geojson-file region.geojson`
(ou `--geojson '{"type": …}'` en ligne) prend **tout ce que le polygone dessiné
couvre** — chaque parcelle, bâtiment et adresse à l'intérieur, en plus de la
clôture — et **ignore le plafond** : une région entière est prise telle quelle, en
`ST_Intersects` sur le polygone (jamais sur sa `bbox`, qui contiendrait les
départements voisins).

```bash
docker compose exec backend uv run python -m app.cli.referentiel_sample refresh \
  --keys-from postgresql://…/develop \
  --source-url postgresql://…/referentiels \
  --geojson-file region-ile-de-france.geojson \
  --output .local/referentiel-sample/idf.dump \
  --load-into-app --force
```

Le polygone est écrit dans `keys.json`, donc `--keys` reproduit la géographie
sans le fichier (un filtre avec `--keys` est refusé : le jeu de clés porte déjà
sa géographie) ; `coverage.json` publie `rank_by: geojson`, `cap_bytes: null` et
le polygone pris. Un export en plusieurs morceaux (les départements d'une
région, une île) est accepté et **dissous** en une seule aire — des polygones qui
se touchent formeraient un `MultiPolygon` invalide. Un GeoJSON non polygonal,
invalide (anneau auto-sécant) ou projeté (Lambert-93, en mètres) est refusé au
départ, avec le nom du fichier, un polygone qui ne couvre aucune ligne aussi
(c'est le symptôme d'une latitude et d'une longitude interverties), et
`--cap-mb` avec un filtre est une erreur : les deux approches ne se mélangent
pas.

### 📊 Récapitulatif de l'export

| Organisme                       | Sites  | Bâtiments | Zones   | Surfaces |
| ------------------------------- | ------ | --------- | ------- | -------- |
| **VINCENNES**                   | 29     | 55        | 55      | 55       |
| **CA PARIS VALLEE DE LA MARNE** | 19     | 32        | 32      | 31       |
| **CA COMMUNAUTE PARIS SACLAY**  | 7      | 36        | 36      | 36       |
| **CA VAL PARISIS**              | 7      | 8         | 8       | 8        |
| **TOTAL**                       | **62** | **131**   | **131** | **130**  |

### APM

Pour surveiller et tester la performance de l'application, une intégration Opentelemetry
et une instance de grafana peuvent être activés.

Cette intégration est désactivée par défaut, le container Grafana demande ~1Go de RAM pour fonctionner. Pour
l'activer, ajouter dans .env:

```shell
COMPOSE_FILE=docker-compose.yml:docker-compose.otel.yml
OTEL_ENABLE=true
```

# Workflow git

Nous utilisons le principe des workflow git flow propager par [Vincent Driessen](https://nvie.com/posts/a-successful-git-branching-model/).

Pour se familiariser avec le process, relire :
https://www.atlassian.com/git/tutorials/comparing-workflows/gitflow-workflow

Pour chaque nouvelle fonctionalité on crée depuis la branche `develop` une branche avec comme prefix `feature/`
Une fois le dévelopement fait, on fait une pull request dans la branche `develop`

Les hotfix suivent le même principe avec le préfixe `hotfix/` et démarrent de la branche `main`. Ils seront mergés dans `main` et dans `develop`

[!IMPORTANT]

> Attention à bien récupérer les branches _main_ et/ou _develop_ avant de créer de nouvelles branches.

📘 **Pour plus de détails sur le workflow Git, les conventions de branches et le processus de pull request, consultez [CONTRIBUTING.md](CONTRIBUTING.md)**

## Versionning :

1er chiffre : release majeure (1 par an environ)
2ème chiffre : release intermédiaire (1 par sprint)
3ème chiffre : hotfix

## Environnement de développement

Visual Studio Code
Pensez à télécharger les extensions :

-   Black Formatter
-   autoDocstring
-   indent-rainbow
-   Python Indent (vsc-python-indent)
-   Pylance
-   Pyling

## Conventions de nommage des branches

📘 **Documentation complète disponible dans [CONTRIBUTING.md](CONTRIBUTING.md#-3-conventions-de-branches)**

Toutes les branches doivent respecter la convention suivante :
`<prefixe>/<ticket>_<description>`

### Format

-   **`<prefixe>`** : type de la branche parmi :
    -   `feat` : pour une nouvelle fonctionnalité ou une story classique.
    -   `fix` : pour la correction d'un bug non critique (destiné à être mergé sur la branche `develop`).
    -   `hotfix` : pour la correction d'un bug critique nécessitant un merge immédiat sur la branche `main`.

-   **`<ticket>`** : numéro du ticket Jira (ex: `is-123`)
-   **`<description>`** : brève description en kebab-case

### Exemples

```bash
# ✅ BON
feat/is-123-add-filters-pdl
fix/is-456-correction-calcul-kwh
hotfix/is-789-fix-auth-crash

# ❌ MAUVAIS
feature/add_filters              # Pas le bon format
feat/is-123/pdl-filters          # Pas d'arbo poussée
feat/123                         # Pas de description
```

## 🚀✨ Conventions pour les commit

📘 **Documentation complète disponible dans [CONTRIBUTING.md](CONTRIBUTING.md#-4-conventions-de-commits)**

**IMPORTANT**: Tous les messages de commit doivent suivre la spécification [Conventional Commits](https://www.conventionalcommits.org/).
Cette politique est forcée par le hook `commit-msg`.

Format: `<type>(<scope>): <description>`

**Types courants**:

-   `feat`: Nouvelle fonctionnalité
-   `fix`: Bug fix
-   `docs`: Documentation
-   `style`: Style (formatage, espaces, etc.)
-   `refactor`: Refactoring de code
-   `perf`: Amélioration des performances
-   `test`: Ajout ou correction de tests
-   `build`: Système de build ou dépendances
-   `ci`: CI/CD
-   `chore`: Maintenance

**Exemples**:

```bash
feat(auth): add ProConnect OAuth integration
fix(db): resolve migration issue with PostGIS
docs(readme): update installation instructions
chore(deps): upgrade FastAPI to 0.115.13
```

Le hook `commit-msg` vérifiera automatiquement la conformité des messages de commit.

Pour plus de détails sur les scopes, le format détaillé et les bonnes pratiques, consultez [CONTRIBUTING.md](CONTRIBUTING.md#-4-conventions-de-commits).
