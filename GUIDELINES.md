# 📘 IPPER - Guide des Conventions de Code

> **Stack** : FastAPI + SQLAlchemy + PostgreSQL/PostGIS + Pydantic

Ce document définit les conventions de nommage et les bonnes pratiques à suivre pour le projet IPPER. L'objectif est d'assurer la cohérence, la lisibilité et la maintenabilité du code.

---

## 📑 Table des Matières

1. [Structure du Projet](#-1-structure-du-projet)
2. [Conventions de Nommage Python](#-2-conventions-de-nommage-python)
3. [Base de Données](#-3-base-de-donnees)
4. [API REST (Routes)](#-4-api-rest-routes)
5. [Schemas Pydantic](#-5-schemas-pydantic)
6. [Enums et Constantes](#-6-enums-et-constantes)
7. [Données Géographiques](#-7-donnees-geographiques)
8. [Services et Logique Métier](#-8-services-et-logique-métier)
9. [Dependencies FastAPI](#-9-dependencies-fastapi)
10. [Migrations Alembic](#-10-migrations-alembic)
11. [Tests](#-11-tests)
12. [Hooks Prek (Vérifications Automatiques)](#-12-hooks-prek-verifications-automatiques)
13. [Ressources](#-ressources)
14. [Récapitulatif](#-récapitulatif-des-conventions-et-règles-ipper)

---

## 📁 1. Structure du Projet

IPPER utilise une **architecture par couche** (Layer architecture), inspirée par la documentation FastAPI (https://fastapi.tiangolo.com/tutorial/bigger-applications/#check-the-automatic-api-docs).

### Structure Recommandée

Dans les grandes lignes :

```
deployment/
app/
├── constants/      # Quoi (valeurs)
├── enums/          # Quoi (types)
├── exceptions/     # Quoi (erreurs)
├── models/         # Quoi (données)
├── schemas/        # Quoi (validation)
├── services/       # Comment (logique)
├── controllers/    # Où (API)
└── core/           # Config technique
tests/
scripts/
```

Dans le détail :

```
ipper/
├── deployment/                 # Fichiers de déploiements
│   └── docker-compose.yml
├── app/
│   ├── __init__.py
│   ├── main.py                 # Point d'entrée FastAPI
│   ├── api.py                  # Factory de l'application
│   │
│   ├── core/                   # Configuration globale
│   │   ├── __init__.py
│   │   ├── settings.py         # Pydantic Settings
│   │   ├── constants/          # Constantes globales (technique, infra, framework)
│   │   │   ├── __init__.py
│   │   │   ├── app.py          # APP_NAME, APP_DESCRIPTION
│   │   │   ├── geo.py          # SRID, EPSG
│   │   │   ├── patterns.py     # Regex validation
│   │   │   └── http.py         # Media types
│   │   └── config/             # Modules de configuration
│   │       ├── __init__.py
│   │       ├── logging.py
│   │       ├── logging.conf    # Fichier conf à côté du module
│   │       ├── cors.py
│   │       ├── otel.py
│   │       └── sentry.py
│   │
│   ├── db/                     # Configuration base de données
│   │   ├── __init__.py
│   │   ├── local/              # Conf, seed pour le dev local
│   │   │   ├── backups/        # Sauvegardes de seed pour le dev local (.backup)
│   │   ├── fixtures/       # Scripts et Jeux de données pour le dev local (.yml)
│   │   │   ├── users.yaml
│   │   │   │   └── load-users.sh
│   │   │   └── postgis.conf
│   │   ├── migrations/         # Migrations (alembic)
│   │   │   ├── env.py
│   │   │   └── versions/
│   │   ├── database.py         # Session, engine
│   │   └── base.py             # DeclarativeBase avec naming convention
│   │
│   ├── exceptions/             # Exceptions métier (un module par domaine, miroir de services/)
│   │   ├── __init__.py         # Vide : imports explicites `from app.exceptions.<domaine> import X`
│   │   ├── base.py             # BaseError (name, message, status_code) — aucun import de `app`
│   │   ├── handler.py          # base_error_handler, enregistré par api.py, partner_api.py et mcp/toolbox.py
│   │   ├── site.py             # SiteNotFoundError, SiteDeletionPDLConflictError... (hérite de BaseError)
│   │   ├── pdl.py              # PDLNotFoundError, PDLIdentifierAlreadyExistsError...
│   │   ├── authorization.py    # InsufficientPermissionsError... (permissions ; auth.py = login ProConnect/JWT)
│   │   └── validation.py       # Exceptions Pydantic héritant de ValueError (422 via FastAPI)
│   │
│   ├── enums/                  # Enums
│   │   ├── __init__.py
│   │   ├── vehicule/
│   │   │   ├── categorie.py
│   │   │   └── energie.py
│   │   ├── pdl/
│   │   │   ├── storage_unit.py # By default it is type (energie_type), add suffix if not a type
│   │   │   └── energie.py
│   │   └── ...
│   │
│   ├── models/                 # Models SQLAlchemy (globaux)
│   │   ├── __init__.py
│   │   ├── base.py             # Mixins (TimestampMixin, etc.)
│   │   └── ...
│   │
│   ├── controllers/            # API Layer
│   │   ├── __init__.py
│   │   ├── controller.py       # Router principal
│   │   ├── v1/                 # V1
│   │   │   └── routes/         # Endpoints par domaine
│   │   │       ├── __init__.py
│   │   │       ├── user.py
│   │   │       ├── site.py
│   │   │       └── batiment.py
│   │   └── dependencies/       # Dependencies partagées
│   │       ├── __init__.py
│   │       └── auth.py
│   │
│   ├── services/               # Logique métier
│   │   ├── __init__.py
│   │   ├── user.py
│   │   ├── site.py
│   │   └── batiment.py
│   │
│   ├── schemas/                # Pydantic models
│   │   ├── __init__.py
│   │   ├── base.py             # APIModel de base
│   │   ├── user.py
│   │   ├── site.py
│   │   └── batiment.py
│   │
│   ├── resources/              # Ressources (mails, png ...)
│   │   └── templates/          # Templates
│   │   │   ├── __init__.py
│   │   │   ├── email_invitation.html.j2
│   │   │   └── email_invitation.txt.j2
│   │   └── __init__.py
│   │
│   ├── utils/                  # Utilitaires
│   │   ├── __init__.py
│   │   └── ...
│   │
│   └── middlewares/            # Middlewares custom
│       └── __init__.py
│
├── tests/
│   ├── __init__.py
│   ├── conftest.py
│   ├── unit/
│   │   └── services/
│   ├── integration/
│   │   └── controllers/
│   └── factory/                # Factories pour tests
│
├── scripts/                    # Scripts utilitaires
│   ├── init_project.sh
│   ├── ...
│   └── hooks/                  # Prek custom hooks
├── .env.example
├── .dockerignore
├── .gitattributes
├── .gitignore
├── docker-compose.yml
├── docker-compose.override.yml # Automatiquement chargé en local
├── Makefile
├── README.md
├── GUIDELINES.md
└── pyproject.toml
```

### Règles de Structure

| Règle                             | Description                                    |
| --------------------------------- | ---------------------------------------------- |
| Un fichier par domaine            | `user.py`, `site.py`, pas `users_and_sites.py` |
| Imports explicites                | `from app.services import user_service`        |
| Pas de logique dans `__init__.py` | Uniquement des exports                         |

---

## 🐍 2. Conventions de Nommage Python

Basé sur [PEP 8](https://peps.python.org/pep-0008/).

### Tableau Récapitulatif

| Élément                    | Convention         | Exemple                       |
| -------------------------- | ------------------ | ----------------------------- |
| **Module/Package**         | `snake_case`       | `user_service.py`, `auth/`    |
| **Classe**                 | `PascalCase`       | `UserService`, `SiteResponse` |
| **Fonction/Méthode**       | `snake_case`       | `get_user_by_id()`            |
| **Variable**               | `snake_case`       | `user_count`, `is_active`     |
| **Constante**              | `UPPER_SNAKE_CASE` | `MAX_RETRIES`, `API_VERSION`  |
| **Variable privée**        | `_snake_case`      | `_internal_cache`             |
| **Variable "très privée"** | `__snake_case`     | `__secret_key`                |

### Exemples

```python
# ✅ BON
class UserService:
    MAX_LOGIN_ATTEMPTS = 5

    def __init__(self, db_session: AsyncSession):
        self._db = db_session

    async def get_user_by_email(self, email: str) -> User | None: ...


# ❌ MAUVAIS
class userService:  # Pas PascalCase
    maxLoginAttempts = 5  # Pas UPPER_SNAKE_CASE

    def GetUserByEmail(self, Email):  # Pas snake_case
        ...
```

### Nommage des Fichiers

```
# ✅ BON
user_service.py
site_inventaire.py
pdl_electricite.py

# ❌ MAUVAIS
UserService.py      # Pas de PascalCase pour les fichiers
users_services.py   # Pas de pluriel
user-service.py     # Pas de tirets
```

---

## 🗄️ 3. Base de Données

### Tables

| Règle              | Convention     | Exemple                             |
| ------------------ | -------------- | ----------------------------------- |
| Casse              | `snake_case`   | `site_inventaire`                   |
| Nombre             | **Singulier**  | `batiment`, pas `batiments`         |
| Préfixe si réservé | `app_`         | `app_user` (car `user` est réservé) |
| Groupement         | Préfixe commun | `pdl_electricite`, `pdl_gaz`        |

> ⚠️ **Mots réservés PostgreSQL** : `user`, `order`, `group`, `table`, `index`, etc.
> Solution : Préfixer avec `app_` ou le nom du domaine.

> ⚠️ **Exception** : La table `users` existe actuellement sans préfixe `app_`.
> Bien que `user` soit un mot réservé PostgreSQL, renommer la table en `app_user` nécessiterait
> un refactoring majeur (migrations DB, code backend, intégrations).
> Cette exception est documentée mais devrait être évitée pour les nouvelles tables.

```python
# ✅ BON
class User(Base):
    __tablename__ = "app_user"  # Préfixé car "user" est réservé


class SiteInventaire(Base):
    __tablename__ = "site_inventaire"  # Singulier, snake_case


class PDLElectricite(Base):
    __tablename__ = "pdl_electricite"  # Groupé par préfixe pdl_


# ⚠️ EXCEPTION (ne pas reproduire pour nouvelles tables)
class User(Base):
    __tablename__ = "users"  # Exception : refactoring trop coûteux


# ❌ MAUVAIS
class User(Base):
    __tablename__ = "user"  # Mot réservé PostgreSQL sans préfixe !
    __tablename__ = "Users"  # Pluriel + PascalCase
```

### Colonnes

| Règle       | Convention                   | Exemple                              |
| ----------- | ---------------------------- | ------------------------------------ |
| Casse       | `snake_case`                 | `first_name`, `created_at`           |
| Foreign Key | `{table}_id`                 | `site_id`, `batiment_id`             |
| Boolean     | `is_`, `has_`, `est_`, `a_`  | `is_active`, `has_mandat`, `est_verifie`, `a_mandat` |
| Datetime    | Suffixe `_at`                | `created_at`, `updated_at`           |
| Date        | Suffixe `_date` ou préfixe `date_` | `birth_date`, `start_date`, `date_debut`, `date_fin` |

Il est toléré d'utiliser des noms de colonne en français pour s'approcher au mieux des termes employés par l'équipe produit (batiment plutôt que building, emprise plutôt que shape, ect...).

```python
class Batiment(Base):
    __tablename__ = "batiment"

    # ✅ BON
    id = Column(UUID, primary_key=True, default=uuid.uuid4)
    site_id = Column(UUID, ForeignKey("site_inventaire.id"))  # FK explicite
    nom = Column(String(255), nullable=False)
    surface_utile = Column(Float)
    is_active = Column(Boolean, default=True)  # Anglais: is_, has_
    est_verifie = Column(Boolean, default=False)  # Franglais: est_, a_
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
```

### Commentaires

**Obligatoire** : chaque table et chaque colonne porte un commentaire PostgreSQL (`COMMENT ON`). C'est la
documentation du schéma pour les équipes data, qui lisent la base (DBeaver…) sans accès au dépôt. Le
hook `ipper-check-db-comments` (`scripts/hooks/check_db_comment.py`) bloque tout modèle sans
commentaire, aucun existant n'est toléré.

- **Où** : `comment="…"` sur la colonne, clé `"comment"` dans `__table_args__` pour la table (dict :
  ajouter la clé ; tuple : ajouter un dict final `{"comment": …}`). `make revise-db` génère la
  migration, Alembic compare les commentaires.
- **Langue** : en **français**, exception assumée à la règle « commentaires de code en anglais » : le
  lecteur est l'équipe data, pas le développeur.
- **Contenu** (une ou deux phrases) : sens métier, unité (m², kWh, €…), source (saisie, import, API,
  calcul), sens de `NULL` et des booléens. Préfixe « Calculé. » pour une valeur dérivée, suffixe
  « Technique. » pour une colonne à ignorer en analyse. Clé étrangère : nommer la cible
  (`Site concerné (site.id).`).
- **Valeurs d'un VARCHAR-enum** : construire la liste depuis l'enum Python, jamais en dur, pour
  qu'un ajout de valeur apparaisse dans `alembic check` :

```python
usage_principal = Column(
    String(50),
    nullable=True,
    comment=f"Usage principal du site. Valeurs : {', '.join(UsageBatimentEnum)}.",
)
```

- Les tables tierces (`procrastinate_*`, `spatial_ref_sys`) ne sont pas commentées : elles ne sont pas
  dans nos modèles.

### Naming Convention pour Contraintes

**Obligatoire** pour que Alembic puisse gérer les migrations correctement.

```python
# app/db/base.py
from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "%(table_name)s_%(column_0_name)s_key",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=convention)
```

Résultat des contraintes générées :

```sql
-- Primary Key
CONSTRAINT batiment_pkey PRIMARY KEY (id)

-- Foreign Key
CONSTRAINT batiment_site_id_fkey FOREIGN KEY (site_id) REFERENCES site_inventaire(id)

-- Unique
CONSTRAINT app_user_email_key UNIQUE (email)

-- Index
CREATE INDEX ix_batiment_nom ON batiment(nom)
```

### Indexes

```python
class Batiment(Base):
    __tablename__ = "batiment"
    __table_args__ = (
        Index("ix_batiment_site_id", "site_id"),
        Index("ix_batiment_nom_search", "nom", postgresql_using="gin"),
    )
```

### Index spatiaux (GiST)

Les colonnes `Geometry` portent exactement **un** index GiST, nommé selon la convention GeoAlchemy2 `idx_{table}_{colonne}` (`idx_site_emprise`, `idx_pdl_position`). GeoAlchemy2 le déclare lui-même dans les métadonnées : ne pas ajouter d'`Index(...)` manuel dans `__table_args__`.

Ces index sont **hors autogenerate** (`include_object`, dans `app/db/alembic_filters.py`, ignore les `idx_*` des tables à géométrie **sauf** ceux de type GIN — en pratique le GiST de chaque colonne géométrique). Pour une **nouvelle colonne** géométrique d'une table existante, la migration crée l'index en SQL explicite (`CREATE INDEX IF NOT EXISTS idx_{table}_{colonne} …`) et la migration `canonical_gist_indexes_on_spatial_columns` garantit le nom canonique et supprime les doublons hérités : l'ajouter à sa liste `SPATIAL_COLUMNS` ou reprendre son helper. Pour une **nouvelle table**, l'index GiST est créé avec la table par GeoAlchemy2 (`op.create_table`), sous le nom canonique : ne rien ajouter à `SPATIAL_COLUMNS`.

### Tables de référence géographiques (`referentiel_*`)

`referentiel_rnb`, `referentiel_adresse`, `referentiel_adresse_bdnb` et `referentiel_parcelle` contiennent une copie des données de référence (RNB, BAN, BDNB, cadastre) dans la base principale. `referentiel_adresse_bdnb` est une **source** : elle n'est pas lue par l'application, mais fusionnée avec la BAN pour produire `referentiel_adresse`. Elles suivent les conventions ci-dessus mais obéissent à cinq règles propres, portées par leur base déclarative `ReferentielBase` (`app/db/base.py`) :

| Règle | Détail |
| --- | --- |
| Métadonnées séparées | Ni `Base` ni ses mixins : **aucun `created_at`/`updated_at`**, aucun défaut applicatif. Alembic compare les deux métadonnées (`target_metadata = [Base.metadata, ReferentielBase.metadata]`), le hook MCD et le diagramme ER lisent les deux |
| Pas de clé étrangère | Les tables applicatives gardent la référence en `String` (`site_parcelle.reference_cadastrale`, `batiment_rnb.rnb_id`) : le jeu de données est remplacé en bloc, une FK vers une table de référence ne tiendrait pas |
| Noms canoniques | `referentiel_{table}_pkey`, `idx_referentiel_{table}_{colonne}` — y compris l'index **GIN** de `referentiel_rnb.cle_interop_ban`, déclaré par le modèle, créé par la migration, et **comparé** par `alembic check` (les `idx_*` des tables à géométrie n'échappent à autogenerate que s'ils ne sont pas GIN) |
| Chargement en masse hors application | Le jeu complet est restauré en bloc, hors application (`pg_restore` dans un schéma fantôme, puis promotion vers `public`) : l'app ne le recharge jamais elle-même, elle n'écrit que les événements de l'équipe data, ligne à ligne. Seule exception : `referentiel_adresse_bdnb`, source publique que l'application recharge elle-même depuis l'archive BDNB (`python -m app.cli.referentiel_adresse load-bdnb`), par schéma fantôme et échange atomique comme `referentiel_sample`. Un environnement sur échantillon se recharge par `docker compose exec backend uv run python -m app.cli.referentiel_sample refresh` (le client PostgreSQL de l'hôte n'a pas forcément la majeure du serveur) ; la commande refuse un environnement qui sert le jeu complet |
| Lecture par SQL | `app/services/referentiel.py` est la façade publique, dont l'ensemble de fonctions ne change pas : les requêtes SQL vivent dans `app/services/referentiel_repository.py`. Les consommateurs passent leur `AsyncSession` en argument nommé `session` ; les erreurs d'infrastructure deviennent `ReferentielUnavailableError` (**503**), les sémantiques de données (400/404/422) sont distinctes et ne bougent pas |
| Écriture ligne à ligne | L'applicateur des `data_diff` externes (`app/services/data_diff/external.py`) applique les événements de l'équipe data aux mêmes tables, en SQL (`app/services/referentiel_write_repository.py`) et dans la transaction de ses marques de statut : un lot est appliqué entièrement ou pas du tout |

Modèle : `app/models/referentiel/`. Une nouvelle colonne se fait par migration **et** se répercute dans `docs/mcd_cible_v1.md` (le hook `ipper-check-mcd-sync` compare les deux).

---

## 🌐 4. API REST (Routes)

Basé sur les conventions REST standard et l'approche **Flat Design** (aussi appelée "Shallow Nesting" à l'inverse du "Nested Design").

### Philosophie : Flat Design

IPPER adopte l'approche **Flat Design** recommandée par Microsoft, Django REST Framework et Google AIP :

> "Generally we recommend a flat style for API representations where possible" — Django REST Framework
>
> "Try to keep URIs relatively simple. Once an application has a reference to a resource, it should be possible to use this reference to find items related to that resource." — Microsoft REST API Guidelines

**Principe** : Un ID globalement unique suffit pour identifier une ressource. Le nesting dans l'URL est redondant.

### URL Endpoints

| Règle                | Convention                            | Exemple                       |
| -------------------- | ------------------------------------- | ----------------------------- |
| Casse                | **kebab-case** (dash, list, spinal)   | `/sites-inventaire`           |
| Nombre               | **Pluriel**                           | `/users`, `/batiments`, `/pdls` |
| Singletons           | Singulier toléré, liste fermée        | `/health`, `/config`, `/auth`, `/admin` |
| Trailing slash       | **Sans**                              | `/users` pas `/users/`        |
| Identifiants         | **UUID**                              | `/users/{user_id}`            |
| Pas de verbes        | Utiliser HTTP methods                 | `GET /users`, pas `/getUsers` |
| Flat Design, Filtres | Query params pour filtrer (camelCase) | `/sites?opId={uuid}`          |
| Versioning           | Préfixe `/api/v1`                     | `/api/v1/users`               |
| Versioning (API partenaire) | Préfixe `/api/partner/v1`, règle additive (voir ci-dessous) | `/api/partner/v1/sites` |

**API partenaire** : le contrat de `/api/partner/v1` est public et consommé par des outils que l'équipe ne connaît pas. Sa règle, écrite dans le paragraphe « Versionnement » du Swagger partenaire (`app/partner_api.py`) : en v1 on peut ajouter (route, champ de réponse, paramètre optionnel, droit, valeur d'énumération), jamais supprimer, renommer, changer un type ou rendre un paramètre obligatoire ; une rupture ouvre `/api/partner/v2/`. La version du contrat (`PARTNER_API_VERSION`, `1.x.y`) et son journal (`PARTNER_API_CHANGELOG`) vivent dans ce module ; le contrat généré est versionné dans `docs/api/partner-openapi-v1.json` et gardé par le hook `ipper-check-partner-openapi-sync` et le job CI `partner-api-contract` (voir §12). Les operationId dérivent de la méthode et du chemin, pas du nom de la fonction Python.

#### Ressources composées (Franglais)

Pour les routes avec plusieurs mots (kebab-case), IPPER accepte **3 formes** selon le contexte sémantique :

| Forme                | Exemple                      | Usage                                        |
| -------------------- | ---------------------------- | -------------------------------------------- |
| **Singulier-Pluriel** | `/user-roles`               | Style REST anglais (ressource "user-role")   |
| **Pluriel-Singulier** | `/roles-utilisateur`        | Style français (rôles d'utilisateur)         |
|                      | `/consommations-pdl`         | Consommations DE pdl                         |
|                      | `/livraisons-vehicule`       | Livraisons DE véhicule                       |
| **Pluriel-Pluriel**   | `/users-roles`              | Table de jointure n-n                        |
| ❌ **Singulier-Singulier** | `/user-role`          | **Interdit** (pas une collection)            |

**Règle** : Au moins **un mot doit être au pluriel** dans une ressource composée.

**Rationale** : Le mix franglais crée de l'ambiguïté. Ces 3 formes permettent de couvrir :
- Relations 1-n, n-1, n-n
- Style REST anglais vs possessif français
- Cohérence avec les acronymes (PDL, RNB, etc.)

### Endpoints CRUD standard (rappel)

| Action         | Méthode  | URL                | Description                                    |
| -------------- | -------- | ------------------ | ---------------------------------------------- |
| Liste          | `GET`    | `/resources`       | Retourne `ListResponse` ou `PaginatedResponse` |
| Détail         | `GET`    | `/resources/{id}`  | Retourne la ressource                          |
| Création       | `POST`   | `/resources`       | Crée une ressource                             |
| Création batch | `POST`   | `/resources/batch` | Crée plusieurs ressources                      |
| Remplacement   | `PUT`    | `/resources/{id}`  | Remplace entièrement (tous champs requis)      |
| Modification   | `PATCH`  | `/resources/{id}`  | Modifie partiellement                          |
| Suppression    | `DELETE` | `/resources/{id}`  | Supprime la ressource                          |

### Transformation snake_case ↔ camelCase

| Contexte         | Convention         | Exemple                    |
| ---------------- | ------------------ | -------------------------- |
| Code Python      | snake_case         | `first_name`, `created_at` |
| JSON API         | camelCase          | `firstName`, `createdAt`   |
| Query params     | camelCase          | `?pageSize=20&opId=...`    |
| Exemples Swagger | camelCase (manuel) | `{"firstName": "..."}`     |

```python
# ⚠️ Les exemples dans json_schema_extra : camelCase manuel obligatoire
model_config = ConfigDict(
    json_schema_extra={"examples": [{"firstName": "Jean", "createdAt": "2025-..."}]}
)
```

**Règles alias et query params :**

-   **Pas d'alias custom** dans `Field()` : `alias_generator=to_camel` (hérité d'`APIModel`) gère la convention camelCase automatiquement. Les alias explicites (`alias="opId"`) sont redondants et interdits par le hook `check_schema_convention`.
-   **Query params** : utiliser `Annotated[Schema, Query()]` (pas `Depends()`) pour les schemas de query params. `Query()` avec `populate_by_name=True` accepte les deux formats (camelCase et snake_case). `Depends()` seul n'accepte que camelCase.

```python
# ✅ Correct : Query() pour les query params
params: Annotated[SiteListParams, Query()],

# ❌ Incorrect : Depends() seul (n'accepte que camelCase)
params: Annotated[SiteListParams, Depends()],

# ❌ Incorrect : alias custom redondant
op_id: str = Field(..., alias="opId")  # to_camel fait déjà ça
```

### Documentation Swagger obligatoire

Chaque endpoint doit inclure :

-   [ ] `summary` : Description courte
-   [ ] `response_model` : Schema de réponse typé
-   [ ] Codes d'erreur documentés (400, 404, 422...)
-   [ ] Des exemples de réponses en format camelCase
-   [ ] Des exemples de requêtes : Templates pour POST/PATCH/PUT via `openapi_examples` pour les cas complexes

```python
@router.post(
    "",
    response_model=PDLResponse,  # Schema de réponse typé
    status_code=status.HTTP_201_CREATED,  # Code HTTP explicite
    summary="Create a PDL",  # Description courte
    responses={  # Code d'erreur
        404: {"description": "Site not found"},
        409: {"description": "PDL already exists"},
    },
)
async def create_pdl(data: PDLCreate): ...
```

```python
class PDLCreate(APIModel):
    op_id: UUID
    energy_type: EnergyType

    model_config = ConfigDict(  # Exemple de réponse
        json_schema_extra={
            "example": {
                "opId": "550e8400-e29b-41d4-a716-446655440000",  # camelCase !
                "energyType": "electricity",
            }
        }
    )
```

Pour les endpoints avec plusieurs variantes d'input, openapi_examples permet d'avoir un dropdown pour chaque use_case :

```python
@router.post("/batch")
async def create_pdls_batch(
    data: Annotated[
        PDLBatchCreate,
        Body(
            openapi_examples={  # Exemple de requête via dropdown
                "single": {
                    "summary": "Création unitaire",
                    "value": {"items": [{"opId": "...", "energyType": "electricity"}]},
                },
                "multiple": {
                    "summary": "Création multiple",
                    "value": {"items": [{"opId": "..."}, {"opId": "..."}]},
                },
            }
        ),
    ],
): ...
```

#### Résumé sur les exemples

| Situation           | Où mettre les exemples                      |
| ------------------- | ------------------------------------------- |
| Cas standard        | `json_schema_extra` dans le schema Pydantic |
| Variantes multiples | `Body(openapi_examples=...)` sur la route   |

#### Structure des exemples de requêtes via openapi_examples, pas openapi_extra

Lire la documentation officielle : https://fastapi.tiangolo.com/tutorial/schema-extra-example/#using-the-openapi-examples-parameter

```python
# ✅ Propre : openapi_examples dans Body()
@router.post("")
async def create_pdl(
    data: Annotated[
        PDLCreate,
        Body(
            openapi_examples={
                "electricite": {
                    "summary": "PDL Électricité",
                    "value": {"energyType": "electricity"},
                },
                "gaz": {"summary": "PDL Gaz", "value": {"energyType": "natural_gas"}},
            }
        ),
    ],
): ...


# ❌ Verbeux : openapi_extra sur le décorateur
@router.post(
    "",
    openapi_extra={
        "requestBody": {"content": {"application/json": {"examples": {...}}}}
    },
)
async def create_pdl(data: PDLCreate): ...
```

#### ⚠️ Points d'attention

| Piège                        | Solution                                       |
| ---------------------------- | ---------------------------------------------- |
| snake_case dans les exemples | ❌ `"type_saisie"` → ✅ `"typeSaisie"`         |
| Exemple unique               | Fournir 2-3 cas d'usage représentatifs         |
| Valeurs irréalistes          | Utiliser des données métier plausibles         |
| Exemples obsolètes           | Maintenir à jour lors des évolutions du schema |

### Nommage des Fonctions Controller

| Action         | Pattern                     | Exemple                 |
| -------------- | --------------------------- | ----------------------- |
| Liste                  | `list_{resources}`    | `list_users()`         |
| Sous-collection (GET)  | `list_{resources}`    | `list_site_adresses()` |
| Détail                 | `get_{resource}`      | `get_user()`           |
| Création               | `create_{resource}`   | `create_user()`        |
| Update complet (PUT)   | `replace_{resource}`  | `replace_user()`       |
| Update partiel (PATCH) | `update_{resource}`   | `update_user()`        |
| Suppression            | `delete_{resource}`   | `delete_user()`        |

Une **sous-collection** est une route GET avec un path param suivi d'un nom simple au pluriel
(`/{site_id}/adresses`) : elle retourne une liste et se nomme `list_`. Un segment composé
(`/{pdl_id}/fetch-consommations`) reste une action ou un état, nommé `get_`.

#### ⚠️ Exception : Verbes Métier Explicites

Les conventions ci-dessus sont des **patterns par défaut**. Cependant, si un **verbe métier** est plus explicite et précis que le pattern générique, il est **préférable** de l'utiliser.

**Exemples de verbes métier valides** :

| Verbe Métier     | ✅ Préféré                  | ❌ Pattern générique       | Rationale                                      |
| ---------------- | -------------------------- | ------------------------- | ---------------------------------------------- |
| **Invitation**   | `invite_user()`            | `create_invite_user()`    | "Inviter" ≠ "créer" (workflow différent)       |
| **Authentification** | `login()`, `logout()`  | `create_login()`          | Verbes métier clairs et universels              |
| **Rafraîchissement** | `refresh_tokens()`     | `create_refresh_tokens()` | Verbe métier explicite pour le domaine auth     |
| **Export**       | `export_sites_xlsx()`      | `list_export_sites_xlsx()`| Action d'export, pas une liste standard        |
| **Batch**        | `batch_attach_user_to_ops()` | `create_batch_attach_user_to_ops()` | "Attacher en batch" plus clair |
| **Import**       | `import_sites()`           | `create_import_sites()`   | Symétrique de l'export                        |
| **Vérification** | `verifier_site()`, `verify_distributor()`, `check_health()` | `create_verifier_site()` | Workflow métier, validation externe, probe |

La liste complète des verbes autorisés est `BUSINESS_VERBS` dans `scripts/hooks/check_api_convention.py` : tout ajout se fait là **et** dans ce tableau.

**Principe** : Si le verbe métier capture **mieux l'intention** que le pattern CRUD générique, utilisez-le.

**Routes spéciales auth/kpis** :
- `get_current_user()` : Route spéciale auth, pas une vraie liste → **Acceptable sans préfixe `list_`**
- `get_kpis()` : Agrégation/calcul, pas une vraie liste → **Devrait être `list_kpis()` si retourne une collection** OU pas de préfixe si route spéciale

### Query Parameters Standards (camelCase)

```python
# Filtrage par relation parent
GET /sites?opId={uuid}
GET /batiments?siteId={uuid}
GET /pdls?siteId={uuid}&energyType=electricity

# Filtrage multiple
GET /sites?opId={uuid}&region=IDF&isActive=true

# Tri
GET /sites?sortBy=createdAt&order=desc

# Pagination (deux styles acceptés)
GET /sites?page=1&pageSize=20
GET /sites?offset=0&limit=20

# Recherche full-text
GET /sites?search=mairie
```

Deux approches pour exposer les query parameters en camelCase dans l'API :

#### Approche 1 : Model groupé (recommandée)

Pour les endpoints avec **3+ paramètres** ou des paramètres réutilisables :

```python
# app/schemas/pdl.py
class PDLListQueryParams(APIModel):  # ← hérite de alias_generator=to_camel
    op_id: UUID | None = None  # → exposé comme "opId"
    page_size: int = Field(20, ge=1, le=100)  # → exposé comme "pageSize"
    energy_type: EnergyType | None = None  # → exposé comme "energyType"


# app/controllers/routes/pdl.py
@router.get("")
async def list_pdls(
    params: Annotated[PDLListQueryParams, Query()],  # ← Query() obligatoire
):
    # Swagger : ?opId=...&pageSize=...&energyType=...
    # Python  : params.op_id, params.page_size, params.energy_type
    ...
```

> ⚠️ **Important** : Utiliser `Annotated[..., Query()]` et non `Depends()` pour que les alias soient respectés dans Swagger.

#### Approche 2 : Paramètres individuels

Pour les endpoints avec **1-2 paramètres** simples :

```python
@router.get("/{site_id}/batiments")
async def list_batiments(
    site_id: UUID,
    page_size: Annotated[int, Query(alias="pageSize", ge=1, le=100)] = 20,
    sort_by: Annotated[str | None, Query(alias="sortBy")] = None,
): ...
```

#### Résumé

| Situation                | Approche                       | Alias automatique |
| ------------------------ | ------------------------------ | ----------------- |
| 3+ params, réutilisables | `Annotated[MonModel, Query()]` | ✅ via `APIModel` |
| 1-2 params simples       | `Query(alias="camelCase")`     | ❌ manuel         |

### Flat Design vs Nested Design :

| ❌ Nested (à éviter)                       | ✅ Flat (recommandé)           |
| ------------------------------------------ | ------------------------------ |
| `GET /ops/{op_id}/sites`                   | `GET /sites?opId={op_id}`      |
| `GET /ops/{op_id}/sites/{site_id}`         | `GET /sites/{site_id}`         |
| `POST /ops/{op_id}/sites` + `{nom: "..."}` | `POST /sites` + `{op_id, nom}` |
| `GET /sites/{id}/batiments/{bat_id}`       | `GET /batiments/{bat_id}`      |

#### Exemples par Verbe HTTP

```python
# ✅ BON - Flat Design
GET    /api/v1/users                      # Liste tous les users
GET    /api/v1/users?role=admin           # Liste filtrée
GET    /api/v1/users/{user_id}            # Détail (ID suffit)
POST   /api/v1/users                      # Création (données dans body)
PUT    /api/v1/users/{user_id}            # Update complet (Remplacement)
PATCH  /api/v1/users/{user_id}            # Update partiel (Modification)
DELETE /api/v1/users/{user_id}            # Suppression

# ✅ BON - Filtrage par query params (camelCase)
GET    /api/v1/sites?opId={uuid}         # Sites d'un OP
GET    /api/v1/batiments?siteId={uuid}   # Bâtiments d'un site
GET    /api/v1/pdls?siteId={uuid}&energyType=electricity

# ❌ MAUVAIS - Nested inutile
GET    /api/v1/ops/{op_id}/sites/{site_id}     # op_id redondant
GET    /api/v1/sites/{id}/batiments/{bat_id}   # site_id redondant
POST   /api/v1/ops/{op_id}/sites               # op_id devrait être dans le body

# ❌ MAUVAIS - Autres erreurs
GET    /api/v1/getUsers                   # Verbe dans l'URL
GET    /api/v1/user                       # Singulier
GET    /api/v1/Users                      # PascalCase
POST   /api/v1/users/create               # Verbe redondant
```

#### Pourquoi Flat Design ?

| Avantage                         | Explication                                                      |
| -------------------------------- | ---------------------------------------------------------------- |
| **Clarté des erreurs**           | `GET /sites/123` → 404 = "site non trouvé". Pas d'ambiguïté.     |
| **Pas de validation redondante** | Nested oblige à vérifier que `site_id` appartient bien à `op_id` |
| **Simplicité du code**           | Un seul router par ressource, pas de dépendances croisées        |
| **Flexibilité**                  | Filtrer par plusieurs critères : `/sites?opId=X&region=Y`        |
| **Cohérence POST**               | Toutes les données dans le body, pas réparties URL + body        |

#### Quand le nesting est acceptable

Le nesting reste valide **uniquement** si l'ID enfant n'est pas globalement unique :

```python
# ✅ Acceptable : numéro de maison unique DANS une rue
GET / streets / {street_id} / houses / {house_number}

# ❌ Mais pour IPPER, tous les IDs sont des UUID globalement uniques
# Donc flat design systématique
```

Par défaut, IPPER utilise le **Flat Design**.
Cependant, le **nesting** reste une alternative acceptable dans certains cas.

##### Exemple IPPER : Consommations Véhicules

Les consommations véhicules utilisent le Flat Design :

```python
# ✅ Flat Design (choix IPPER)
GET    /consommations-vehicules?op_id={op_id}                # Liste par OP
GET    /consommations-vehicules/{conso_id}                   # Par UUID
GET    /consommations-vehicules?op_id={op_id}&annee={annee}  # Filtrage par "l'ID métier" : op + année
POST   /consommations-vehicules                              # Body: { "op_id": "...", "annee": 2024, ... }
PUT    /consommations-vehicules/{conso_id}                   # Remplacement (nécessite un GET préalable en filtrant par op et année)
DELETE /consommations-vehicules/{conso_id}                   # Suppression (nécessite un GET préalable en filtrant par op et année)

# ✅ Nested aurait aussi été acceptable
# Car une consommation n'a pas de sens sans son OP parent et l'année de conso
GET    /ops/{op_id}/consommations-vehicules                # Liste par OP toutes les conso
GET    /ops/{op_id}/consommations-vehicules/{annee}        # Unicité métier = op + année (uuid moins lisible)
POST   /ops/{op_id}/consommations-vehicules                # op_id dans l'URL (plus directe)
DELETE /ops/{op_id}/consommations-vehicules/{annee}        # Suppression (plus directe)
```

#### Résumé : Quand le nesting est une alternative acceptable ?

| Critère                   | Le nesting est acceptable si...                                      |
| ------------------------- | -------------------------------------------------------------------- |
| **Ownership fort**        | L'enfant n'existe pas sans son parent (composition, pas association) |
| **Id naturel non-UUID**   | L'id métier est local au parent (année, numéro, code)                |
| **Scope toujours filtré** | On ne liste jamais les enfants "tous parents confondus"              |

**Exemples où le nesting serait acceptable :**

```python
# Consommations : une conso appartient toujours à un OP et concerne toujours une année
GET / ops / {op_id} / consommations - vehicules / {annee}

# Numéros de maison : uniques dans leur rue, pas globalement
# (chercher n°15 dans l'ensemble des rues d'un pays est moins intuitif que chercher 15 parmi les numéros de la rue XXXXX)
GET / streets / {street_id} / houses / {house_number}

# Versions d'un document : numéro de version local au document
GET / documents / {doc_id} / versions / {version_number}
```

#### Pourquoi on préfère quand même le Flat Design

Même quand le nesting est acceptable, le Flat Design reste préférable pour :

| Avantage Flat           | Explication                                                             |
| ----------------------- | ----------------------------------------------------------------------- |
| **Cohérence API**       | Toutes les ressources suivent le même pattern                           |
| **Simplicité client**   | Pas besoin de connaître la hiérarchie pour accéder à une ressource      |
| **Évolutivité**         | Si demain on veut lister toutes les consos (admin), c'est déjà possible |
| **Moins de validation** | Pas besoin de vérifier que `conso_id` appartient bien à `op_id`         |

#### Règle de décision IPPER

```
┌─────────────────────────────────────────────────────────────┐
│  Par défaut → Flat Design                                   │
│                                                             │
│  GET /ressources/{uuid}                                     │
│  GET /ressources?parentId={uuid}                            │
│                                                             │
│  Exception : nesting acceptable si les 3 critères sont      │
│  réunis (ownership fort + ID local + jamais de liste        │
│  cross-parent) ET que l'équipe le décide explicitement.     │
└─────────────────────────────────────────────────────────────┘
```

---

## 📋 5. Schemas Pydantic

### Convention de Nommage

| Suffixe        | Usage                        | Champs typiques                         | response_model | Exemple                           |
| -------------- | ---------------------------- | --------------------------------------- | -------------- | --------------------------------- |
| `Base`         | Champs communs partagés      | Attributs de base réutilisables         | ❌             | `UserBase`                        |
| `Create`       | Payload création (POST)      | Sans `id`, sans timestamps              | ❌             | `UserCreate`                      |
| `Replace`      | Update complet (PUT)         | Tous champs requis sauf `id`            | ❌             | `UserReplace`                     |
| `Update`       | Update partiel (PATCH)       | Tous champs optionnels                  | ❌             | `UserUpdate`                      |
| `Request`      | Payload action non-CRUD      | Opération métier spécifique             | ❌             | `LoginRequest`                    |
|                |                              | (batch, distribution, auth, etc.)       |                | `RefreshTokenRequest`             |
|                |                              |                                         |                | `AddFavouriteRequest`             |
|                |                              |                                         |                | `UserRoleFirstConnectionRequest`  |
|                |                              |                                         |                | `PDLDistributionBatimentRequest`  |
| `Response`     | Réponse API (publique), 1 id | Avec `id`, timestamps, **sans secrets** | ✅             | `UserResponse`                    |
| `ListResponse` | Réponse API (publique), n id | Avec `id`, timestamps, **sans secrets** | ✅             | `UserListResponse`                |
| `ListParams`   | Paramètres de liste/filtrage | Filtres, pagination, tri                | ❌             | `UserListParams`                  |
| `Params`       | Paramètres non liés à une liste | Query params d'une route non-CRUD    | ❌             | `RnbQueryParams`                  |
| `Schema`       | Sous-modèle imbriqué         | Fragment réutilisé dans une réponse     | ❌             | `ChampManquantSchema`             |
| `Simple`       | Variante réduite d'une réponse | Sous-ensemble de champs               | ✅             | `SiteSimpleResponse`              |
| `Summary`      | Agrégat / résumé             | Compteurs, totaux                       | ✅             | `SiteSummary`                     |

**Note sur `Request`** : Utilisé pour **toutes les actions** qui ne correspondent pas aux opérations CRUD standard : authentification (login, refresh), opérations batch, distribution, première connexion, etc. Ne pas confondre avec `Create` (POST CRUD standard).

### Pattern pour Création Nested vs Standalone

Pour les ressources ayant à la fois une création **standalone** (POST direct) et **nested** (création imbriquée), suivre ce pattern :

#### Principe

-   **`XxxBase`** : Champs métier communs, **sans référence au parent**
-   **`XxxCreate`** : `XxxBase` + `parent_id` (pour POST standalone avec FK obligatoire)
-   **Nested** : Utiliser `XxxBase` directement (parent_id fourni automatiquement)

#### Exemple : Zones

```python
# app/schemas/zone.py


class ZoneBase(APIModel):
    """
    Champs communs pour une zone.
    Sans référence au bâtiment parent.
    """

    nom: str
    surface_plancher: float
    occupant_principal: Optional[str] = None
    usage_principal: Optional[UsageBatimentEnum] = None


class ZoneCreate(ZoneBase):
    """
    Création standalone via POST /zones.
    FK obligatoire pour lier au bâtiment.
    """

    batiment_id: UUID  # Parent reference required


# app/schemas/batiment.py


class BatimentCreate(APIModel):
    """Création nested dans SiteCreate"""

    nom: str
    surface_plancher: float
    zones: list[ZoneBase] = Field(
        default_factory=list
    )  # ✅ Use ZoneBase (no batiment_id)
```

#### Avantages

✅ **Évite la prolifération de suffixes** (`Input`, `Nested`, `CreateNested`, etc.)
✅ **Cohérent avec le pattern `Base → Create`** déjà établi
✅ **Clair** : `Base` = champs métier, `Create` = + FK parent
✅ **DRY** : Pas de duplication de code entre nested et standalone

#### Cas d'Usage

| Scénario                             | Schéma utilisé | Parent ID          |
| ------------------------------------ | -------------- | ------------------ |
| POST /zones (standalone)             | `ZoneCreate`   | ✅ Requis          |
| POST /sites (nested batiments→zones) | `ZoneBase`     | ❌ Fourni par code |

---

## 🔢 6. Enums et Constantes

### Enums

#### Convention : `name == value`

Contrairement à la [convention Python habituelle sur les Enums](https://docs.python.org/3/howto/enum.html) : à savoir le nom en majuscule et la valeur en minuscule, ici nous faisons le choix par nécessité d'avoir des noms et valeurs identiques
Le problème est que SQLAlchemy utilise par défaut le nom du membre (ADMIN) au lieu de la valeur ("admin") pour stocker dans PostgreSQL.
Des solutions existent mais elles ont des limites contraignantes :

1. values_callable (SQLAlchemy 1.2.3+), [mais l'ordre des valeurs doit être le même que **members**](https://github.com/sqlalchemy/sqlalchemy/issues/9911)

2. use_enum_values=True (Pydantic), [mais la désérialisation ne reconstruit pas l'enum](https://github.com/pydantic/pydantic/issues/8672)

3. type_annotation_map (SQLAlchemy 2.0), [mais doit être maintenue pour chaque nouvel enum](https://github.com/sqlalchemy/sqlalchemy/discussions/8934)

La solution simple et pragmatique pour éviter les incompatibilités entre SQLAlchemy (stocke le nom), Pydantic (valide par valeur) et Alembic, **le nom du membre doit être égal à sa valeur**.

#### Pattern recommandé

```python
# app/enums/base.py
from enum import Enum


class UserRole(str, Enum):
    """Rôles utilisateur."""

    admin = "admin"
    moderator = "moderator"
    user = "user"
    guest = "guest"
```

### Règles

| Règle        | Convention                 | Exemple                 |
| ------------ | -------------------------- | ----------------------- |
| Casse membre | `lower_case`               | `admin`, `pending`      |
| Valeur       | Identique au nom           | `admin = "admin"`       |
| Base class   | `StrEnum` ou `(str, Enum)` | Pour sérialisation JSON |

Ces règles s'appliquent **sans exception**, y compris aux enums dont les valeurs sont persistées
en base ou exposées par l'API (codes de référentiels, unités) : le hook `check_enum_convention`
n'a pas de liste blanche. Un enum legacy se corrige par une migration de données, pas par une
exemption.

### ❌ À éviter

```python
# ❌ MAUVAIS : membre ≠ valeur
class UserRole(str, Enum):
    ADMIN = "admin"  # SQLAlchemy stockera "ADMIN", Pydantic attend "admin"


# ❌ MAUVAIS : IntEnum sans values_callable
class Priority(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3
```

### Alternative avec `auto()` (Python 3.11+)

```python
from enum import StrEnum, auto


class StrEnumLower(StrEnum):
    """StrEnum avec auto() générant des valeurs lowercase."""

    @staticmethod
    def _generate_next_value_(name, start, count, last_values):
        return name


class UserRole(StrEnumLower):
    admin = auto()  # → "admin"
    moderator = auto()  # → "moderator"
```

### Références

-   [SQLAlchemy Enum lower names](https://docs.sqlalchemy.org/en/20/core/type_basics.html#sqlalchemy.types.Enum)
-   [SQLAlchemy Enum values_callable](https://docs.sqlalchemy.org/en/20/core/type_basics.html#sqlalchemy.types.Enum.params.values_callable)
-   [FastAPI Utils StrEnum](https://fastapi-utils.davidmontague.xyz/user-guide/basics/enums/)
-   [Pydantic Enum Discussion #2980](https://github.com/pydantic/pydantic/discussions/2980)

### Stockage en base : `String(N)`, jamais de type ENUM PostgreSQL

Les enums vivent **uniquement en Python**. En base, la colonne est un `String(N)` dimensionné sur
le membre le plus long (avec marge). Aucune colonne ne porte un type `ENUM` PostgreSQL
(`sa.Enum(...)`, `postgresql.ENUM(...)`) et aucune contrainte CHECK ne duplique la liste des valeurs :
la validation se fait à la frontière Python (schémas Pydantic, signatures de services).

```python
# app/models/organisme_public.py
type_op = Column(String(50), nullable=False)  # valeurs de TypeOpEnum

# app/schemas/organisme_public.py
type_op: TypeOpEnum  # validation Pydantic → 422 automatique
```

| Opération           | Type ENUM PostgreSQL                        | `String(N)` + enum Python                        |
| ------------------- | ------------------------------------------- | ------------------------------------------------ |
| Ajouter une valeur  | Migration manuelle `ALTER TYPE … ADD VALUE` | Ajouter le membre dans `app/enums/`              |
| Renommer une valeur | `ALTER TYPE … RENAME VALUE`                 | `UPDATE` des lignes dans une migration           |
| Retirer une valeur  | Impossible sans recréer le type             | `UPDATE` des lignes si elles existent            |
| Validation          | Base + Python (doublon)                     | Python seul                                      |

Conséquences :

-   L'attribut ORM lu depuis la base est un `str` : ne jamais appeler `.value` / `.name` dessus.
    Comparer directement au membre (`pdl.energy_class == PDLClassEnum.electricite`) : un `StrEnum`
    **est** un `str`.
-   Les schémas Pydantic restent typés avec l'enum : la coercition `str → Enum` est automatique.
-   Une valeur caduque peut subsister en base si la migration de données n'a pas été faite : c'est
    le compromis assumé (IS-796), la base reste un simple stockage.

Le hook `ipper-check-db-naming` refuse toute `Column(Enum(...))` dans `app/models/` (voir § 12).
Historique : `usage_principal` (IS-1151), puis les huit derniers types supprimés par IS-796.

### Constantes

```python
# app/core/constants.py

# === Pagination ===
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
MIN_PAGE_SIZE = 1

# === Authentication ===
ACCESS_TOKEN_EXPIRE_MINUTES = 30
REFRESH_TOKEN_EXPIRE_DAYS = 7
PASSWORD_MIN_LENGTH = 8

# === API ===
API_V1_PREFIX = "/api/v1"

# === Database ===
DATABASE_POOL_SIZE = 10
DATABASE_MAX_OVERFLOW = 20


# === Error Codes ===
class ErrorCode:
    """Codes d'erreur métier."""

    USER_NOT_FOUND = "USER_NOT_FOUND"
    USER_ALREADY_EXISTS = "USER_ALREADY_EXISTS"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    TOKEN_EXPIRED = "TOKEN_EXPIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    SITE_NOT_FOUND = "SITE_NOT_FOUND"
    BATIMENT_NOT_FOUND = "BATIMENT_NOT_FOUND"
```

---

## 🌍 7. Données Géographiques

IPPER stocke et échange les données géographiques selon les conventions suivantes.

### Stockage en base (PostGIS)

-   Les géométries sont stockées dans PostGIS dans des colonnes `geometry`, en **SRID 4326 (WGS84)**.
-   Les coordonnées sont en **degrés**, au format **(longitude, latitude)**.
-   Types utilisés :
    -   `POINT` : position géographique (ex : localisation d’un compteur, d’un bâtiment, etc.)
    -   `MULTIPOLYGON` : emprise / zone / forme géographique (ex : parcelle, emprise au sol, zone d’intérêt)

### Échanges API (REST)

-   Les endpoints REST **reçoivent et renvoient** les géométries au format **GeoJSON**, en **WGS84 (SRID 4326)**.
-   Représentation attendue :
    -   `Point` GeoJSON : `{"type":"Point","coordinates":[lon, lat]}`
    -   `MultiPolygon` GeoJSON : `{"type":"MultiPolygon","coordinates": ... }`

### Modèles SQLAlchemy

-   Les colonnes géographiques sont déclarées via GeoAlchemy2 :
    -   `Geometry(geometry_type="POINT", srid=4326)`
    -   `Geometry(geometry_type="MULTIPOLYGON", srid=4326)`
-   À la lecture depuis la base, GeoAlchemy2 retourne généralement des objets `WKBElement` (représentation binaire de la géométrie).

### Schémas Pydantic

-   Les schémas `app.schemas.geojson.Point` et `app.schemas.geojson.MultiPolygon` assurent la conversion entre :
    -   **API (JSON)** : GeoJSON
    -   **Python/SQLAlchemy** : types GeoAlchemy2 (`WKBElement` / `WKTElement`)
-   Entrées acceptées par les schémas (selon les besoins côté code) :
    -   GeoJSON (dict / JSON)
    -   `WKBElement`
    -   `str` au format WKT
-   Sortie côté Python : les schémas produisent une géométrie exploitable par SQLAlchemy (ex : `WKBElement`) pour persister en base.

### Exemples

#### GeoJSON (Point)

```json
{
    "type": "Point",
    "coordinates": [2.42133, 48.848162]
}
```

```json
{
    "type": "MultiPolygon",
    "coordinates": [
        [
            [
                [0.0, 0.0],
                [1.0, 0.0],
                [1.0, 1.0],
                [0.0, 1.0],
                [0.0, 0.0]
            ]
        ]
    ]
}
```

#### WKT

```text
POINT (2.42133 48.848162)
```

```text
MULTIPOLYGON (((0 0, 1 0, 1 1, 0 1, 0 0)))
```

#### EWKB (base64-encoded)

```text
0101000020e6100000797fbe4affcb0340f8417df3356d4840
```

---

## ⚙️ 8. Services et Logique Métier

### Nommage des Fichiers

```
# ✅ Singulier, nom de l'entité, sans suffixe (le dossier services/ porte déjà le sens)
app/services/user.py
app/services/site.py
app/services/batiment.py

# ❌ MAUVAIS
app/services/users.py            # Pluriel
app/services/user_service.py     # Suffixe redondant
app/services/UserService.py      # PascalCase
```

Dans le code appelant, importer le module avec un alias explicite pour éviter les homonymies
avec les fonctions de route : `import app.services.site as site_service`.

### Nommage des Fonctions

| Action              | Pattern                   | Exemple                |
| ------------------- | ------------------------- | ---------------------- |
| Récupérer un        | `get_{entity}_by_{field}` | `get_user_by_id()`     |
| Récupérer plusieurs | `get_{entities}`          | `get_users()`          |
| Créer               | `create_{entity}`         | `create_user()`        |
| Mettre à jour       | `update_{entity}`         | `update_user()`        |
| Supprimer           | `delete_{entity}`         | `delete_user()`        |
| Vérifier            | `check_{condition}`       | `check_email_exists()` |
| Valider             | `validate_{entity}`       | `validate_user_data()` |

---

## 🔗 9. Dependencies FastAPI

### Nommage

| Type                 | Pattern                   | Exemple                                    |
| -------------------- | ------------------------- | ------------------------------------------ |
| Récupération DB      | `get_{entity}`            | `get_db`, `get_http_client`            |
| Auth utilisateur     | `current_{role}`          | `current_user`, `current_admin`            |
| Vérification rôle    | `is_{role}`               | `is_super_admin`, `is_moderator`           |
| Validation existence | `check_{entity}[_exists]` | `check_user`, `check_site_exists`          |
| Vérification accès   | `check_{access}`          | `check_op_access`, `check_write_permission`|

**Note** : Le pattern `check_` unifie deux usages (validation existence + vérification accès).

### 🔒 Authorization Dependencies (Security)

IPPER utilise un système de validation de permissions pour tous les endpoints qui manipulent des ressources. **Toute ressource accessible par ID doit avoir une validation de permission**.

#### 📚 Les Trois Dependencies d'Authorization

| Dependency           | Usage                         | Validation                          |
| -------------------- | ----------------------------- | ----------------------------------- |
| `require_resource()` | Path parameters (`/{id}`)     | Valide l'existence + permission     |
| `require_body()`     | Request body (POST/PUT/PATCH) | Valide les IDs dans le payload      |
| `require_query()`    | Query parameters (`?id=...`)  | Valide les IDs dans la query string |

#### 1️⃣ `require_resource()` - Pour les Path Parameters

Utilisé pour valider les ressources dans l'URL.

**Exemple** :

```python
from app.services.authorization import require_resource
from app.enums.permission import PermissionEnum
from app.models import Site


@router.patch("/{site_id}")
async def update_site(
    site: Annotated[
        Site,
        Depends(
            require_resource(
                path_param="site_id",
                model=Site,
                permission=PermissionEnum.write,
            )
        ),
    ],
    payload: SiteUpdate,
    db: AsyncSession = Depends(get_db),
):
    # site est déjà validé et chargé
    # L'utilisateur a bien la permission 'write' sur l'OP de ce site
    ...
```

**Ce qui est vérifié** :

1. ✅ La ressource existe en base
2. ✅ L'utilisateur a la permission requise sur l'OP de la ressource
3. ✅ La ressource est automatiquement chargée et passée en paramètre

#### 2️⃣ `require_body()` - Pour les Request Bodies

Utilisé pour valider les IDs dans le corps de la requête (POST/PUT/PATCH).

**Étape 1 : Ajouter `Meta.validation_rules` au Schema**

```python
from app.enums.permission import PermissionEnum
from app.models import OrganismePublic, Site
from app.schemas.base import APIModel


class SiteCreate(APIModel):
    """Schema de création d'un site."""

    class Meta:
        validation_rules = [
            ("op_id", OrganismePublic, PermissionEnum.write),
        ]

    op_id: UUID
    nom: str
    adresse: str
```

**Étape 2 : Utiliser `require_body()` dans la route**

```python
from app.services.authorization import require_body


@router.post("")
async def create_site(
    payload: Annotated[
        SiteCreate,
        Depends(require_body(SiteCreate, openapi_examples=site_examples)),
    ],
    db: AsyncSession = Depends(get_db),
):
    # payload.op_id a été validé :
    # 1. L'OP existe
    # 2. L'utilisateur a la permission 'write' sur cet OP
    site = await site_service.create_site(db, payload)
    return site
```

#### 3️⃣ `require_query()` - Pour les Query Parameters

Utilisé pour valider les IDs dans les query parameters (GET).

**Étape 1 : Ajouter `Meta.validation_rules` au Schema**

```python
class SiteListParams(APIModel):
    """Paramètres de filtrage pour la liste des sites."""

    class Meta:
        validation_rules = [
            ("op_id", OrganismePublic, PermissionEnum.read),
        ]

    op_id: Optional[UUID] = None
    page: int = 1
    page_size: int = 50
```

**Étape 2 : Utiliser `require_query()` dans la route**

```python
from app.services.authorization import require_query


@router.get("")
async def list_sites(
    params: Annotated[SiteListParams, Depends(require_query(SiteListParams))],
    db: AsyncSession = Depends(get_db),
):
    # params.op_id a été validé (si fourni)
    sites = await site_service.get_sites(db, filters=params)
    return sites
```

#### 📋 Validation de Listes d'IDs (Batch Operations)

Le système supporte automatiquement la validation de **listes d'UUIDs**.

**Exemple** :

```python
class AddFavouritesBatchRequest(APIModel):
    """Ajouter plusieurs organisations en favoris."""

    class Meta:
        validation_rules = [
            ("op_ids", OrganismePublic, PermissionEnum.read),  # Liste validée
        ]

    op_ids: list[UUID] = Field(min_length=1)


@router.post("/batch")
async def add_favourites_batch(
    request: Annotated[
        AddFavouritesBatchRequest,
        Depends(require_body(AddFavouritesBatchRequest)),
    ],
    db: AsyncSession = Depends(get_db),
):
    # Chaque ID dans request.op_ids a été validé individuellement :
    # 1. Chaque OP existe
    # 2. L'utilisateur a la permission 'read' sur chaque OP
    ...
```

**Fonctionnement** :

-   Le système détecte automatiquement si un champ est `list[UUID]`
-   Chaque UUID de la liste est validé individuellement
-   Si un seul UUID échoue, toute la requête est rejetée (fail-fast)
-   Retourne une erreur 422 avec le premier UUID en échec

#### 🎯 Choix de la Permission

| Permission             | Opérations HTTP          | Usage                               |
| ---------------------- | ------------------------ | ----------------------------------- |
| `PermissionEnum.read`  | GET                      | Lecture de données                  |
| `PermissionEnum.write` | POST, PUT, PATCH, DELETE | Création, modification, suppression |

**Règle** : Utiliser `read` pour GET, `write` pour tout le reste.

#### ⚠️ Erreurs Courantes à Éviter

❌ **MAUVAIS** - Pas de validation

```python
@router.post("")
async def create_site(
    payload: SiteCreate,  # ❌ Aucune validation de permission
    db: AsyncSession = Depends(get_db),
): ...
```

❌ **MAUVAIS** - Schema sans Meta

```python
class SiteCreate(APIModel):
    # ❌ Manque Meta.validation_rules
    op_id: UUID
    nom: str
```

❌ **MAUVAIS** - Path param sans validation

```python
@router.patch("/{site_id}")
async def update_site(
    site_id: UUID,  # ❌ Pas de require_resource()
    payload: SiteUpdate,
    db: AsyncSession = Depends(get_db),
): ...
```

✅ **BON** - Validation complète

```python
class SiteCreate(APIModel):
    class Meta:
        validation_rules = [
            ("op_id", OrganismePublic, PermissionEnum.write),
        ]

    op_id: UUID
    nom: str


@router.post("")
async def create_site(
    payload: Annotated[
        SiteCreate,
        Depends(require_body(SiteCreate)),
    ],
    db: AsyncSession = Depends(get_db),
): ...


@router.patch("/{site_id}")
async def update_site(
    site: Annotated[
        Site,
        Depends(
            require_resource(
                path_param="site_id",
                model=Site,
                permission=PermissionEnum.write,
            )
        ),
    ],
    payload: SiteUpdate,
    db: AsyncSession = Depends(get_db),
): ...
```

#### 🔍 Checklist de Sécurité

Avant de créer ou modifier une route, vérifier :

-   [ ] **Path parameters avec IDs** → Utiliser `require_resource()`
-   [ ] **Body avec IDs** → Ajouter `Meta.validation_rules` + `require_body()`
-   [ ] **Query params avec IDs** → Ajouter `Meta.validation_rules` + `require_query()`
-   [ ] **Listes d'IDs** → Meta validation fonctionne automatiquement
-   [ ] **Permission appropriée** → `read` pour GET, `write` pour modifications
-   [ ] **Tests** → Ajouter tests avec `UserRoleFactory.create()` pour authorization

#### 📝 Notes Importantes

1. **Pas de validation manuelle** : Eviter les requêtes DB manuelles pour vérifier les permissions. Toujours utiliser les dependencies.

2. **Cohérence OP** : Les validations vérifient que l'utilisateur a la permission sur l'**OP de la ressource**, pas sur la ressource elle-même. C'est une validation au niveau organisation.

3. **Champs optionnels** : Les champs `Optional[UUID]` sont automatiquement skippés s'ils sont `None`.

4. **Erreurs retournées** :
    - Path/Query params : 404 Not Found
    - Body params : 422 Validation Error avec format détaillé

---

## 📦 10. Migrations Alembic

### Nommage des Migrations

Utilisez la commande make suivante qui s'occupera de nommer la migration correctement

```shell
make revise-db MSG="description_snake_case"
```

Format : `YYYY_MM_DD_HHMM_{description_snake_case}.py`

```
# ✅ BON
2025_01_15_0930_create_user_table.py

# ❌ MAUVAIS
abc123_migration.py              # Pas de date, description vague
2025_01_15_CreateUserTable.py    # PascalCase
```

### Workflow complet après ajout/modification de Models

Après chaque modification de models SQLAlchemy, suivre ce workflow :

```bash
# 1️⃣ Générer la migration
make revise-db MSG="add_batiment_surface_column"

# 2️⃣ Vérifier le fichier généré
#    → Ouvrir app/migrations/versions/202X_XX_XX_*.py
#    → Vérifier les opérations upgrade() et downgrade()
#    → Corriger si nécessaire (Alembic ne détecte pas tout)

# 3️⃣ Appliquer les migrations sur la DB locale
make migrate-db

# 4️⃣ Ajouter/mettre à jour les fixtures si nécessaire
#    → Éditer app/db/fixtures/data/pdl.yml ou créer de nouvelles fixtures
#    → Essayer de charger les fixtures avec load-dev-data
make load-dev-data

# 5️⃣ Recharger les fixtures dans la DB locale propre
make clean-all && make up-db && make setup-db

# 6️⃣ Créer un backup de référence
make backup-db

# 7️⃣ Vérifier que tout fonctionne
make up-back
curl http://localhost:8000/api/docs
```

### Checklist Migration

```bash
# Avant de commit une migration :
- [ ] Migration générée avec message descriptif
- [ ] Index vérifiés (op.f("") vs "", pas d'index sur une primary ou Index=True)
- [ ] upgrade() vérifié (tables, colonnes, contraintes, enums)
- [ ] downgrade() vérifié (réversibilité)
- [ ] Fixtures mises à jour si nouveau model
- [ ] Migration testée sur DB locale propre (clean-all + up-db)
- [ ] `make check-migrations` vert (une seule head une fois fusionné dans develop)
- [ ] Backup créé après validation
- [ ] Tests passent avec les nouvelles données
```

### Commandes utiles

| Commande                       | Description                     |
| ------------------------------ | ------------------------------- |
| `make revise-db MSG "message"` | Générer une migration           |
| `make migrate-db`              | Appliquer toutes les migrations |
| `make downgrade-db`            | Annuler la dernière migration   |
| `make check-migrations`        | Vérifier le graphe une fois fusionné dans develop |
| `make backup-db`               | Créer un backup de la DB        |
| `make restore-db`              | Restaurer le dernier backup     |
| `make list-backups`            | Lister les backups disponibles  |

### Collision de migrations

Deux PR qui ajoutent chacune une migration sont vertes séparément et entrent en collision dès que la
première est mergée. Deux formes :

- **deux heads** : les deux migrations révisent la même (`down_revision` identique), Alembic refuse
  alors toute commande (`MultipleHeads`), `deploy_db` compris ;
- **même `revision`** : `make revise-db` date l'id à la minute, deux migrations créées dans la même
  minute portent le même.

Garde-fous :

| Où | Quoi |
| --- | --- |
| Hook `ipper-check-migration-heads` (commit, job `lint`) | Graphe de la branche seule |
| `make check-migrations` | Graphe une fois la branche fusionnée dans `origin/develop` |
| Workflow `migration_heads.yml`, job `check` | Même contrôle sur chaque PR, contre la pointe de sa base, avec le script de la base |
| Workflow `migration_heads.yml`, job `recheck-open-prs` | Relance le `check` des PR ouvertes qui touchent les migrations à chaque migration mergée sur `develop` |

Règle : **une seule chaîne**. La PR qui n'est pas encore mergée se replace derrière la head de
`develop` ; pas de migration de merge.

```bash
git fetch origin && git rebase origin/develop     # ou merge de develop dans la branche
make check-migrations                              # nomme le fichier fautif et la head de develop

# Dans le fichier de migration de la branche :
#   - down_revision = "<head de develop>"
#   - si l'id est déjà pris : renommer le fichier avec un nouvel horodatage YYYY_MM_DD_HHMM
#     et mettre le même dans `revision` (et dans l'en-tête "Revision ID")
# Plusieurs migrations dans la branche : seule la première change de down_revision.

make new-backup-after-rebase                       # le dump de la branche est à refaire
make check-migrations
```

### ⚠️ Points d'attention

| Piège                                          | Solution                                                   |
| ---------------------------------------------- | ---------------------------------------------------------- |
| Alembic ne détecte pas les changements de noms | Vérifier manuellement, utiliser `op.alter_column()`        |
| Pas de type ENUM PostgreSQL (§ 6)              | Nouvelle valeur = `app/enums/` seul ; valeur retirée ou renommée = `UPDATE` de données |
| Contraintes CHECK non générées                 | Ajouter manuellement `op.create_check_constraint()`        |
| Index manquants                                | Vérifier et ajouter `op.create_index()`                    |
| downgrade() incomplet                          | Toujours tester `make downgrade-db` puis `make migrate-db` |

---

## 🧪 11. Tests

### Structure des Fichiers

```
tests/
├── conftest.py                 # Fixtures globales
├── unit/
│   ├── services/
│   │   ├── test_user_service.py
│   │   └── test_site_service.py
│   └── utils/
│       └── test_validators.py
├── integration/
│   └── controllers/
│       ├── test_user_routes.py
│       └── test_site_routes.py
└── factory/
    ├── user_factory.py
    └── site_factory.py
```

### Nommage des Tests

```python
# Pattern : test_{action}_{condition}_{expected_result}

# ✅ BON
async def test_create_user_with_valid_data_returns_user():
    ...

async def test_create_user_with_existing_email_raises_error():
    ...

async def test_get_user_by_id_when_not_found_returns_none():
    ...

async def test_list_users_with_pagination_returns_correct_count():
    ...

# ❌ MAUVAIS
async def test_user():              # Trop vague
async def test_1():                 # Non descriptif
async def testCreateUser():         # Pas snake_case
```

---

## 🪝 12. Hooks Prek (Vérifications Automatiques)

Le projet utilise **prek** (Git hooks en Rust, 7-19x plus rapide que pre-commit) pour valider automatiquement les conventions avant chaque commit.

### Hooks Personnalisés IPPER

#### `ipper-check-naming` - Conventions Python
Vérifie les conventions de nommage Python (voir § 2):
- Modules/Packages : `snake_case`
- Classes : `PascalCase`
- Fonctions/Variables : `snake_case`
- Constantes : `UPPER_SNAKE_CASE`
- Variables privées : `_snake_case`, `__snake_case`

**Script** : `scripts/hooks/check_naming.py`

#### `ipper-check-db-naming` - Conventions Base de Données
Vérifie les conventions de nommage DB (voir § 3):
- Tables : `snake_case`, singulier
- Colonnes : `snake_case`
- Foreign Keys : `{table}_id`
- Boolean : `is_`, `has_`, `est_`, `a_`
- DateTime : suffixe `_at`
- Date : suffixe `_date` ou préfixe `date_`
- Contraintes : `_fkey`, `_key`, `ck_`, `_pkey`
- Index : `ix_`
- Pas de type ENUM PostgreSQL natif : `Column(Enum(...))` / `postgresql.ENUM(...)` interdits, utiliser `String(N)` + enum Python (§ 6)
- Les sous-classes de modèles (héritage SQLAlchemy, ex: `PDLElectricite(PDLNetwork)`) sont contrôlées comme les classes héritant directement de `Base`

**Script** : `scripts/hooks/check_db_naming.py`

#### `ipper-check-api-convention` - Conventions API REST
Vérifie les conventions d'API REST FastAPI (voir § 4):
- **URL Endpoint** : `kebab-case`, pluriel, sans trailing slash
- **Ressources simples** : `/users`, `/sites`, `/pdls` (pluriel obligatoire)
- **Singletons tolérés** (liste fermée dans le hook) : `/health`, `/config`, `/auth`, `/admin`, `/kpis`, `/dev-data`
- **Ressources composées** (franglais) : au moins un mot pluriel
  - ✅ `/user-roles` (singulier-pluriel, style REST anglais)
  - ✅ `/roles-utilisateur` (pluriel-singulier, style français)
  - ✅ `/users-roles` (pluriel-pluriel, table de jointure)
  - ✅ `/consommations-pdl`, `/livraisons-vehicule` (pluriel-singulier)
  - ❌ `/user-role` (singulier-singulier interdit)
- **Fonctions endpoints** :
  - GET liste : `list_{resources}` (pluriel)
  - GET sous-collection (`/{id}/adresses`) : `list_{resources}` (pluriel)
  - GET détail : `get_{resource}` (singulier)
  - POST : `create_{resource}` (singulier)
  - PATCH : `update_{resource}` (singulier)
  - PUT : `replace_{resource}` (singulier)
  - DELETE : `delete_{resource}` (singulier)

**Script** : `scripts/hooks/check_api_convention.py`

#### `ipper-check-schema-convention` - Conventions Pydantic Schemas
Vérifie les conventions de nommage des schemas Pydantic (voir § 5):
- **PascalCase** obligatoire pour tous les schemas
- **Suffixes valides** :
  - `Base` : Champs communs partagés
  - `Create` : Payload création POST
  - `Replace` : Update complet PUT
  - `Update` : Update partiel PATCH
  - `Request` : Payload action non-CRUD (batch, distribution, auth/login, etc.)
  - `Response` : Réponse API publique
  - `ListResponse` : Réponse liste/collection
  - `ListParams`, `Params` : Paramètres de filtrage
  - `Schema`, `Simple`, `Summary` : Suffixes génériques acceptés
- **Exceptions** : Types GeoJSON (`Point`, `MultiPolygon`), patterns (`*Batch`, `*Choice`)

**Script** : `scripts/hooks/check_schema_convention.py`

#### `ipper-check-enum-conventions` - Conventions Enums et Constantes
Vérifie les conventions des Enums et Constantes (voir § 6):
- **Enum classe** : `PascalCase` (ex: `UserRole`, `EnergyType`)
- **Enum membre** : `snake_case` ⚠️ (ex: `admin`, `moderator`) - **Pas UPPER_SNAKE_CASE**
- **Enum valeur** : Identique au nom (ex: `admin = "admin"`)
- **Enum base class** : `(str, Enum)` ou `StrEnum` pour sérialisation JSON
  - ✅ `class UserRole(str, Enum):`
  - ✅ `class UserRole(enum.StrEnum):`
  - ❌ `class UserRole(enum.Enum):` (pas de sérialisation string)
- **Constante globale** : `UPPER_SNAKE_CASE` (ex: `MAX_PAGE_SIZE = 100`)
- **Classe constantes** : `PascalCase` (ex: `class ErrorCode:`)

**Script** : `scripts/hooks/check_enum_convention.py`

#### `ipper-check-service-conventions` - Conventions Services
Vérifie les conventions de nommage des Services (voir § 8):
- **Fichier service** : `{entity}.py` au singulier (ex: `user.py`, pas `users.py`)
- **Fonctions** :
  - `get_{entity}_by_{field}` : Récupérer un élément avec critère (ex: `get_user_by_id`)
  - `get_{entities}` : Récupérer plusieurs éléments, pluriel (ex: `get_users`)
  - `create_{entity}` : Créer un élément, singulier (ex: `create_user`)
  - `update_{entity}` : Mettre à jour un élément, singulier (ex: `update_user`)
  - `delete_{entity}` : Supprimer un élément, singulier (ex: `delete_user`)
  - `check_{condition}` : Vérifier une condition, retourne boolean (ex: `check_email_exists`)
  - `validate_{entity}` : Valider des données, raise exception si invalide (ex: `validate_user_data`)

**Script** : `scripts/hooks/check_service_convention.py`

#### `ipper-check-dependency-conventions` - Conventions Dependencies FastAPI
Vérifie les conventions de nommage des Dependencies FastAPI (voir § 9):
- **Récupération DB** : `get_{entity}` - Session DB, connection pool, resources (ex: `get_db`, `get_http_client`)
- **Auth utilisateur** : `current_{role}` - User authentifié avec rôle (ex: `current_user`, `current_admin`)
- **Vérification rôle** : `is_{role}` - Vérifie permission, retourne User ou raise 403 (ex: `is_super_admin`, `is_moderator`)
- **Validation existence** : `check_{entity}[_exists]` - Retourne entité ou HTTPException 404 (ex: `check_user`, `check_site_exists`)
- **Vérification accès** : `check_{access}` - Vérifie accès métier, retourne result ou raise (ex: `check_op_access`, `check_write_permission`)

**Note** : Le pattern `check_` unifie deux usages selon le contexte.

**Script** : `scripts/hooks/check_dependency_convention.py`

#### `ipper-check-migration-naming` - Conventions Migrations Alembic
Vérifie le nommage des fichiers de migration Alembic :
- **Format** : `YYYY_MM_DD_HHMM_{description}.py` (ex: `2025_01_15_0930_create_user_table.py`)
- **Date/Heure** : Format valide (YYYY=année, MM=01-12, DD=01-31, HHMM=0000-2359)
- **Description** : `snake_case` descriptif (ex: `add_batiment_surface_column`)

**Protection** : Détecte les migrations créées manuellement avec un mauvais format (même si Alembic est configuré).

**Script** : `scripts/hooks/check_migration_naming.py`

#### `ipper-check-migration-heads` - Graphe des migrations Alembic
Lit `revision` et `down_revision` de tous les fichiers de `app/migrations/versions/`, sans base de données :
- **Une seule head** (deux migrations sur le même parent = `MultipleHeads`)
- **Pas de `revision` en double**, et `revision` égal au préfixe `YYYY_MM_DD_HHMM` du nom de fichier
- **Pas de `down_revision`** pointant vers une migration absente

Avec `--base <ref>` (`make check-migrations`, workflow `migration_heads.yml`), le contrôle porte sur le graphe une fois la branche fusionnée dans `<ref>`. Correction : voir [Collision de migrations](#collision-de-migrations).

**Script** : `scripts/hooks/check_migration_head.py`

#### `ipper-check-dead-code` - Code mort
Signale les définitions que rien ne référence dans le projet (moteur : [vulture](https://github.com/jendrikseipp/vulture)) :
- **Portée** : `app/`, `tests/` et `scripts/` analysés ensemble (une fonction utilisée seulement par un test n'est pas morte) ; `app/migrations/` et `tests/data/` exclus
- **Remonté** : classes, fonctions, méthodes, propriétés, imports et code inatteignable
- **Ignoré volontairement** : champs Pydantic, colonnes SQLAlchemy et membres d'enum (kinds `variable` et `attribute` de vulture), sérialisés par leur nom et jamais lus via un accès attribut
- **Callbacks de framework** : fonctions décorées (`@router.get`, `@procrastinate_app.task`, `@model_validator`, `@pytest.fixture`...) ignorées via `[tool.vulture].ignore_decorators`

**Whitelist** : `[tool.vulture].ignore_names` dans `pyproject.toml`, **un commentaire par entrée** indiquant qui appelle le nom dynamiquement (interface de framework, `getattr`, `from_attributes`...). Avant d'ajouter une entrée, vérifier que la définition n'est pas simplement à supprimer : l'historique git la garde.

**Lancer à la main** (projet entier, l'analyse est inter-fichiers) :
```bash
uv run python3 scripts/hooks/check_dead_code.py
```

**Complément ruff** : la règle `ERA` (code commenté) est activée. Un commentaire que Python sait parser (`# THEN: ValueError is raised`, `# PDLs (compteurs)`) est un faux positif : le reformuler (`# THEN a ValueError is raised`) plutôt que d'ajouter `# noqa: ERA001`.

**Script** : `scripts/hooks/check_dead_code.py`

#### `ipper-check-deps` - Dépendances
Vérifie la cohérence entre `pyproject.toml` et les imports (outil : [deptry](https://deptry.com/)) :
- **DEP001** : module importé mais non déclaré
- **DEP002** : dépendance déclarée mais jamais importée
- **DEP003** : import d'une dépendance transitive (à déclarer directement)
- **DEP004** : dépendance de développement (`[dependency-groups] dev`) importée par l'application

`tests/` et `scripts/hooks/` sont exclus (ils importent le groupe dev). Les dépendances lancées en ligne de commande (`uvicorn`, `gunicorn`, `opentelemetry-*`) ou requises à l'exécution par une bibliothèque (`greenlet`) sont listées dans `[tool.deptry.per_rule_ignores]`, avec un commentaire. Un paquet dont le module ne porte pas le nom du paquet (`pyyaml` → `yaml`) est déclaré dans `[tool.deptry.package_module_name_map]`.

Ce hook est un outil externe : il n'honore pas `CUSTOM_HOOKS_WARN_ONLY` (`SKIP=ipper-check-deps git commit ...` pour passer outre ponctuellement).

**Lancer à la main** : `uv run deptry .`

#### `ipper-check-partner-openapi-sync` - Contrat API partenaire
Vérifie que le contrat OpenAPI de l'API partenaire versionné dans le dépôt (`docs/api/partner-openapi-v1.json`) est identique, au texte près, à celui que le code génère (`scripts/export_partner_openapi.py`, environnement figé : `ENVIRONMENT=ci`, `FRONT_URL` de production). Il se déclenche sur tout fichier Python de `app/` (hors migrations) : les schémas du contrat viennent de partout.

**Quand il échoue** : la PR change une route, un champ, un paramètre ou un libellé de l'API partenaire. Trois gestes, dans la même PR :
1. `make partner-openapi` et committer le fichier régénéré (jamais édité à la main) ;
2. bumper `PARTNER_API_VERSION` dans `app/partner_api.py` (mineure pour un ajout, patch pour un libellé) ;
3. ajouter la ligne correspondante en tête de `PARTNER_API_CHANGELOG` (le Swagger est le canal d'annonce des partenaires).

Le job CI `partner-api-contract` (`.github/workflows/pull_request.yml`) prend le relais entre la merge-base de la PR avec sa branche de base et le head de la PR (comme `migration_heads.yml` : une PR en retard sur develop n'est jugée que sur ce qu'elle change, pas sur ce que develop a changé depuis) : il exige le bump dès que le contrat change et lance [oasdiff](https://github.com/oasdiff/oasdiff) (`oasdiff/oasdiff-action/breaking`), qui échoue sur toute rupture (route, champ ou paramètre supprimé, type changé, paramètre devenu obligatoire, champ devenu optionnel ou nullable, operationId renommé) et laisse passer les ajouts ; une valeur d'énumération ajoutée est signalée en avertissement dans le commentaire de PR. Les niveaux sont dans `.github/oasdiff/` (`oasdiff.yaml` et `severity-levels.txt`, ce dernier sans commentaire ni ligne vide). Une rupture ne se corrige pas en ajustant les niveaux : elle ouvre `/api/partner/v2/`.

**Lancer à la main** : `uv run python3 scripts/hooks/check_partner_openapi_sync.py` ; `make partner-openapi-breaking [OASDIFF_BASE_REF=origin/develop]` rejoue le contrôle oasdiff en local (Docker), contre la merge-base de `HEAD` avec cette référence.

**Script** : `scripts/hooks/check_partner_openapi_sync.py`

### Mode WARN-ONLY (échappatoire locale)

La variable `CUSTOM_HOOKS_WARN_ONLY` affiche les violations sans bloquer le commit. Elle est
réservée à un usage **local et ponctuel** (commit intermédiaire sur une branche de travail) ;
les violations doivent être résorbées avant la PR. La CI exécute tous les hooks en mode
**bloquant** (job `lint`) : une violation de convention fait échouer la pipeline.

**Activation ponctuelle** :
```bash
CUSTOM_HOOKS_WARN_ONLY=1 git commit -m "..."
```

Cette variable s'applique à **tous les hooks personnalisés IPPER** : `check_naming`, `check_db_naming`, `check_api_convention`, `check_schema_convention`, `check_enum_convention`, `check_service_convention`, `check_dependency_convention`, `check_migration_naming`, `check_migration_head`, `check_dead_code`, `check_partner_openapi_sync`.

### Commandes Prek

```bash
# Installer les hooks
make install-prek

# Lancer manuellement sur tous les fichiers
make run-prek

# Lancer sur les fichiers staged uniquement
make run-prek-file

# Mettre à jour prek et les hooks
make update-prek

# Désinstaller les hooks
make uninstall-prek
```

---

## 📚 Ressources

### Documentation Officielle

-   [PEP 8 - Style Guide](https://peps.python.org/pep-0008/)
-   [FastAPI Documentation](https://fastapi.tiangolo.com/)
-   [SQLAlchemy 2.0 Documentation](https://docs.sqlalchemy.org/en/20/)
-   [Pydantic Documentation](https://docs.pydantic.dev/)
-   [Python Enum HOWTO](https://docs.python.org/3/howto/enum.html)

### Best Practices

-   [FastAPI Best Practices (14k⭐)](https://github.com/zhanymkanov/fastapi-best-practices)
-   [Netflix Dispatch](https://github.com/Netflix/dispatch)
-   [SQLAlchemy Naming Conventions](https://docs.sqlalchemy.org/en/20/core/constraints.html)
-   [Alembic Naming Conventions](https://alembic.sqlalchemy.org/en/latest/naming.html)

### REST API

-   [REST API Naming Conventions](https://restfulapi.net/resource-naming/)

---

## 📊 Récapitulatif des Conventions et règles IPPER

### 🐍 Python (PEP 8)

| Élément                  | Convention         | Exemple                       | Notes                    |
| ------------------------ | ------------------ | ----------------------------- | ------------------------ |
| **Module/Package**       | `snake_case`       | `user_role.py`, `auth/`    | Singulier, pas de tirets |
| **Classe**               | `PascalCase`       | `UserService`, `SiteResponse` | Nom descriptif           |
| **Fonction/Méthode**     | `snake_case`       | `get_user_by_id()`            | Verbe à l'impératif      |
| **Variable**             | `snake_case`       | `user_count`, `is_active`     | Nom descriptif           |
| **Constante**            | `UPPER_SNAKE_CASE` | `MAX_RETRIES`, `API_VERSION`  | Valeur immuable          |
| **Variable privée**      | `_snake_case`      | `_internal_cache`             | Usage interne            |
| **Variable très privée** | `__snake_case`     | `__secret_key`                | Name mangling Python     |

### 🗄️ Base de Données (PostgreSQL + PostGIS)

| Élément           | Convention                     | Exemple                        | Notes                                                |
| ----------------- | ------------------------------ | ------------------------------ | ---------------------------------------------------- |
| **Table**         | `snake_case`, singulier        | `batiment`, `site_inventaire`  | Préfixer si réservé: `app_user` (Exception: `users`) |
| **Colonne**       | `snake_case`                   | `first_name`, `surface_utile`  | Descriptif et explicite                              |
| **Foreign Key**   | `{table}_id`                   | `site_id`, `batiment_id`       | Référence explicite à la table parent                |
| **Boolean**       | `is_`, `has_`, `est_`, `a_`    | `is_active`, `has_mandat`, `est_verifie`, `a_mandat` | Préfixe obligatoire pour clarté (franglais accepté)  |
| **Datetime**      | Suffixe `_at`                  | `created_at`, `updated_at`     | Horodatage (date + heure)                            |
| **Date**          | Suffixe `_date` ou préfixe `date_` | `birth_date`, `start_date`, `date_debut`, `date_fin` | Date uniquement (sans heure) |
| **Contrainte PK** | `{table}_pkey`                 | `batiment_pkey`                | Naming convention Alembic/custom                     |
| **Contrainte FK** | `{table}_{col}_fkey`           | `batiment_site_id_fkey`        | Naming convention Alembic/custom                     |
| **Contrainte UQ** | `{table}_{col}_key`            | `app_user_email_key`           | Naming convention Alembic/custom                     |
| **Index**         | `ix_{col}`                     | `ix_batiment_nom`              | Naming convention Alembic/custom                     |
| **Index spatial** | `idx_{table}_{col}`            | `idx_site_emprise`, `idx_pdl_position` | Convention GeoAlchemy2, un seul GiST par colonne, hors autogenerate |
| **Check**         | `ck_{table}_{constraint_name}` | `ck_batiment_surface_positive` | Naming convention Alembic/custom                     |

### 🌐 API REST (FastAPI)

| Élément                   | Convention                | Exemple                                    | Notes                            |
| ------------------------- | ------------------------- | ------------------------------------------ | -------------------------------- |
| **URL Endpoint**          | `kebab-case`, **pluriel** | `/api/v1/sites-inventaire`                 | Sans trailing slash. Pour ressources composées (franglais), voir § 4 "Ressources composées" |
| **URL avec ID**           | `/{resource_id}`          | `/users/{user_id}`                         | Type UUID                        |
| **Query params**          | `camelCase` ⚠️            | `?pageSize=20&opId={uuid}`                 | **Cohérence avec JSON**          |
| **JSON request/response** | `camelCase` ⚠️            | `{"firstName": "Jean", "createdAt": ...}`  | **Transformation auto Pydantic** |
| **Code Python (schemas)** | `snake_case`              | `first_name`, `created_at`                 | Python interne                   |
| **Versioning**            | Préfixe `/api/v1`         | `/api/v1/users`                            | Obligatoire dans les URLs        |
| **Design pattern**        | **Flat Design**           | `/sites?opId={uuid}` ✅ `/ops/{}/sites` ❌ | Éviter nesting profond           |
| **Fonction liste**        | `list_{resources}`        | `list_users()`                             | Pluriel                          |
| **Fonction détail**       | `get_{resource}`          | `get_user()`                               | Singulier                        |
| **Fonction création**     | `create_{resource}`       | `create_user()`                            | Singulier                        |
| **Fonction replace**      | `replace_{resource}`      | `replace_user()`                           | PUT - tous champs requis         |
| **Fonction update**       | `update_{resource}`       | `update_user()`                            | PATCH - champs optionnels        |
| **Fonction suppression**  | `delete_{resource}`       | `delete_user()`                            | Singulier                        |

### 📋 Schemas Pydantic

| Suffixe        | Usage                        | Champs typiques                         | response_model | Exemple                           |
| -------------- | ---------------------------- | --------------------------------------- | -------------- | --------------------------------- |
| `Base`         | Champs communs partagés      | Attributs de base réutilisables         | ❌             | `UserBase`                        |
| `Create`       | Payload création (POST)      | Sans `id`, sans timestamps              | ❌             | `UserCreate`                      |
| `Replace`      | Update complet (PUT)         | Tous champs requis sauf `id`            | ❌             | `UserReplace`                     |
| `Update`       | Update partiel (PATCH)       | Tous champs optionnels                  | ❌             | `UserUpdate`                      |
| `Request`      | Payload action non-CRUD      | Opération métier spécifique             | ❌             | `LoginRequest`                    |
|                |                              | (batch, distribution, auth, etc.)       |                | `RefreshTokenRequest`             |
|                |                              |                                         |                | `AddFavouriteRequest`             |
|                |                              |                                         |                | `UserRoleFirstConnectionRequest`  |
|                |                              |                                         |                | `PDLDistributionBatimentRequest`  |
| `Response`     | Réponse API (publique), 1 id | Avec `id`, timestamps, **sans secrets** | ✅             | `UserResponse`                    |
| `ListResponse` | Réponse API (publique), n id | Avec `id`, timestamps, **sans secrets** | ✅             | `UserListResponse`                |
| `ListParams`   | Paramètres de liste/filtrage | Filtres, pagination, tri                | ❌             | `UserListParams`                  |

### 🔢 Enums et Constantes

| Élément               | Convention         | Exemple                         | Notes                    |
| --------------------- | ------------------ | ------------------------------- | ------------------------ |
| **Enum classe**       | `PascalCase`       | `UserRole`, `EnergyType`        | Nom descriptif           |
| **Enum membre**       | `snake_case` ⚠️    | `admin`, `moderator`, `pending` | **Pas UPPER_SNAKE_CASE** |
| **Enum valeur**       | Identique au nom   | `admin = "admin"`               | Pattern `name == value`  |
| **Enum base class**   | `StrEnum` ou `(str, Enum)` | `class UserRole(enum.StrEnum):` | Pour sérialisation JSON  |
| **Constante globale** | `UPPER_SNAKE_CASE` | `MAX_PAGE_SIZE = 100`           | Valeur immuable          |
| **Classe constantes** | `PascalCase`       | `class ErrorCode:`              | Groupement logique       |

### ⚙️ Services et Logique Métier

| Élément                 | Convention                | Exemple                | Notes                        |
| ----------------------- | ------------------------- | ---------------------- | ---------------------------- |
| **Fichier service**     | `{entity}.py`             | `user.py`              | Singulier, sans suffixe      |
| **Récupérer un**        | `get_{entity}_by_{field}` | `get_user_by_id()`     | Singulier, critère explicite |
| **Récupérer plusieurs** | `get_{entities}`          | `get_users()`          | Pluriel                      |
| **Créer**               | `create_{entity}`         | `create_user()`        | Singulier                    |
| **Mettre à jour**       | `update_{entity}`         | `update_user()`        | Singulier                    |
| **Supprimer**           | `delete_{entity}`         | `delete_user()`        | Singulier                    |
| **Vérifier**            | `check_{condition}`       | `check_email_exists()` | Retourne boolean             |
| **Valider**             | `validate_{entity}`       | `validate_user_data()` | Raise exception si invalide  |

### 🔗 Dependencies FastAPI

| Type                     | Pattern                    | Exemple                                                      | Usage                                          |
| ------------------------ | -------------------------- | ------------------------------------------------------------ | ---------------------------------------------- |
| **Récupération DB**      | `get_{entity}`             | `get_db()`, `get_http_client()`                          | Session DB, connection pool, resources         |
| **Auth utilisateur**     | `current_{role}`           | `current_user()`, `current_admin()`                          | User authentifié avec rôle                     |
| **Vérification rôle**    | `is_{role}`                | `is_super_admin()`, `is_moderator()`                         | Vérifie permission, retourne User ou raise 403 |
| **Validation existence** | `check_{entity}[_exists]`  | `check_user()`, `check_site_exists()`                        | Retourne entité ou HTTPException 404           |
| **Vérification accès**   | `check_{access}`           | `check_op_access()`, `check_write_permission()`              | Vérifie accès métier, retourne result ou raise |

**Note** : Le pattern `check_` unifie deux usages (validation existence + vérification accès). Le contexte détermine l'usage.

**Migration progressive** : Les noms `get_current_user()` → `current_user()`, `current_user_dependency()` → `current_user()`, `op_access_dependency()` → `check_op_access()` sont à migrer progressivement.

### 🧪 Tests

| Élément           | Convention                             | Exemple                                           | Notes                |
| ----------------- | -------------------------------------- | ------------------------------------------------- | -------------------- |
| **Fichier test**  | `test_{module}.py`                     | `test_user_service.py`                            | Préfixe `test_`      |
| **Fonction test** | `test_{action}_{condition}_{expected}` | `test_create_user_with_valid_data_returns_user()` | GIVEN/WHEN/THEN      |
| **Classe test**   | `Test{Feature}`                        | `TestUserAuthentication`                          | PascalCase + préfixe |
| **Fixture**       | `snake_case`                           | `user_factory`, `db_session`                      | Nom descriptif       |
| **Factory**       | `{Entity}Factory`                      | `UserFactory`, `SiteFactory`                      | PascalCase + suffixe |

### 📦 Migrations Alembic

| Élément                 | Convention                         | Exemple                                | Notes                         |
| ----------------------- | ---------------------------------- | -------------------------------------- | ----------------------------- |
| **Fichier migration**   | `YYYY_MM_DD_HHMM_{description}`    | `2025_01_15_0930_create_user_table.py` | Format date + slug snake_case |
| **Commande génération** | `make revise-db MSG="description"` | `make revise-db MSG="add_user_table"`  | Utiliser Make (pas uv run)    |
| **Description**         | `snake_case`                       | `add_batiment_surface_column`          | Descriptif et explicite       |

### 📂 Structure et Organisation

| Élément                | Convention            | Exemple                                         | Notes                   |
| ---------------------- | --------------------- | ----------------------------------------------- | ----------------------- |
| **Répertoire**         | `snake_case`, pluriel | `services/`, `models/`, `tests/`                | Groupement logique      |
| **Un fichier/domaine** | Séparation claire     | `user.py`, `site.py`                            | ❌ `users_and_sites.py` |
| **Imports explicites** | Imports nommés        | `from app.services import user as user_service` | ❌ `import *`           |
| \***\*init**.py\*\*    | Exports uniquement    | Pas de logique métier                           | Facilite imports        |

### ⚠️ Points d'attention critiques

| Danger            | ❌ Erreur fréquente              | ✅ Bonne pratique                             |
| ----------------- | -------------------------------- | --------------------------------------------- |
| **Query params**  | `?page_size=20` (snake_case)     | `?pageSize=20` (camelCase)                    |
| **JSON API**      | `{"first_name": "..."}` (Python) | `{"firstName": "..."}` (camelCase)            |
| **Enum membres**  | `ADMIN = "admin"` (UPPER)        | `admin = "admin"` (snake_case)                |
| **Nested routes** | `/ops/{id}/sites/{id}`           | `/sites?opId={uuid}` (Flat Design)            |
| **Table `users`** | Exception                        | Devrait être `app_user` (refactoring coûteux) |

---

_Document maintenu par l'équipe IPPER. Pour toute suggestion d'amélioration, créer une issue ou une PR._
