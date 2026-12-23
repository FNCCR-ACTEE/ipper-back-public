"""Procrastinate application factory.

Procrastinate is a PostgreSQL-backed task queue: it reuses the existing IPPER
database as its broker, so no extra infrastructure (Redis/RabbitMQ) is needed.

The same ``procrastinate_app`` instance is imported both by:
- the FastAPI process, which opens the connector and *defers* jobs;
- the worker process (``app.worker.run``), which *executes* them.

``import_paths`` lists the modules defining tasks so the worker registers them
on startup even though nothing imports them explicitly.
"""

import procrastinate
from procrastinate import PsycopgConnector
from psycopg.conninfo import make_conninfo

from app.core.settings import get_postgres_settings, get_procrastinate_settings


def build_conninfo() -> str:
    """Build a libpq connection string from the shared Postgres settings.

    Procrastinate talks to Postgres through psycopg3 directly, so it needs a
    plain libpq conninfo (without SQLAlchemy's ``+psycopg`` dialect prefix).
    """
    settings = get_postgres_settings()
    return make_conninfo(
        host=settings.database_host,
        port=settings.database_port,
        user=settings.database_user,
        password=settings.database_password,
        dbname=settings.database_name,
    )


def build_connector() -> PsycopgConnector:
    """Build the Procrastinate connector with the configured pool sizing.

    ``pool_min_size`` connections are opened when the pool opens and held for
    the lifetime of the process, both in the worker and in every API worker
    process (which only defers jobs), so a low-traffic environment sets
    ``PROCRASTINATE_POOL_MIN_SIZE=0`` (no connection open at rest).

    Two caveats on "no connection at rest":
    - after a burst, the pool keeps the connections it had to open for up to
      ``max_idle`` (psycopg_pool default: 10 minutes);
    - the worker process additionally holds one dedicated connection for its
      NOTIFY listener, which lives outside this pool.
    """
    settings = get_procrastinate_settings()
    return PsycopgConnector(
        conninfo=build_conninfo(),
        min_size=settings.pool_min_size,
        max_size=settings.pool_max_size,
    )


procrastinate_app = procrastinate.App(
    connector=build_connector(),
    import_paths=[
        "app.worker.tasks.admin_task",
        "app.worker.tasks.adoption_email",
        "app.worker.tasks.adresse_sync",
        "app.worker.tasks.audit_purge",
        "app.worker.tasks.consommation_pdl_enedis",
        "app.worker.tasks.consommation_pdl_grdf",
        "app.worker.tasks.data_diff_external",
        "app.worker.tasks.demande_acces_recap",
        "app.worker.tasks.dju_refresh",
        "app.worker.tasks.email_task",
        "app.worker.tasks.enedis_sync",
        "app.worker.tasks.enedis_verify",
        "app.worker.tasks.grdf_ct",
        "app.worker.tasks.grdf_droit_acces",
        "app.worker.tasks.grdf_preuve",
        "app.worker.tasks.grdf_sync",
        "app.worker.tasks.magic_link_task",
        "app.worker.tasks.partner_key_expiry",
        "app.worker.tasks.referentiel_adresse_sync",
        "app.worker.tasks.site_climat",
        "app.worker.tasks.user_lifecycle",
    ],
)
