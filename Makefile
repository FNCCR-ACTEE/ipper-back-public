# TODO : make it as CLI set of commands if not used otherwise

# VARIABLES
# Root of the main checkout, also from a linked worktree: --git-common-dir is
# the main repository's .git whatever worktree we run from.
GIT_COMMON_DIR := $(shell git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
MAIN_REPO_ROOT := $(if $(GIT_COMMON_DIR),$(patsubst %/.git,%,$(GIT_COMMON_DIR)),$(CURDIR))
# Frontend checkout. Precedence: IPPER_FRONT_DIR env > FRONT_DIR in ./.env
# (written by make setup-env, distinct per worktree) > sibling of the main
# checkout. Exported so docker compose and the scripts see the same value.
ENV_FRONT_DIR := $(shell sed -n 's/^FRONT_DIR=//p' .env 2>/dev/null | tail -1)
FRONT_DIR ?= $(or $(IPPER_FRONT_DIR),$(ENV_FRONT_DIR),$(abspath $(MAIN_REPO_ROOT)/../ipper-front))
export FRONT_DIR
# Age private key for the SOPS targets (fetched from UpSignOn, never committed).
SOPS_AGE_KEY_FILE ?= $(MAIN_REPO_ROOT)/sopskeys.txt
export SOPS_AGE_KEY_FILE
# Where make worktree creates the linked checkouts (siblings of the main one).
WORKTREE_ROOT ?= $(abspath $(MAIN_REPO_ROOT)/..)
export WORKTREE_ROOT
# Settings of THIS stack, read from ./.env (one .env per worktree, written by
# make setup-env / make worktree-env). docker compose reads the same file, so
# every target follows the checkout it runs from; these variables cover the
# commands that talk to the stack from the host (uvicorn, curl, psql, pgAdmin).
env_value = $(shell sed -n 's/^$(1)=//p' .env 2>/dev/null | tail -1 | sed 's/ *\#.*//; s/ *$$//')
COMPOSE_PROJECT_NAME ?= $(or $(call env_value,COMPOSE_PROJECT_NAME),ipper)
API_PORT ?= $(or $(call env_value,API_PORT),8000)
FRONT_PORT ?= $(or $(call env_value,FRONT_PORT),4200)
DATABASE_HOST_PORT ?= $(or $(call env_value,DATABASE_HOST_PORT),$(call env_value,DATABASE_PORT),5432)
PGADMIN_PORT ?= $(or $(call env_value,PGADMIN_PORT),5050)
IDP_PORT ?= $(or $(call env_value,IDP_PORT),8180)
OIDC_PROVIDER_NAME ?= $(or $(call env_value,OIDC_PROVIDER_NAME),?)
S3_PORT ?= $(or $(call env_value,S3_PORT),9000)
S3_CONSOLE_PORT ?= $(or $(call env_value,S3_CONSOLE_PORT),9001)
AV_SCANNER_PORT ?= $(or $(call env_value,AV_SCANNER_PORT),9005)
# Not exported: docker compose reads them from ./.env itself, and an export
# would leak this checkout's values into nested make calls (scripts/worktree.sh).

# DEFAULT TARGET - HELP
.DEFAULT_GOAL := help

.PHONY: help
help:
	@echo "╔═══════════════════════════════════════════════════════════════════╗"
	@echo "║                      IPPER - MAKEFILE HELP                       ║"
	@echo "╚═══════════════════════════════════════════════════════════════════╝"
	@echo ""
	@echo "🚀 QUICK START"
	@echo "  make init-from-scratch     - 🌟 Complete project setup from zero"
	@echo "  make doctor                - Check the prerequisites only (docker, gh, uv, sops...)"
	@echo "  make info                  - Show this stack (project, ports, URLs, front dir, worktree)"
	@echo "  make print-var VAR=API_PORT - Print one stack variable (for scripts)"
	@echo "  make setup-env             - Build .env (shared secrets via SOPS, SECRET_KEY, FRONT_DIR)"
	@echo "  make up                    - Start all services (DB + Backend + Frontend)"
	@echo "  make up-build              - Start all services with rebuild"
	@echo "  make down                  - Stop all services"
	@echo ""
	@echo "📦 DOCKER SERVICES"
	@echo "  make up-db                 - Start PostgreSQL database only"
	@echo "  make up-back               - Start backend API (+ database)"
	@echo "  make up-front              - Start frontend application"
	@echo "  make restart               - Restart all services"
	@echo "  make restart-back          - Restart backend service"
	@echo "  make restart-front         - Restart frontend service"
	@echo "  make restart-db            - Restart database service"
	@echo "  make build                 - Build all Docker images (compose)"
	@echo "  make build-dev             - Build development image (with tests, Dockerfile, etc.)"
	@echo "  make build-prod            - Build production image (lean, no tests)"
	@echo ""
	@echo "📊 LOGS & MONITORING"
	@echo "  make logs                  - Show last 100 logs (all services)"
	@echo "  make flogs                 - Follow logs in real-time (all services)"
	@echo "  make logs-back             - Show last 100 backend logs"
	@echo "  make flogs-back            - Follow backend logs"
	@echo "  make logs-front            - Show last 100 frontend logs"
	@echo "  make flogs-front           - Follow frontend logs"
	@echo "  make logs-db               - Show last 100 database logs"
	@echo "  make flogs-db              - Follow database logs"
	@echo ""
	@echo "💾 DATABASE MANAGEMENT"
	@echo "  make backup-db                - Create an anonymized database backup"
	@echo "  make restore-db [FILE=x]      - Restore database (latest or specific file)"
	@echo "  make list-backups             - List available database backups"
	@echo "  make show-last-backup         - Show filename of most recent backup"
	@echo "  make migrate-db               - Apply database migrations (Alembic)"
	@echo "  make downgrade-db [STEPS=n]   - Rollback database migrations (default: 1 step)"
	@echo "  make revise-db MSG=\"...\"      - Create new Alembic migration revision"
	@echo "  make current-db               - Show current Alembic migration revision"
	@echo "  make history-db               - Show Alembic migration history"
	@echo "  make check-migrations         - Check the migration graph once merged into origin/develop (one head, no duplicate id; BASE=<ref>)"
	@echo "  make squash-migrations        - 🗜️  Squash all migrations into one (safety + final backups)"
	@echo "  make test-squash-new-db       - 🧪 Test migrations on fresh database"
	@echo "  make init-users               - ⚠️  Clear ALL users and reimport from YAML (destructive)"
	@echo "  make update-users             - Update/add users from YAML (preserves existing users)"
	@echo "  make setup-db                 - Complete database setup (restore + migrate + update-users)"
	@echo "  make new-backup-after-rebase  - ⚠️  Complete DB reset: down → clean → rebuild → migrate → backup"
	@echo "  make clean-old-backups        - Delete old backups, keep only the 3 most recent"
	@echo "  make load-dev-data            - Load example dev data into the database"
	@echo "  make load-dju                 - Load the DJU referential (weather stations, degree-days) from app/db/data/dju"
	@echo "  make load-organismes-exclus   - Load the exclusion list (state services and operators, IS-2154) from app/db/data/organisme_exclu"
	@echo "  make recompute-climat         - Assign the weather stations and recompute the adjustment factors of all sites"
	@echo "  make refresh-dju              - Queue the monthly DJU refresh job now (needs a running worker)"
	@echo "  make referentiel-adresse-bdnb-load - Reload referentiel_adresse_bdnb from the BDNB archive (ARGS=\"--url … --min-rows N --force\")"
	@echo "  make referentiel-adresse-sync - Merge the BAN with the BDNB and sync referentiel_adresse (ARGS=\"--dry-run --force --allow-mass-delete --ban-url …\")"
	@echo "  make referentiel-adresse-bootstrap - Build referentiel_adresse from scratch (State 0; ARGS=\"--ban-url … --min-rows N --skip-bdnb --force\")"
	@echo "  make fill-conso-data          - Fill consommation_pdl via the Enedis mock (needs ENEDIS_SGE_MOCK_ENABLED=true + worker)"
	@echo "  make referentiel-sample-dev   - Load the local referentiel sample, derived from the app fixtures (after setup-db)"
	@echo "  make referentiel-dataset-dev  - Load the committed referentiel dataset (app/fixtures/referentiel/dataset.json)"
	@echo "  make referentiel-sample-refresh - Refresh it from a full source (ARGS=\"--source-url … [--load-into URL] [--force] [--op SIREN] [--geojson-file PATH]\")"
	@echo "  make grdf-smoke [ARGS=...]    - Smoke test of the GRDF ADICT client on the BAS or the mock (host, GRDF_ADICT_* of .env; trace in traces/)"
	@echo ""
	@echo "👨‍💻 LOCAL DEVELOPMENT (without Docker)"
	@echo "  make install-back          - Install backend dependencies with UV"
	@echo "  make sync-back             - Sync backend dependencies"
	@echo "  make run-back-local        - Run backend locally with hot-reload"
	@echo "  make lint-back             - Run Ruff linting and formatting"
	@echo "  make test-back             - Run all tests (unit + integration)"
	@echo "  make test-unit-back        - Run unit tests only"
	@echo "  make test-int-back         - Run integration tests (all)"
	@echo "  make test-int-back FILTER=<pattern> - Run filtered integration tests"
	@echo "                                Examples:"
	@echo "                                  make test-int-back FILTER=consommation_vehicule"
	@echo "                                  make test-int-back FILTER=TestCreateConsommationVehicule"
	@echo ""
	@echo "📄 DOCUMENTATION"
	@echo "  make generate-schema       - Generate ER diagram (SVG/PNG) from SQLAlchemy models"
	@echo "  make partner-openapi       - Export the partner API contract to docs/api/partner-openapi-v1.json"
	@echo "  make partner-openapi-breaking - Compare it with its merge base with OASDIFF_BASE_REF (origin/develop) using oasdiff (Docker)"
	@echo ""
	@echo "🔨 PRE-COMMIT HOOKS (prek - Rust-powered)"
	@echo "  make install-prek          - Install prek hooks for local development"
	@echo "  make install-worktree-hooks - Install prek hooks for the CURRENT worktree"
	@echo "  make run-prek              - Run prek on all files"
	@echo "  make run-prek-file         - Run prek on staged files only"
	@echo "  make update-prek           - Update prek to latest version (self-update)"
	@echo "  make uninstall-prek        - Remove prek hooks"
	@echo ""
	@echo "🎨 FRONTEND DEVELOPMENT (FRONT_DIR=$(FRONT_DIR))"
	@echo "  make clone-front           - Clone ipper-front into FRONT_DIR (gh repo clone)"
	@echo "  make pull-front            - Update ipper-front (git pull origin develop)"
	@echo "  make status-front          - Show ipper-front repository status"
	@echo "  make build-front           - Build frontend Docker image"
	@echo "  make up-front              - Start frontend with local build"
	@echo "  make print-front-dir       - Print the resolved FRONT_DIR"
	@echo ""
	@echo "🌳 WORKTREES (one full stack per branch, back + front)"
	@echo "  make worktree BRANCH=feat/is-123-x [PORT_OFFSET=10] [DIR=path] [FRONT=no]"
	@echo "                             - Create back + front worktrees with their own .env"
	@echo "  make worktree-env          - Build the .env of the current worktree (after git worktree add / EnterWorktree)"
	@echo "  make worktree-remove BRANCH=... [DELETE_BRANCH=yes] - Stop the stack (containers, volumes, built images) and remove both worktrees"
	@echo "  make worktree-list         - List the worktrees and their ports"
	@echo ""
	@echo "🧪 E2E TESTS (Playwright - requires services running)"
	@echo "  make test-e2e              - Run all E2E tests (headless)"
	@echo "  make test-e2e-ui           - Run E2E tests with Playwright UI"
	@echo "  make test-e2e-headed       - Run E2E tests with visible browser"
	@echo "  make test-e2e-report       - Show last E2E test report"
	@echo ""
	@echo "🧹 CLEANUP COMMANDS"
	@echo "  make clean                 - Remove containers and orphans"
	@echo "  make clean-all             - Remove containers, volumes and orphans"
	@echo "  make clean-cache           - Clean Python cache files and temporary directories"
	@echo "  make clean-all-cache       - Clean all cache files (Python + Node + UV)"
	@echo "  make prune                 - ⚠️  Clean ALL Docker resources (use with caution)"
	@echo ""
	@echo "🔧 TOOLS & UTILITIES"
	@echo "  make up-pgadmin            - Start pgAdmin database management tool"
	@echo "  make down-pgadmin          - Stop pgAdmin"
	@echo "  make up-antivirus [CLAMD=1] - Start the ADEME antivirus (av-scanner), scanner-ok or ClamAV"
	@echo "  make down-antivirus        - Stop the antivirus"
	@echo "  make antivirus-smoke [CLAMD=1] - S3 + antivirus end-to-end check from the host"
	@echo "  make login                 - Login to ghcr.io with the gh token (optional, deploy images only)"
	@echo "  make edit-env-<env>        - Edit a SOPS env file (local, develop, staging, review...)"
	@echo "  make bootstrap-env-local   - Maintainer: (re)build deployment/env/local.env.enc.yaml from develop"
	@echo ""
	@echo "📊 OBSERVABILITY & PERFORMANCE (OpenTelemetry LGTM Stack)"
	@echo "  make up-otel               - Start OTEL LGTM stack (Grafana + Loki + Tempo + Mimir)"
	@echo "  make down-otel             - Stop OTEL LGTM stack"
	@echo "  make restart-otel          - Restart OTEL LGTM stack"
	@echo "  make logs-otel             - Show OTEL LGTM logs"
	@echo "  make flogs-otel            - Follow OTEL LGTM logs"
	@echo "  make clean-otel            - Stop and remove OTEL containers + volumes"
	@echo ""
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo "📝 Examples:"
	@echo "  make up                    # Start working on the project"
	@echo "  make lint-back test-back   # Run code quality checks"
	@echo "  make backup-db             # Backup before major changes"
	@echo "  make flogs-back            # Debug backend issues"
	@echo "═══════════════════════════════════════════════════════════════════"

# CHANGELOG
.PHONY: changelog-preview changelog-latest

changelog-preview:
	@git-cliff --unreleased

changelog-latest:
	@git-cliff --latest --prepend CHANGELOG.md
	@echo "✅ CHANGELOG.md updated with latest release!"

# DOCKER REGISTRY
# Optional: the local stack builds every image from source. Needed only to
# pull the deployment images (ghcr.io/fnccr-actee/*). Reuses the gh token,
# which needs the read:packages scope (gh auth refresh -s read:packages).
.PHONY: login

login:
	@echo "🔐 Logging into ghcr.io with the gh CLI token..."
	@gh auth token | docker login ghcr.io -u "$$(gh api user --jq .login)" --password-stdin

# DOCKER SERVICES
.PHONY: up down restart logs logs-all flogs build build-dev build-prod clean clean-all prune

# Every optional compose profile: down/clean must also remove their containers
# (and clean-all their volumes), whatever profile started them.
ALL_PROFILES := --profile tools --profile antivirus --profile antivirus-clamd

up:
	docker compose up -d

up-build:
	docker compose up -d --build

down:
	docker compose $(ALL_PROFILES) down

restart:
	docker compose restart

logs:
	docker compose logs --tail=100

logs-all:
	docker compose logs

flogs:
	docker compose logs -f

build:
	docker compose build

build-dev:
	@echo "🔨 Building development image with tests and tools..."
	docker build --target development -t ipper-backend:dev .
	@echo "✅ Development image built: ipper-backend:dev"

build-prod:
	@echo "🔨 Building production image (lean)..."
	docker build --target runtime -t ipper-backend:prod .
	@echo "✅ Production image built: ipper-backend:prod"

clean:
	docker compose $(ALL_PROFILES) down --remove-orphans
	docker compose rm -f

clean-all:
	docker compose $(ALL_PROFILES) down --remove-orphans --volumes
	docker compose rm -f
	@if [ -f .ipper-init-config ]; then \
		echo "🗑️  Removing init configuration (.ipper-init-config)..."; \
		rm -f .ipper-init-config; \
		echo "✅ Init config removed - next init-from-scratch will ask all questions again"; \
	fi

prune:
	@echo "⚠️  Pruning all unused Docker resources..."
	docker system prune -a --volumes -f
	@echo "✅ Docker system cleaned!"

# FRONTEND DEVELOPMENT
# All targets use FRONT_DIR (see the variables at the top of this file).
.PHONY: clone-front pull-front status-front build-front up-front print-front-dir

print-front-dir:
	@echo $(FRONT_DIR)

clone-front:
	@if [ -d "$(FRONT_DIR)/.git" ]; then \
		echo "ℹ️  ipper-front already present at $(FRONT_DIR)"; \
	else \
		echo "📥 Cloning ipper-front into $(FRONT_DIR)..."; \
		gh repo clone FNCCR-ACTEE/ipper-front "$(FRONT_DIR)"; \
		echo "✅ ipper-front cloned successfully!"; \
	fi

pull-front:
	@echo "🔄 Updating ipper-front repository ($(FRONT_DIR))..."
	@git -C "$(FRONT_DIR)" pull origin develop
	@echo "✅ ipper-front updated successfully!"

status-front:
	@echo "📊 Frontend repository status ($(FRONT_DIR)):"
	@git -C "$(FRONT_DIR)" status
	@git -C "$(FRONT_DIR)" log --oneline -5

build-front:
	@echo "🔨 Building frontend locally..."
	@echo "🧹 Removing frontend container + anonymous node_modules volume..."
	docker compose rm -fsv frontend
	@echo "🧹 Removing host Angular build cache..."
	@rm -rf "$(FRONT_DIR)/.angular"
	docker compose build --no-cache frontend
	@echo "✅ Frontend build complete!"

up-front:
	@echo "🚀 Starting frontend with local build..."
	docker compose up -d --build frontend
	@echo "✅ Frontend started with local code!"

# SERVICES
.PHONY: up-db up-back up-front restart-back restart-front down-front logs-back logs-front flogs-back flogs-front backup-db restore-db
.PHONY: up-worker build-worker restart-worker logs-worker flogs-worker

up-db:
	docker compose up -d db

up-back: up-db
	docker compose up -d backend

restart-back:
	docker compose restart backend

restart-front:
	docker compose restart frontend

down-front:
	docker compose down frontend

restart-db:
	docker compose restart db

logs-back:
	docker compose logs --tail=100 backend

logs-front:
	docker compose logs --tail=100 frontend

logs-db:
	docker compose logs --tail=100 db

flogs-back:
	docker compose logs -f backend

flogs-front:
	docker compose logs -f frontend

flogs-db:
	docker compose logs -f db

# PROCRASTINATE WORKER (async email sends)
up-worker: up-db
	@echo "🚀 Starting Procrastinate worker (apply schema first with 'make migrate-db')"
	docker compose up -d worker

build-worker:
	docker compose build worker

restart-worker:
	docker compose restart worker

logs-worker:
	docker compose logs --tail=100 worker

flogs-worker:
	docker compose logs -f worker

backup-db:
	@mkdir -p app/db/backups
	@echo "🔄 Creating an anonymized database backup (excluding audit, procrastinate, sessions and demande_acces data)..."
	@BACKUP_FILE=app/db/backups/dump_gis_$$(date +%Y%m%d_%H%M%S).sql; \
	ANON_DB=gis_backup_anonymize; \
	RAW_DUMP=$$(mktemp /tmp/ipper-dump.XXXXXX.sql); \
	SANITIZED_DUMP=$$(mktemp /tmp/ipper-dump.XXXXXX.sanitized.sql); \
	DUMP_OPTS="--no-owner --no-privileges --extension=postgis --schema=public"; \
	trap 'rm -f "$$RAW_DUMP" "$$SANITIZED_DUMP"; docker compose exec -T -u postgres db dropdb --if-exists $$ANON_DB >/dev/null 2>&1' EXIT; \
	if docker compose exec -T -u postgres db dropdb --if-exists $$ANON_DB >/dev/null 2>&1 \
		&& docker compose exec -T -u postgres db createdb $$ANON_DB \
		&& docker compose exec -T -u postgres db psql -q -X -d $$ANON_DB -c "DROP SCHEMA public CASCADE" \
		&& docker compose exec -T -u postgres db sh -c "pg_dump -d gis $$DUMP_OPTS --exclude-table-data='public.audit_*' --exclude-table-data='public.procrastinate_*' --exclude-table-data=public.sessions --exclude-table-data=public.demande_acces | psql -q -X -v ON_ERROR_STOP=1 -d $$ANON_DB" >/dev/null \
		&& docker compose exec -T -u postgres db psql -q -X -v ON_ERROR_STOP=1 -d $$ANON_DB < app/db/anonymize_dump.sql \
		&& docker compose exec -T -u postgres db pg_dump -d $$ANON_DB -Fp $$DUMP_OPTS > $$RAW_DUMP \
		&& uv run python -m app.cli.deploy_db sanitize --require-anonymized --in $$RAW_DUMP --out $$SANITIZED_DUMP \
		&& gzip -c $$SANITIZED_DUMP > $$BACKUP_FILE.gz; then \
		echo "✅ Backup successful: $$BACKUP_FILE.gz"; \
		echo "📊 Size: $$(du -h $$BACKUP_FILE.gz | cut -f1)"; \
		echo "🕶️  Anonymized on a temporary copy (app/db/anonymize_dump.sql): your local database is untouched"; \
		echo "ℹ️  Referentiel data included; audit, procrastinate, sessions and demande_acces: structure only"; \
		echo "🧼 Extension-owned DDL stripped (restricted environments can replay it)"; \
	else \
		echo "❌ Backup failed"; \
		exit 1; \
	fi

restore-db:
	@if [ -z "$(FILE)" ]; then \
		./scripts/restore-db.sh; \
	else \
		./scripts/restore-db.sh --backup-file "$(FILE)"; \
	fi

new-backup-after-rebase:
	@echo "🔄 Starting complete database reset and rebuild..."
	@echo "⚠️  WARNING: This will destroy all containers, volumes, and backups!"
	@read -p "Are you sure you want to continue? [y/N] " -n 1 -r; \
	echo; \
	if [[ $$REPLY =~ ^[Yy]$$ ]]; then \
		echo "🛑 Step 1/8: Stopping all services..."; \
		$(MAKE) down || true; \
		echo "🧹 Step 2/8: Cleaning all containers and volumes..."; \
		$(MAKE) clean-all || true; \
		echo "🏗️  Step 3/8: Building and starting services..."; \
		$(MAKE) up-build; \
		echo "🗑️  Step 4/8: Deleting last backup..."; \
		LAST_BACKUP=$$($(MAKE) show-last-backup); \
		if [ -n "$$LAST_BACKUP" ]; then \
			echo "    Removing: $$LAST_BACKUP"; \
			docker compose exec -u postgres db rm -f /var/lib/postgresql/backups/$$LAST_BACKUP; \
		else \
			echo "    No backup found to delete"; \
		fi; \
		echo "🔧 Step 5/8: Setting up database schema..."; \
		$(MAKE) setup-db; \
		echo "🚀 Step 6/8: Running migrations..."; \
		$(MAKE) migrate-db; \
		echo "📦 Step 7/8: Loading fixtures..."; \
		$(MAKE) load-dev-data; \
		echo "💾 Step 8/8: Creating new backup..."; \
		$(MAKE) backup-db; \
		echo ""; \
		echo "✅ Complete! Database reset and backed up successfully."; \
	else \
		echo "❌ Operation cancelled."; \
		exit 1; \
	fi

# PGADMIN MANAGEMENT
.PHONY: up-pgadmin down-pgadmin clean-pgadmin restart-pgadmin logs-pgadmin flogs-pgadmin

up-pgadmin:
	@echo "🚀 Starting pgAdmin on http://localhost:$(PGADMIN_PORT)"
	@echo "📧 Login: ${PGADMIN_EMAIL:-admin@ipper.fr} / Password: ${PGADMIN_PASSWORD:-admin}"
	docker compose --profile tools up -d pgadmin

down-pgadmin:
	docker compose --profile tools down pgadmin

clean-pgadmin:
	docker compose --profile tools down -v pgadmin

restart-pgadmin:
	docker compose --profile tools restart pgadmin

logs-pgadmin:
	docker compose --profile tools logs --tail=50 pgadmin

flogs-pgadmin:
	docker compose --profile tools logs -f pgadmin

# ANTIVIRUS (av-scanner of ADEME, compose profiles "antivirus" / "antivirus-clamd")
# Default engine: scanner-ok (fake, always OK, light). CLAMD=1 adds the real
# ClamAV engine (about 1.1 GB of RAM) to scan the EICAR test file.
.PHONY: up-antivirus down-antivirus logs-antivirus flogs-antivirus antivirus-smoke

AV_SERVICES := av-db av-api-server av-async-engine av-api-httpd av-scanner-ok
AV_CLAMD_SERVICES := av-cvd-proxy av-scanner-clamd
AV_PROFILES := --profile antivirus $(if $(CLAMD),--profile antivirus-clamd)
AV_ENGINES := $(if $(CLAMD),scanner-clamd,scanner-ok)

up-antivirus:
	@echo "🦠 Starting av-scanner (engine: $(AV_ENGINES)) on http://localhost:$(AV_SCANNER_PORT)"
	@docker compose $(AV_PROFILES) pull --quiet $(AV_SERVICES) $(if $(CLAMD),$(AV_CLAMD_SERVICES)) || { \
		echo "❌ Pull refusé. Il faut le rôle Reporter sur ademe-group/avscanner/avscanner (GitLab ADEME)"; \
		echo "   et un docker login avec un token read_registry :"; \
		echo "   docker login cr-gitlab.ademe.fr -u <user GitLab ADEME> --password-stdin"; \
		exit 1; }
	AV_SCANNER_ENGINES=$(AV_ENGINES) docker compose $(AV_PROFILES) up -d $(AV_SERVICES) $(if $(CLAMD),$(AV_CLAMD_SERVICES))

# rm -fs rather than down: down would also try to remove the network the
# rest of the stack still uses.
down-antivirus:
	docker compose --profile antivirus --profile antivirus-clamd rm -fs $(AV_SERVICES) $(AV_CLAMD_SERVICES)

logs-antivirus:
	docker compose --profile antivirus --profile antivirus-clamd logs --tail=50 $(AV_SERVICES) $(AV_CLAMD_SERVICES)

flogs-antivirus:
	docker compose --profile antivirus --profile antivirus-clamd logs -f $(AV_SERVICES) $(AV_CLAMD_SERVICES)

# End-to-end check from the host: a file put in quarantaine/ of the local
# bucket, streamed to av-scanner, report polled, then moved to fichiers/.
# CLAMD=1 also expects the EICAR test file to be reported BAD.
antivirus-smoke:
	@S3_ENDPOINT_URL=http://localhost:$(S3_PORT) AV_SCANNER_URL=http://localhost:$(AV_SCANNER_PORT) \
		uv run python scripts/antivirus_smoke.py $(if $(CLAMD),--expect-clamd)

# DATABASE MANAGEMENT
.PHONY: migrate-db downgrade-db revise-db current-db history-db check-migrations squash-migrations test-squash-new-db test-squash-completeness test-squash-production test-squash init-users update-users setup-db list-backups show-last-backup new-backup-after-rebase clean-old-backups load-dev-data load-dju load-organismes-exclus recompute-climat refresh-dju fill-conso-data referentiel-sample-dev referentiel-dataset-dev referentiel-sample-refresh referentiel-adresse-bdnb-load referentiel-adresse-sync referentiel-adresse-bootstrap grdf-smoke

migrate-db:
	@echo "🔄 Applying database migrations..."
	docker compose exec backend uv run alembic upgrade head
	@echo "✅ Database migrations completed!"

downgrade-db:
	@echo "⬇️  Downgrading database migration..."
	@if [ -z "$(STEPS)" ]; then \
		echo "🔄 Downgrading one step (default)..."; \
		docker compose exec backend uv run alembic downgrade -1; \
	else \
		echo "🔄 Downgrading $(STEPS) steps..."; \
		docker compose exec backend uv run alembic downgrade -$(STEPS); \
	fi
	@echo "✅ Database downgrade completed!"
	@echo "💡 Usage: make downgrade-db [STEPS=n] (default: 1 step)"

revise-db:
	@echo "📝 Creating new Alembic revision..."
	@if [ -z "$(MSG)" ]; then \
		echo "❌ Error: MSG parameter is required"; \
		echo "💡 Usage: make revise-db MSG=\"your migration message\""; \
		exit 1; \
	fi
	@REV_ID=$$(date +%Y_%m_%d_%H%M); \
	echo "🔖 Using revision ID: $$REV_ID"; \
	docker compose exec backend uv run alembic revision --autogenerate -m "$(MSG)" --rev="$$REV_ID"
	@echo "✅ Migration revision created!"
	@echo "💡 Review the generated migration file before applying with: make migrate-db"

current-db:
	@echo "📍 Current Alembic migration revision..."
	docker compose exec backend uv run alembic current

history-db:
	@echo "📜 Alembic migration history..."
	docker compose exec backend uv run alembic history

# Runs on the host, without database: static read of revision / down_revision.
# Same check as the migration_heads workflow of a pull request.
check-migrations: BASE ?= origin/develop
check-migrations:
	@echo "🔎 Checking the migration graph once merged into $(BASE)..."
	@case "$(BASE)" in origin/*) git fetch --quiet origin "$(patsubst origin/%,%,$(BASE))";; esac
	@uv run python3 scripts/hooks/check_migration_head.py --base "$(BASE)"

squash-migrations:
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo "🗜️  SQUASH ALL MIGRATIONS - 1-Step Deployment Strategy"
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo ""
	@MIGRATION_COUNT=$$(ls -1 app/migrations/versions/*.py 2>/dev/null | wc -l | tr -d ' '); \
	LAST_MIGRATION_REV=$$(docker compose exec backend uv run alembic heads -v 2>&1 | grep "^Rev:" | head -1 | awk '{print $$2}'); \
	LAST_MIGRATION_DISPLAY=$$(ls -1 app/migrations/versions/$${LAST_MIGRATION_REV}_*.py 2>/dev/null | xargs basename); \
	echo "📋 Current state:"; \
	echo "   • Total migrations: $$MIGRATION_COUNT files"; \
	echo "   • Last migration (will become transition): $$LAST_MIGRATION_DISPLAY"; \
	echo ""; \
	echo "⚠️  THIS WILL:"; \
	echo "   1️⃣  Delete ALL migration files"; \
	echo "   2️⃣  Generate single squashed migration (reusing last revision)"; \
	echo "   3️⃣  Prompt for testing (make test-squash)"; \
	echo ""; \
	echo "✅ ADVANTAGES:"; \
	echo "   • 1-step deployment: just 'alembic upgrade head' (no stamp needed)"; \
	echo "   • Works on existing DBs: same revision = no re-execution"; \
	echo "   • Works on fresh DBs: full schema applied automatically"; \
	echo "   • Single file: transition replaced by squash"; \
	echo "   • Reduces $$(($$MIGRATION_COUNT - 1)) files to 1"; \
	echo "   • Fully automated and idempotent"; \
	echo ""; \
	echo "⚠️  REQUIREMENTS:"; \
	echo "   • All environments must be up-to-date (same migration)"; \
	echo "   • You must test on fresh DB before deploying (make test-squash-new-db)"; \
	echo ""; \
	read -p "🤔 Continue with squash? [y/N] " -n 1 -r; echo; \
	if [[ $$REPLY =~ ^[Yy]$$ ]]; then \
		echo ""; \
		echo "🔄 Ensuring PostgreSQL is running..."; \
		docker compose up -d db; \
		echo ""; \
		echo "📸 Capturing last migration before generation..."; \
		LAST_MIGRATION_PATH=$$(docker compose exec backend uv run alembic heads -v 2>&1 | grep "^Path:" | head -1 | awk '{print $$2}'); \
		LAST_MIGRATION_BEFORE=$${LAST_MIGRATION_PATH#/code/}; \
		TRANSITION_REV=$$(grep 'revision: str = ' $$LAST_MIGRATION_BEFORE | sed 's/.*"\(.*\)".*/\1/'); \
		echo "   Last migration revision: $$TRANSITION_REV (will be reused for squash)"; \
		echo ""; \
		echo "🗑️  Step 1/3: Deleting ALL migration files..."; \
		CURRENT_COUNT=$$(ls -1 app/migrations/versions/*.py 2>/dev/null | wc -l | tr -d ' '); \
		echo "   📊 Current count: $$CURRENT_COUNT files"; \
		echo "   🗑️  Deleting all migration files..."; \
		rm -v app/migrations/versions/*.py | sed 's/^/      /'; \
		echo "✅ Deleted $$CURRENT_COUNT migration files"; \
		echo ""; \
		echo "📝 Step 2/3: Generating squashed migration from SQLAlchemy models..."; \
		echo "   🧹 Cleaning Python bytecode cache..."; \
		rm -rf app/migrations/versions/__pycache__/ 2>/dev/null || true; \
		TEMP_DB="squash_temp_$$(date +%s)"; \
		echo "   📦 Creating empty temporary database: $$TEMP_DB"; \
		docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "CREATE DATABASE $$TEMP_DB;" 2>/dev/null || true; \
		echo "   🗺️  Enabling PostGIS extension in temporary database..."; \
		docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d $$TEMP_DB -c "CREATE EXTENSION IF NOT EXISTS postgis;" 2>/dev/null || true; \
		echo "   🔨 Generating squashed migration with revision: $$TRANSITION_REV"; \
		echo "   ℹ️  This will create a single migration with full schema"; \
		docker compose exec -e DATABASE_NAME=$$TEMP_DB backend uv run alembic revision --autogenerate -m "squashed_all_migrations" --rev="$$TRANSITION_REV"; \
		echo "   🧹 Cleaning up temporary database..."; \
		docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "DROP DATABASE $$TEMP_DB;" 2>/dev/null || true; \
		GENERATED_FILE=$$(ls -1t app/migrations/versions/*.py 2>/dev/null | head -1); \
		if [ -f "$$GENERATED_FILE" ]; then \
			echo "   🔧 Fixing down_revision to None (breaking the chain)..."; \
			sed -i '' 's/down_revision: Union\[str, None\] = "'"$$TRANSITION_REV"'"/down_revision: Union[str, None] = None/' "$$GENERATED_FILE"; \
			FINAL_FILE="app/migrations/versions/$${TRANSITION_REV}_squashed_all_migrations.py"; \
			echo "   📝 Renaming to show it's a squash: $$(basename $$FINAL_FILE)"; \
			mv "$$GENERATED_FILE" "$$FINAL_FILE"; \
			echo "✅ Created: $$(basename $$FINAL_FILE) with full schema"; \
			echo "✅ Result: Single migration file with down_revision=None"; \
		else \
			echo "❌ ERROR: Squashed migration was not generated!"; \
			exit 1; \
		fi; \
		echo ""; \
		echo "🧪 Step 3/3: TESTING REQUIRED"; \
		echo "════════════════════════════════════════════════════════════════"; \
		echo "⚠️  BEFORE DEPLOYING, you MUST run comprehensive tests:"; \
		echo ""; \
		echo "   make test-squash                  # Runs all 3 tests:"; \
		echo "                                     # 1. Fresh DB test"; \
		echo "                                     # 2. Schema completeness"; \
		echo "                                     # 3. Production simulation"; \
		echo ""; \
		echo "Or run individual tests:"; \
		echo "   make test-squash-new-db           # Test on fresh database"; \
		echo "   make test-squash-completeness     # Verify schema completeness"; \
		echo "   make test-squash-production       # Simulate production deployment"; \
		echo ""; \
		echo "════════════════════════════════════════════════════════════════"; \
		echo ""; \
		echo "✅ Squash complete! Next steps:"; \
		echo "   1. Run: make test-squash"; \
		echo "   2. Review the squashed migration file"; \
		echo "   3. Commit changes (single file kept, $$TO_DELETE deleted)"; \
		echo "   4. Deploy normally (alembic upgrade head will work)"; \
	else \
		echo ""; \
		echo "❌ Squash cancelled. No changes made."; \
	fi

test-squash-new-db:
	@echo "🧪 Testing migrations on fresh database..."
	@echo ""
	@DB_NAME="test_squash_ipper_$$(date +%s)"; \
	echo "📦 Creating temporary database: $$DB_NAME"; \
	docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "CREATE DATABASE $$DB_NAME;" || true; \
	echo "🗺️  Enabling PostGIS extension..."; \
	docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d $$DB_NAME -c "CREATE EXTENSION IF NOT EXISTS postgis;" || true; \
	echo ""; \
	echo "🔄 Running migrations on fresh database..."; \
	docker compose exec -e DATABASE_NAME=$$DB_NAME backend uv run alembic upgrade head; \
	if [ $$? -eq 0 ]; then \
		echo ""; \
		echo "✅ SUCCESS: Migrations work on fresh database!"; \
		echo ""; \
		echo "📊 Verifying database state..."; \
		docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d $$DB_NAME -c "\dt" | head -20; \
		echo ""; \
		echo "🧹 Cleaning up test database..."; \
		docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "DROP DATABASE $$DB_NAME;"; \
		echo "✅ Test database cleaned up"; \
		echo ""; \
		echo "🎉 Migrations are ready for deployment!"; \
	else \
		echo ""; \
		echo "❌ FAILED: Migrations do not work on fresh database!"; \
		echo ""; \
		echo "⚠️  DO NOT DEPLOY until this is fixed!"; \
		echo ""; \
		echo "Common issues:"; \
		echo "  • Last migration not properly emptied (still has logic)"; \
		echo "  • Squashed migration missing some schema elements"; \
		echo "  • down_revision chain broken"; \
		echo ""; \
		echo "🔍 Keeping test database for debugging: $$DB_NAME"; \
		echo "   To inspect: docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d $$DB_NAME"; \
		echo "   To cleanup: docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c 'DROP DATABASE $$DB_NAME;'"; \
	fi

# Test squash completeness using alembic check to compare models vs database
# If the squashed migration captured everything, alembic check should report no differences
test-squash-completeness:
	@echo "🔬 Testing squash completeness..."
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo ""
	@echo "📋 This test verifies that the squashed migration contains ALL schema"
	@echo "   by using 'alembic check' to compare models against the database."
	@echo "   If complete, no differences should be detected."
	@echo ""
	@DB_NAME="test_completeness_$$(date +%s)"; \
	echo "📦 Creating temporary database: $$DB_NAME"; \
	docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "CREATE DATABASE $$DB_NAME;" 2>/dev/null || true; \
	echo "🗺️  Enabling PostGIS extension..."; \
	docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d $$DB_NAME -c "CREATE EXTENSION IF NOT EXISTS postgis;" 2>/dev/null || true; \
	echo ""; \
	echo "🔄 Applying migrations to temp database..."; \
	docker compose exec -e DATABASE_NAME=$$DB_NAME backend uv run alembic upgrade head 2>&1 | grep -E "(INFO:|Running)" || true; \
	echo ""; \
	echo "🔍 Checking schema consistency with alembic check..."; \
	CHECK_OUTPUT=$$(docker compose exec -e DATABASE_NAME=$$DB_NAME backend uv run alembic check 2>&1); \
	if echo "$$CHECK_OUTPUT" | grep -q "No new upgrade operations detected"; then \
		echo "✅ SUCCESS: Squashed migration is COMPLETE!"; \
		echo "   No differences detected between models and database."; \
		echo "   The squashed migration contains the full schema."; \
	else \
		echo "❌ FAILED: Squashed migration is INCOMPLETE!"; \
		echo ""; \
		echo "⚠️  Differences detected between models and database:"; \
		echo ""; \
		echo "$$CHECK_OUTPUT" | grep -v "INFO:" | sed 's/^/   /'; \
		echo ""; \
		echo "🔍 This means the squashed migration missed some schema elements."; \
		echo "   Review and update the squashed migration file."; \
	fi; \
	echo ""; \
	docker compose exec -e PGPASSWORD=docker db psql -h localhost -U docker -d postgres -c "DROP DATABASE $$DB_NAME;" 2>/dev/null || true; \
	echo "✅ Test database cleaned up"; \
	echo ""

# Test 3: Production simulation (restore backup + alembic check)
test-squash-production:
	@echo "🔬 Testing production deployment scenario..."
	@echo "📦 Restoring latest backup (simulates prod state)..."
	@$(MAKE) restore-db
	@echo ""
	@echo "🔍 Running alembic check on restored database..."
	@CHECK_OUTPUT=$$(docker compose exec backend uv run alembic check 2>&1); \
	if echo "$$CHECK_OUTPUT" | grep -q "No new upgrade operations detected"; then \
		echo "✅ SUCCESS: Production scenario validated!"; \
		echo "   alembic_version matches migration files"; \
		echo "   No schema differences detected"; \
		echo "   Deployment will work correctly"; \
	else \
		echo "❌ FAILED: Production scenario has issues!"; \
		echo ""; \
		echo "Output from alembic check:"; \
		echo "$$CHECK_OUTPUT" | grep -v "INFO:" | sed 's/^/   /'; \
		echo ""; \
		echo "⚠️  This means deployment might fail or cause issues!"; \
		exit 1; \
	fi
	@echo ""

# Comprehensive squash testing: fresh DB + completeness + prod simulation
test-squash:
	@echo "🧪 Comprehensive Squash Testing Suite"
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo ""
	@echo "This will run 3 tests:"
	@echo "  1️⃣  Fresh database test (new devs, CI/CD scenario)"
	@echo "  2️⃣  Schema completeness test (verify full schema captured)"
	@echo "  3️⃣  Production simulation (restore backup + alembic check)"
	@echo ""
	@echo "🔄 Test 1/3: Fresh database scenario..."
	@echo "════════════════════════════════════════════════════════════════"
	@$(MAKE) test-squash-new-db
	@echo ""
	@echo "🔄 Test 2/3: Schema completeness check..."
	@echo "════════════════════════════════════════════════════════════════"
	@$(MAKE) test-squash-completeness
	@echo ""
	@echo "🔄 Test 3/3: Production simulation..."
	@echo "════════════════════════════════════════════════════════════════"
	@$(MAKE) test-squash-production
	@echo ""
	@echo "═══════════════════════════════════════════════════════════════════"
	@echo "✅ ALL TESTS PASSED!"
	@echo ""
	@echo "🎉 The squash is ready for deployment:"
	@echo "   • Fresh databases: migrations apply correctly"
	@echo "   • Schema complete: no missing elements"
	@echo "   • Production ready: alembic upgrade head will work"
	@echo ""
	@echo "📝 Next steps:"
	@echo "   1. Review the squashed migration file"
	@echo "   2. Commit the changes: git add app/migrations/versions/"
	@echo "   3. Deploy with: alembic upgrade head"

init-users:
	@echo "🔄 Reinitializing users from YAML configuration (clearing existing data)..."
	@docker compose exec backend uv run python -m app.fixtures.load_users init
	@echo "✅ Users reinitialized successfully!"

update-users:
	@echo "🔄 Updating users from YAML configuration (preserving existing data)..."
	@docker compose exec backend uv run python -m app.fixtures.load_users update
	@echo "✅ Users updated successfully!"

# NOTE: Uses update-users instead of init-users to preserve users from backup
# The backup already contains users, so we only add/update new users from YAML
setup-db: restore-db migrate-db update-users
	@echo "🔄 Restarting the worker (its Procrastinate tables were recreated by the restore)..."
	@docker compose restart worker
	@echo "🎉 Database setup completed!"
	@echo "💡 Backup restored, migrations applied, and users updated from YAML"
	@echo "⚠️  Users from backup are preserved, only new/modified users from YAML are updated"

list-backups:
	@echo "📋 Available database backups:"
	@docker compose exec -u postgres db sh -c 'ls -lht /var/lib/postgresql/backups/*.sql.gz 2>/dev/null | head -10' || echo "❌ No backup files found"

show-last-backup:
	@docker compose exec -u postgres db sh -c 'ls -t /var/lib/postgresql/backups/*.sql.gz 2>/dev/null || echo ""' | head -1 | xargs basename 2>/dev/null || echo ""

clean-old-backups:
	@echo "🧹 Cleaning old database backups (keeping 3 most recent)..."
	@BACKUP_DIR="app/db/backups"; \
	if [ ! -d "$$BACKUP_DIR" ]; then \
		echo "❌ Backup directory not found: $$BACKUP_DIR"; \
		exit 1; \
	fi; \
	BACKUP_COUNT=$$(ls -1 "$$BACKUP_DIR"/*.sql.gz 2>/dev/null | wc -l | tr -d ' '); \
	if [ "$$BACKUP_COUNT" -le 3 ]; then \
		echo "ℹ️  Only $$BACKUP_COUNT backup(s) found, nothing to delete"; \
	else \
		TO_DELETE=$$((BACKUP_COUNT - 3)); \
		echo "📋 Found $$BACKUP_COUNT backups, deleting $$TO_DELETE oldest..."; \
		ls -1t "$$BACKUP_DIR"/*.sql.gz | sort | head -n $$TO_DELETE | while read file; do \
			echo "🗑️  Deleting: $$(basename $$file)"; \
			rm -f "$$file"; \
		done; \
		echo "✅ Old backups cleaned! Kept 3 most recent:"; \
		ls -1t "$$BACKUP_DIR"/*.sql.gz | head -3 | while read file; do \
			echo "   📦 $$(basename $$file)"; \
		done; \
	fi

load-dev-data:
		@echo "Loading app fixtures"
		@docker compose exec backend uv run python -m app.cli.load_dev_data --force

load-dju:
	@echo "Loading the DJU referential (annexe III stations, normals, actual degree-days, coastal communes)"
	@docker compose exec backend uv run python -m app.cli.load_dju

load-organismes-exclus:
	@echo "Loading the exclusion list of organisations (state services and state operators)"
	@docker compose exec backend uv run python -m app.cli.load_organisme_exclu

recompute-climat:
	@echo "Recomputing the weather stations and climatic adjustment factors of all sites (ARGS=\"--no-stations\" keeps the stations)"
	@docker compose exec backend uv run python -m app.cli.recompute_climat $(ARGS)

refresh-dju:
	@echo "Queueing the DJU refresh job (Météo-France actuals, reconciliation, site factors) on the worker"
	@docker compose exec backend uv run python -m app.cli.refresh_dju

fill-conso-data:
		@echo "Queueing mock Enedis consumption backfills for consented OPs"
		@docker compose exec backend uv run python -m app.cli.fill_conso_data

# ADDRESS REFERENTIEL (BAN × BDNB)
# The three passes of app.cli.referentiel_adresse. `load-bdnb` and `bootstrap`
# are operator commands (activated by the SOPS flags, never by a cron);
# `sync` merges the BAN file when BAN_SYNC_ENABLED is on.
referentiel-adresse-bdnb-load:
	@echo "Reloading referentiel_adresse_bdnb from the BDNB archive (ARGS=\"--url … --min-rows N --force\")"
	@docker compose exec backend uv run python -m app.cli.referentiel_adresse load-bdnb $(ARGS)

referentiel-adresse-sync:
	@echo "Synchronizing referentiel_adresse from the BAN merged with the BDNB (ARGS=\"--dry-run --force --allow-mass-delete --ban-url …\")"
	@docker compose exec backend uv run python -m app.cli.referentiel_adresse sync $(ARGS)

referentiel-adresse-bootstrap:
	@echo "Building referentiel_adresse from scratch, State 0 (ARGS=\"--ban-url … --min-rows N --skip-bdnb --force\")"
	@docker compose exec backend uv run python -m app.cli.referentiel_adresse bootstrap $(ARGS)

# REFERENTIEL SAMPLE
# The committed dev dump carries no referentiel data (tens of GB in production),
# so an environment loads a sample after `make setup-db`: the closure of the app
# data (the parcels, buildings and addresses it references) plus the territory of
# the organismes publics the users have rights on — most-used first, through
# their emprise or the communes of their sites — taken whole up to a 1 GiB cap.
# `ARGS` passes --rank-by/--op/--no-op-emprise/--cap-mb through, and
# --geojson-file PATH for the drawn-area geography (which takes everything the
# polygon covers and ignores the cap). Local development derives the rows from
# the app fixtures; develop, staging and the review apps run the same command
# with a full source through referentiel-sample-refresh.
# Both run in the backend container, which ships the PostgreSQL 18 client: the
# pg_dump/pg_restore of the host are never used, whatever their major version.
# The two -dev targets run through `docker compose run --rm`, which needs the
# image and not a running backend: a process refuses to boot on empty
# referentiel_* tables, so `exec` cannot be what loads them. Such a run takes
# its artifact with it when it exits; `referentiel-sample-refresh` runs in the
# running container of develop, staging and the review apps instead, where the
# artifact lives under the path given to --output (relative to /code) and
# `docker compose cp backend:/code/<path> .` copies it out. A target other than
# the database of .env is named with --load-into URL. Loading replaces
# public.referentiel_* of its target and asks for confirmation: the dev target
# passes --force because it only ever loads into the local database, and a
# scripted run has nobody to answer.
REFERENTIEL_SAMPLE ?= .local/referentiel-sample/sample.dump

referentiel-sample-dev:
	@echo "🏗️  Refreshing the local referentiel sample from the app fixtures"
	@docker compose run --rm -T --no-deps backend uv run python -m app.cli.referentiel_sample refresh --from-fixtures \
		--output $(REFERENTIEL_SAMPLE) --load-into-app --force

# The dataset committed with the code (app/fixtures/referentiel/dataset.json):
# the small area the front-end e2e tests reference by their keys, loaded into
# the merged tables instead of derived from the app. It needs no source at all,
# which is what makes it usable on a database seeded with the e2e fixtures.
REFERENTIEL_DATASET ?= .local/referentiel-sample/dataset.dump

referentiel-dataset-dev:
	@echo "🏗️  Loading the committed referentiel dataset"
	@docker compose run --rm -T --no-deps backend uv run python -m app.cli.referentiel_sample refresh --from-dataset \
		--output $(REFERENTIEL_DATASET) --load-into-app --force

referentiel-sample-refresh:
	@docker compose exec backend uv run python -m app.cli.referentiel_sample refresh \
		--output $(REFERENTIEL_SAMPLE) $(ARGS)

# Runs on the host (not in the container): it reads the GRDF_ADICT_* of .env and
# writes its HTTP trace in traces/, which the backend container does not mount.
# Usage: make grdf-smoke                       (every case, default JDD PCE)
#        make grdf-smoke ARGS="CP-R1 DC-R1 --pce 09999999900617"
grdf-smoke:
	@echo "Running the GRDF ADICT smoke test (BAS or mock according to GRDF_ADICT_* of .env)"
	@uv run python scripts/grdf_smoke.py $(ARGS)


# LOCAL DEVELOPMENT (without Docker)
.PHONY: run-back-local install-back lint-back test-back test-int-back test-unit-back sync-back add-dep

# Host-side uvicorn against this stack's database (ports from ./.env).
run-back-local: up-db
	DATABASE_HOST=localhost DATABASE_PORT=$(DATABASE_HOST_PORT) \
		uv run uvicorn app.main:ipper --host 0.0.0.0 --port $(API_PORT) --reload

lint-back:
	uv run ruff check --fix
	uv run ruff format

install-back:
	# Installation d'UV (gestionnaire de paquets Python moderne)
	curl -LsSf https://astral.sh/uv/install.sh | sh || pip install uv

	# Installation des dépendances du projet (voir pyproject.toml et uv.lock)
	uv sync --dev

test-back: test-unit-back test-int-back

test-unit-back:
	uv run pytest -n0 --cov=app --cov-report=html --cov-report=xml tests/unit/

test-int-back:
	@if [ -n "$(FILTER)" ]; then \
		echo "🔍 Running integration tests with filter: $(FILTER)"; \
		docker compose exec backend uv run pytest tests/integration/ -k "$(FILTER)"; \
	else \
		docker compose exec backend uv run pytest tests/integration/; \
	fi

sync-back:
	uv sync --dev

# DOCUMENTATION
.PHONY: generate-schema partner-openapi partner-openapi-breaking
generate-schema:
	@echo "Generating ER diagram from SQLAlchemy models..."
	@uv run python scripts/generate_schema.py
	@echo "ER diagrams generated at docs/db/schema.svg and docs/db/schema.png"

# The committed partner contract: regenerate it in the pull request that changes
# a partner route, field or wording (the ipper-check-partner-openapi-sync hook
# fails otherwise) and bump PARTNER_API_VERSION in app/partner_api.py.
partner-openapi:
	@uv run python scripts/export_partner_openapi.py

# Same check as the partner-api-contract CI job, against the contract at the
# merge base of HEAD with OASDIFF_BASE_REF, so a branch late on develop is only
# judged on what it changes: breaking changes exit 1, additions pass
# (configuration in .github/oasdiff/). Needs Docker (tufin/oasdiff image).
OASDIFF_BASE_REF ?= origin/develop
partner-openapi-breaking:
	@merge_base="$$(git merge-base "$(OASDIFF_BASE_REF)" HEAD)" \
		|| { echo "❌ Pas de merge-base entre HEAD et $(OASDIFF_BASE_REF)"; exit 1; }; \
	git show "$$merge_base:docs/api/partner-openapi-v1.json" > .oasdiff-base.json \
		|| { rm -f .oasdiff-base.json; echo "❌ Pas de contrat partenaire à la merge-base avec $(OASDIFF_BASE_REF)"; exit 1; }
	@docker run --rm -v "$(PWD):/work:ro" -w /work tufin/oasdiff breaking \
		--config .github/oasdiff/oasdiff.yaml .oasdiff-base.json docs/api/partner-openapi-v1.json; \
	status=$$?; rm -f .oasdiff-base.json; exit $$status

# E2E TESTS (Playwright)
.PHONY: test-e2e-prepare test-e2e test-e2e-ui test-e2e-headed test-e2e-report

# The e2e assertions are written on the committed referentiel dataset, and a
# process refuses to boot on empty referentiel_* tables: the dataset has to be
# in place before the test run. Loading it replaces public.referentiel_* of this
# database — `make referentiel-sample-dev` restores a sample afterwards.
# The seed runs through `docker compose run`, which needs the image and not a
# running backend (it could not have started on empty tables).
test-e2e-prepare:
	@echo "🔧 Preparing E2E environment..."
	@echo "   loading the referentiel dataset, which replaces"
	@echo "   public.referentiel_* of this database"
	@echo "   (make referentiel-sample-dev restores a sample)"
	@docker compose run --rm -T --no-deps backend uv run python -m app.cli.referentiel_sample refresh --from-dataset \
		--output $(REFERENTIEL_DATASET) --load-into-app --force
	cd $(FRONT_DIR) && node e2e/scripts/wait-for-backend.js
	docker compose exec -T -e ENVIRONMENT=e2e backend uv run python -m app.cli.generate_token --email e2e-user@example.org \
		| (cd $(FRONT_DIR) && node e2e/scripts/generate-auth-tokens.js)

test-e2e: test-e2e-prepare
	@echo "🧪 Running E2E tests (headless)..."
	cd $(FRONT_DIR) && npm run e2e

test-e2e-ui: test-e2e-prepare
	@echo "🧪 Running E2E tests with Playwright UI..."
	cd $(FRONT_DIR) && npm run e2e:ui

test-e2e-headed: test-e2e-prepare
	@echo "🧪 Running E2E tests with visible browser..."
	cd $(FRONT_DIR) && npm run e2e:headed

test-e2e-report:
	@echo "📊 Opening E2E test report..."
	cd $(FRONT_DIR) && npm run e2e:report

# PRE-COMMIT HOOKS (using prek - Rust-powered pre-commit)
.PHONY: install-prek install-worktree-hooks run-prek run-prek-file update-prek uninstall-prek

install-worktree-hooks:
	@./scripts/install-worktree-hooks.sh

install-prek:
	@echo "🚀 Installing prek (Rust-powered pre-commit hooks)..."
	@echo "⚡ Trying direct installation from GitHub releases..."
	@if curl --proto '=https' --tlsv1.2 -LsSf https://github.com/j178/prek/releases/download/v0.2.3/prek-installer.sh | sh; then \
		echo "✅ prek installed globally via curl!"; \
	else \
		echo "⚠️  Global installation failed, falling back to UV..."; \
		uv add --dev prek; \
	fi
	@echo "📝 Installing prek hooks..."
	@if command -v prek >/dev/null 2>&1; then \
		prek install; \
	else \
		uv run prek install; \
	fi
	@echo "📝 Installing prek commit-msg hook..."
	@if command -v prek >/dev/null 2>&1; then \
		prek install --hook-type commit-msg; \
	else \
		uv run prek install --hook-type commit-msg; \
	fi
	@echo "✅ prek hooks installed successfully!"
	@echo "📝 Hooks will run automatically on git commit (faster than pre-commit!)"
	@echo "💬 Commit messages must follow Conventional Commits format"
	@echo "⚡ prek is ~10-50x faster than pre-commit thanks to Rust"

run-prek:
	@echo "🔍 Running prek on all files..."
	@if command -v prek >/dev/null 2>&1; then \
		prek run --all-files; \
	else \
		uv run prek run --all-files; \
	fi

run-prek-file:
	@echo "🔍 Running prek on staged files..."
	@if command -v prek >/dev/null 2>&1; then \
		prek run; \
	else \
		uv run prek run; \
	fi

update-prek:
	@echo "🔄 Updating prek to latest version..."
	@if command -v prek >/dev/null 2>&1; then \
		prek self-update; \
	else \
		uv run prek self-update || uv update prek; \
	fi
	@echo "🔄 Updating hook configurations..."
	@if command -v prek >/dev/null 2>&1; then \
		prek autoupdate; \
	else \
		uv run prek autoupdate; \
	fi
	@echo "✅ prek and hooks updated!"

uninstall-prek:
	@echo "🗑️  Uninstalling prek hooks..."
	@if command -v prek >/dev/null 2>&1; then \
		prek uninstall; \
		prek uninstall --hook-type commit-msg; \
	else \
		uv run prek uninstall; \
		uv run prek uninstall --hook-type commit-msg; \
	fi
	@echo "✅ All prek hooks uninstalled!"

# PROJECT CLEANUP
.PHONY: clean-cache clean-all-cache

clean-cache:
	@echo "🧹 Cleaning Python cache and temporary files..."
	@echo "🔍 Searching for cache directories and files to remove..."
	@find . -type d -name "__pycache__" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".pytest_cache" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".mypy_cache" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".ruff_cache" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "htmlcov" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type f -name ".coverage" -print -delete 2>/dev/null || true
	@find . -type f -name ".coverage.*" -print -delete 2>/dev/null || true
	@find . -type f -name "coverage.xml" -print -delete 2>/dev/null || true
	@find . -type f -name "*.pyc" -print -delete 2>/dev/null || true
	@find . -type f -name "*.pyo" -print -delete 2>/dev/null || true
	@find . -type f -name "*.pyd" -print -delete 2>/dev/null || true
	@find . -type f -name ".DS_Store" -print -delete 2>/dev/null || true
	@echo "✅ Python cache files cleaned!"

clean-all-cache: clean-cache
	@echo "🧹 Cleaning all cache files (Python + Node + UV)..."
	@echo "🔍 Searching for additional cache directories..."
	@find . -type d -name "node_modules" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".venv" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "venv" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "dist" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "build" -print -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name "*.egg-info" -print -exec rm -rf {} + 2>/dev/null || true
	@if [ -d ~/.cache/uv ]; then \
		echo "🗑️  Removing UV global cache: ~/.cache/uv"; \
		rm -rf ~/.cache/uv; \
	fi
	@echo "✅ All cache files cleaned!"

# ENVIRONMENT SETUP
# Builds .env from .env.example: every key of deployment/env/local.env.enc.yaml
# decrypted (sopskeys.txt from UpSignOn) or the ProConnect secrets typed in,
# SECRET_KEY generated, FRONT_DIR resolved. Extra options: make setup-env SETUP_ENV_ARGS="--force"
.PHONY: setup-env

setup-env:
	@./scripts/setup-env.sh $(SETUP_ENV_ARGS)

# COMPLETE PROJECT SETUP
# Prerequisites per platform (macOS, Linux, WSL), GitHub auth through gh,
# SOPS secrets, front clone, Docker stack, DB, ProConnect user, first PR.
.PHONY: init-from-scratch doctor

init-from-scratch:
	@./scripts/init-project.sh

doctor:
	@./scripts/init-project.sh --check-only

# STACK INFO - what this checkout's Makefile and docker compose will act on
.PHONY: info print-var

info:
	@echo "📍 Checkout      : $(CURDIR)$(if $(filter-out $(MAIN_REPO_ROOT),$(CURDIR)), (worktree of $(MAIN_REPO_ROOT)))"
	@echo "🌿 Branch        : $$(git branch --show-current 2>/dev/null || echo detached)"
	@echo "🐳 Compose       : $(COMPOSE_PROJECT_NAME) (containers $(COMPOSE_PROJECT_NAME)-db / -backend / -worker / -frontend)"
	@echo "🌐 Front         : http://localhost:$(FRONT_PORT)  ($(FRONT_DIR))"
	@echo "🔌 API           : http://localhost:$(API_PORT)/api/docs"
	@echo "🗄️  DB (host)     : localhost:$(DATABASE_HOST_PORT)"
	@echo "🛠️  pgAdmin       : http://localhost:$(PGADMIN_PORT) (make up-pgadmin)"
	@echo "🔑 Login         : $(OIDC_PROVIDER_NAME)$(if $(filter Keycloak,$(OIDC_PROVIDER_NAME)), — http://localhost:$(IDP_PORT) (comptes @example.org / ipper, console admin/admin),)"
	@echo "🪣 S3 (RustFS)   : http://localhost:$(S3_PORT)  console http://localhost:$(S3_CONSOLE_PORT)/rustfs/console/"
	@echo "🦠 Antivirus     : http://localhost:$(AV_SCANNER_PORT)/status (make up-antivirus [CLAMD=1])"
	@echo "🔐 SOPS key      : $(SOPS_AGE_KEY_FILE)$(if $(wildcard $(SOPS_AGE_KEY_FILE)),, (absent))"
	@docker compose ps --format "   {{.Name}}: {{.Status}}" 2>/dev/null || true

# make print-var VAR=API_PORT  -> value, for shell scripts and slash commands
print-var:
	@echo "$($(VAR))"

# WORKTREES - one full stack (back + front, dedicated .env and ports) per branch
.PHONY: worktree worktree-env worktree-remove worktree-list

worktree:
	@if [ -z "$(BRANCH)" ]; then echo "❌ BRANCH requis. Usage: make worktree BRANCH=feat/is-123-x [PORT_OFFSET=10] [DIR=path] [FRONT=no]"; exit 1; fi
	@./scripts/worktree.sh add "$(BRANCH)" $(if $(PORT_OFFSET),--port-offset "$(PORT_OFFSET)") $(if $(DIR),--dir "$(DIR)") $(if $(filter no,$(FRONT)),--no-front)

worktree-env:
	@./scripts/worktree.sh env $(if $(PORT_OFFSET),--port-offset "$(PORT_OFFSET)") $(if $(filter no,$(FRONT)),--no-front)

worktree-remove:
	@if [ -z "$(BRANCH)" ]; then echo "❌ BRANCH requis. Usage: make worktree-remove BRANCH=feat/is-123-x [DELETE_BRANCH=yes]"; exit 1; fi
	@./scripts/worktree.sh remove "$(BRANCH)" $(if $(filter yes,$(DELETE_BRANCH)),--delete-branch)

worktree-list:
	@./scripts/worktree.sh list

# OPENTELEMETRY LGTM STACK (Observability & Performance Monitoring)
.PHONY: up-otel down-otel restart-otel logs-otel flogs-otel clean-otel

up-otel:
	@echo "🚀 Starting OpenTelemetry LGTM stack (Grafana + Loki + Tempo + Mimir)..."
	@echo "📊 Grafana UI will be available at: http://localhost:3000"
	@echo "🔌 OTLP gRPC receiver: localhost:4317"
	@echo "🔌 OTLP HTTP receiver: localhost:4318"
	docker compose -f docker-compose.yml -f docker-compose.otel.yml up -d
	@echo "✅ OTEL LGTM stack started!"
	@echo "💡 Access Grafana at http://localhost:3000"

down-otel:
	@echo "🛑 Stopping OpenTelemetry LGTM stack..."
	docker compose -f docker-compose.otel.yml down
	@echo "✅ OTEL LGTM stack stopped!"

restart-otel:
	@echo "🔄 Restarting OpenTelemetry LGTM stack..."
	docker compose -f docker-compose.otel.yml restart
	@echo "✅ OTEL LGTM stack restarted!"

logs-otel:
	@echo "📋 Showing last 100 OTEL LGTM logs..."
	docker compose -f docker-compose.otel.yml logs --tail=100

flogs-otel:
	@echo "📋 Following OTEL LGTM logs (press Ctrl+C to stop)..."
	docker compose -f docker-compose.otel.yml logs -f

clean-otel:
	@echo "🧹 Cleaning OpenTelemetry LGTM stack (containers + volumes)..."
	docker compose -f docker-compose.otel.yml down -v
	@if [ -d otel-data ]; then \
		echo "🗑️  Removing otel-data directory..."; \
		rm -rf otel-data; \
	fi
	@echo "✅ OTEL LGTM stack cleaned!"

# SOPS HELPERS

# SOPS — génération de clé AGE labellisée par environnement.
# sopskeys.txt est un fichier de clés age multi-clés : on AJOUTE une nouvelle clé
# labellisée par ENV (ex: fnccr-shared, ademe-integration) sans toucher aux autres.
# Les extractions (sops-recipient/sops-secret-key) s'appuient sur le label fnccr-shared.
.PHONY: sops-keygen sops-recipient sops-secret-key

# Génère une clé AGE labellisée par ENV et l'ajoute à sopskeys.txt.
# Usage : make sops-keygen ENV=fnccr-shared
#         (ou ademe-integration, ademe-recette, ademe-preproduction, ademe-production)
sops-keygen:
	@if [ -z "$(ENV)" ]; then \
		echo "❌ ENV requis. Usage: make sops-keygen ENV=<label>"; \
		echo "   Labels: fnccr-shared, ademe-integration, ademe-recette, ademe-preproduction, ademe-production"; \
		exit 1; \
	fi
	@if grep -q '$(ENV)' sopskeys.txt 2>/dev/null; then \
		echo "⚠️  Une clé '$(ENV)' existe déjà dans sopskeys.txt — abandon."; \
		exit 1; \
	fi
	@key="$$(age-keygen 2>/dev/null)"; \
	pub="$$(printf '%s\n' "$$key" | grep -i 'public key:' | sed 's/.*public key: //')"; \
	{ echo ""; printf '%s\n' "$$key" | sed 's/^# created: \(.*\)$$/# created: \1 - $(ENV)/'; } >> sopskeys.txt; \
	echo ""; \
	echo "✅ Clé ajoutée à sopskeys.txt (label: $(ENV))"; \
	echo "👉 Recipient public (pour fnccr-shared : à coller dans .sops.yaml, champ 'age:') : $$pub"

# Recipient public (clé publique AGE) de la clé FNCCR partagée
sops-recipient:
	@grep -A1 'fnccr-shared' sopskeys.txt | grep -i 'public key:' | sed 's/.*public key: //'

# Clé privée FNCCR uniquement — valeur du secret GitHub SOPS_AGE_KEY (jamais les clés ADEME)
sops-secret-key:
	@grep -A2 'fnccr-shared' sopskeys.txt | grep '^AGE-SECRET-KEY-'

# SOPS — écriture non interactive d'une variable dans un fichier d'environnement
# (ré-encrypte le fichier et met à jour le MAC). Usage :
#   make sops-set-env ENV=develop KEY=WEB_CONCURRENCY VALUE=2
sops-set-env:
	@if [ -z "$(ENV)" ] || [ -z "$(KEY)" ] || [ -z "$(VALUE)" ]; then \
		echo "❌ ENV, KEY et VALUE requis. Usage: make sops-set-env ENV=<env> KEY=<VAR> VALUE=<valeur>"; \
		exit 1; \
	fi
	sops set deployment/env/$(ENV).env.enc.yaml '["$(KEY)"]' '"$(VALUE)"'
	@echo "✅ $(KEY)=$(VALUE) écrit dans deployment/env/$(ENV).env.enc.yaml"

edit-env-ademe-integration:
	sops edit deployment/env/ademe-integration.env.enc.yaml

edit-env-ademe-recette:
	sops edit deployment/env/ademe-recette.env.enc.yaml

edit-env-ademe-preproduction:
	sops edit deployment/env/ademe-preproduction.env.enc.yaml

edit-env-ademe-production:
	sops edit deployment/env/ademe-production.env.enc.yaml

edit-env-develop:
	sops edit deployment/env/develop.env.enc.yaml

edit-env-staging:
	sops edit deployment/env/staging.env.enc.yaml

edit-env-e2e:
	sops edit deployment/env/e2e.env.enc.yaml

edit-env-review:
	sops edit deployment/env/review.env.enc.yaml

# Local onboarding secrets, read in full by scripts/setup-env.sh: every key
# added here (feature flag, partner API credentials...) lands in a fresh .env,
# except the values the script computes itself (ports, SECRET_KEY, FRONT_DIR).
edit-env-local:
	sops edit deployment/env/local.env.enc.yaml

# Maintainer, one shot: build deployment/env/local.env.enc.yaml from develop
# (Brevo with every recipient overridden to dev@ipper.fr, like develop and the
# review apps), encrypted for the FNCCR recipient read
# from develop itself. Plaintext never touches the disk; needs sopskeys.txt.
# This seed list is only the starting point of the file: later keys are added
# with `make edit-env-local` and setup-env imports them without any change.
LOCAL_SOPS_BOOTSTRAP_KEYS := BREVO_API_KEY OVERRIDE_EMAIL_TO
bootstrap-env-local:
	@recipient="$$(awk '/recipient:/{print $$2; exit}' deployment/env/develop.env.enc.yaml)"; \
	[ -n "$$recipient" ] || { echo "❌ recipient age introuvable dans develop.env.enc.yaml"; exit 1; }; \
	for k in $(LOCAL_SOPS_BOOTSTRAP_KEYS); do \
		printf '%s: %s\n' "$$k" "$$(sops --decrypt --extract "[\"$$k\"]" deployment/env/develop.env.enc.yaml)"; \
	done | sops --encrypt --age "$$recipient" --input-type yaml --output-type yaml /dev/stdin \
		> deployment/env/local.env.enc.yaml
	@echo "✅ deployment/env/local.env.enc.yaml créé (recipient $$(awk '/recipient:/{print $$2; exit}' deployment/env/develop.env.enc.yaml))"
	@echo "💡 Vérifiez avec : make edit-env-local, puis committez le fichier"
