# Multi-stage build pour optimiser la taille de l'image
# Stage 1: Builder avec tous les outils de compilation
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim AS builder

WORKDIR /code

# Installer les dépendances système nécessaires pour la compilation
# gcc/g++: compilation des packages Python avec extensions C/C++
# make/autoconf/automake/libtool: pour uvloop et autres packages nécessitant ./configure
# libproj-dev: pour pyproj (transformations cartographiques)
# libgeos-dev: pour shapely et geoalchemy2 (opérations géométriques)
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    g++ \
    make \
    autoconf \
    automake \
    libtool \
    libproj-dev \
    proj-bin \
    libgeos-dev \
    libgeos++-dev \
    && rm -rf /var/lib/apt/lists/*

# Copier les fichiers de configuration pour le cache
COPY pyproject.toml uv.lock ./

# Installer SEULEMENT les dépendances (compilation dans cette étape)
RUN uv sync --frozen --no-dev --no-install-project

# Stage 2: Image finale allégée avec seulement les runtime libraries
FROM ghcr.io/astral-sh/uv:python3.14-trixie-slim AS runtime

WORKDIR /code

# Installer SEULEMENT les runtime libraries nécessaires (pas les outils de compilation)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libproj25 \
    proj-bin \
    libgeos-c1t64 \
    libgeos3.13.1 \
    graphviz \
    && rm -rf /var/lib/apt/lists/*

# PostgreSQL 18 client (psql, pg_dump, pg_restore): used by app.cli.deploy_db to
# restore a database backup (integration tests + manual deployment DB
# operations) and by app.cli.referentiel_sample, whose dumps and restores need
# the client of the server's major version. The PGDG repository is required
# because Debian trixie ships the PostgreSQL 17 client, which doesn't support
# the \restrict/\unrestrict meta-commands emitted by pg_dump 18.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
 && install -d /usr/share/postgresql-common/pgdg \
 && curl -fsSL -o /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc \
      https://www.postgresql.org/media/keys/ACCC4CF8.asc \
 && echo "deb [signed-by=/usr/share/postgresql-common/pgdg/apt.postgresql.org.asc] https://apt.postgresql.org/pub/repos/apt trixie-pgdg main" \
      > /etc/apt/sources.list.d/pgdg.list \
 && apt-get update && apt-get install -y --no-install-recommends postgresql-client-18 \
 && rm -rf /var/lib/apt/lists/*

# Copier l'environnement virtuel compilé depuis le stage builder
COPY --from=builder /code/.venv /code/.venv

# Ajouter l'environnement virtuel au PATH
ENV PATH="/code/.venv/bin:$PATH"

COPY pyproject.toml uv.lock ./

# Copier le code source backend en dernier (optimal pour le cache)
COPY app/ app/

# Configuration gunicorn commune (nombre de workers via WEB_CONCURRENCY)
COPY deployment/gunicorn_conf.py gunicorn_conf.py

EXPOSE 80

# Utiliser directement les commandes de l'environnement virtuel (via PATH).
# Le nombre de workers est piloté par WEB_CONCURRENCY (défaut 4, voir
# deployment/gunicorn_conf.py).
CMD ["gunicorn", "-c", "gunicorn_conf.py", "app.main:ipper"]
