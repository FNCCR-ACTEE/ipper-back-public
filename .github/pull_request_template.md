## Objective

Ticket JIRA :
Closes [📌](https://fnccr.atlassian.net/browse/IS-XXX)

## Description

<!-- Why is this feature needed? What problem does it solve? -->

## Type of Changes

<!-- Check all that apply -->

-   [ ] 🌐 API (routes, endpoints)
-   [ ] 🗄️ Database (models, migrations)
-   [ ] 📋 Schemas (Pydantic)
-   [ ] ⚙️ Services (business logic)
-   [ ] 🔧 Scripts / Config / Deployment
-   [ ] 📝 Documentation only
-   [ ] 🧪 Tests only

---

## Checklists

> 💡 **Dépliez uniquement les sections correspondant à vos changements**

<details>
<summary><strong>🌐 API (Routes)</strong></summary>

### Conventions URL

-   [ ] URLs en **kebab-case** et **pluriel** (`/sites-inventaire`, `/users`)
-   [ ] Pas de trailing slash (`/users` pas `/users/`)
-   [ ] **Flat design** : filtres en query params (`/sites?opId=xxx` pas `/ops/xxx/sites`)
-   [ ] Versioning présent (`/api/v1/...`)

### Endpoints

-   [ ] Verbes HTTP corrects (GET=read, POST=create, PUT=replace, PATCH=update, DELETE=delete)
-   [ ] `response_model` défini sur chaque endpoint
-   [ ] `status_code` approprié (201 pour POST, 204 pour DELETE)
-   [ ] `summary` et `description` renseignés

### Documentation Swagger

-   [ ] Codes d'erreur documentés (`responses={404: {...}, 422: {...}}`)
-   [ ] Exemples request body via `openapi_extra` (pour POST/PUT/PATCH)
-   [ ] Exemples en **camelCase** (pas snake_case)

### Formats de réponse

-   [ ] Liste simple → `ListResponse[T]` avec `items` + `total`
-   [ ] Liste paginée → `PaginatedResponse[T]` avec `items` + `total` + `page` + `pageSize`
-   [ ] Pagination via `PaginationParams` standardisé

</details>

<details>
<summary><strong>🗄️ Database (Models & Migrations)</strong></summary>

### Models SQLAlchemy

-   [ ] Table en **snake_case singulier** (`batiment`, pas `batiments`)
-   [ ] Mots réservés préfixés (`app_user`, pas `user`)
-   [ ] Colonnes FK nommées `{table}_id` (`site_id`, `batiment_id`)
-   [ ] Booléens préfixés `is_` ou `has_` (`is_active`, `has_mandat`)
-   [ ] Timestamps : `created_at` et `updated_at` présents
-   [ ] Relationships avec `back_populates` bidirectionnel

### Migrations Alembic

-   [ ] Message descriptif : `make revise-db MSG="add_xxx_column"`
-   [ ] Fichier vérifié : `upgrade()` et `downgrade()` corrects
-   [ ] Index vérifiés (pas sur primary key, pas de doublon `op.f("")`)
-   [ ] Contraintes CHECK ajoutées manuellement si nécessaire
-   [ ] Enums : `op.execute()` ajouté manuellement pour ALTER TYPE
-   [ ] Migration testée : `make migrate-db` puis `make downgrade-db` puis `make migrate-db`

### Workflow post-migration

-   [ ] Fixtures mises à jour (`app/db/local/fixtures/`)
-   [ ] DB locale propre testée (`make clean-all && make up-db && make setup-db`)
-   [ ] Backup créé (`make backup-db`)

</details>

<details>
<summary><strong>📋 Schemas (Pydantic)</strong></summary>

### Conventions de nommage

-   [ ] Suffixe approprié : `Base`, `Create`, `Update`, `Replace`, `Response`
-   [ ] `Create` : sans `id`, sans timestamps
-   [ ] `Patch` : tous les champs optionnels (`field: Type | None = None`)
-   [ ] `Response` : avec `id`, timestamps, `model_config = ConfigDict(from_attributes=True)`

### Validation

-   [ ] Validators avec `@field_validator` ou `@model_validator`
-   [ ] Contraintes Field : `min_length`, `max_length`, `ge`, `le`, `pattern`
-   [ ] Messages d'erreur explicites en français

### Exemples

-   [ ] `json_schema_extra["examples"]` en **camelCase** (conversion non automatique !)
-   [ ] Exemples réalistes avec données métier plausibles

</details>

<details>
<summary><strong>⚙️ Services (Business Logic)</strong></summary>

### Conventions de nommage

-   [ ] Fichier : `{domain}.py` (`user.py`, `site.py`)
-   [ ] Fonctions : `get_*`, `create_*`, `update_*`, `delete_*`, `list_*`

### Patterns

-   [ ] Eager loading avec `selectinload()` / `joinedload()` (éviter N+1)
-   [ ] Gestion des erreurs avec exceptions métier (`raise UserNotFoundError(...)`)
-   [ ] Transactions : `await db.commit()` après modifications
-   [ ] Pas de logique métier dans les controllers (tout dans services)

</details>

<details>
<summary><strong>🧪 Tests</strong></summary>

### Structure

-   [ ] Tests unitaires dans `tests/unit/services/`
-   [ ] Tests d'intégration dans `tests/integration/controllers/`
-   [ ] Factories dans `tests/factory/`

### Nommage

-   [ ] Pattern : `test_{action}_{condition}_{expected_result}`
-   [ ] Exemples : `test_create_user_with_valid_data_returns_user`

### Couverture

-   [ ] Happy path testé
-   [ ] Cas d'erreur testés (404, 422, 403)
-   [ ] Edge cases couverts

</details>

<details>
<summary><strong>🔧 Scripts / Config / Deployment</strong></summary>

-   [ ] Scripts documentés (header avec description)
-   [ ] Variables d'environnement ajoutées dans `.env.example`
-   [ ] Docker : `docker-compose.yml` ou `docker-compose.override.yml` mis à jour
-   [ ] CI/CD : `.github/workflows/` mis à jour si nécessaire

</details>

---

## General Checklist

<!-- These apply to ALL pull requests -->

-   [ ] Code follows [GUIDELINES.md](GUIDELINES.md) conventions
-   [ ] No `print()`, `console.log()`, debug code left
-   [ ] No `FIXME` or `TODO` blocking merge
-   [ ] Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/) (`feat:`, `fix:`, `docs:`, `ci:`, etc.)
-   [ ] All tests pass (`make test-back`)
-   [ ] Linter passes (`make lint-back`)
-   [ ] Feature manually tested locally
-   [ ] PR title follows convention: `feat(scope): description` or `fix(scope): description`

---

## Additional Notes

<!-- Any additional information reviewers should know -->
