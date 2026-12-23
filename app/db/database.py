from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager
import logging
from typing import Any

from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.settings import PostgresSettings, get_postgres_settings
from app.exceptions.db import SessionFactoryNotInitializedError


logger = logging.getLogger(__name__)


class DataBase:
    """Classe pour gérer la connexion à la base de données PostgreSQL (async)."""

    engine: AsyncEngine | None = None
    session_factory: Callable[[], AsyncSession] | None = None


db = DataBase()


def postgres_pool_kwargs(settings: PostgresSettings) -> dict[str, Any]:
    """Engine pool configuration derived from the settings.

    The sizing is per process: every gunicorn worker (and the worker container)
    owns its own pool. ``pool_size`` connections are kept open, ``max_overflow``
    extra connections are opened under load and **closed when returned**, so the
    steady-state footprint of one process is ``pool_size`` connections and its
    worst case is ``pool_size + max_overflow``.
    """
    return {
        "pool_size": settings.database_pool_size,
        "max_overflow": settings.database_max_overflow,
        "pool_recycle": settings.database_pool_recycle,
        "pool_timeout": settings.database_pool_timeout,
        "pool_pre_ping": settings.database_pool_pre_ping,
        "pool_use_lifo": settings.database_pool_use_lifo,
    }


def describe_postgres_pool(settings: PostgresSettings) -> str:
    """Human-readable pool sizing, logged at startup for operators."""
    return (
        f"pool_size={settings.database_pool_size} "
        f"max_overflow={settings.database_max_overflow} "
        f"pool_recycle={settings.database_pool_recycle}s "
        f"pool_timeout={settings.database_pool_timeout}s "
        f"pre_ping={settings.database_pool_pre_ping} "
        f"use_lifo={settings.database_pool_use_lifo}"
    )


async def check_postgres_connection() -> None:
    """Fail fast if Postgres is unreachable.

    The engine is created lazily, and an environment that sets
    ``PROCRASTINATE_POOL_MIN_SIZE=0`` no longer opens a connection when the
    Procrastinate connector starts: without this probe a deployment against an
    unreachable database would start "successfully" and then fail on every
    request. The probe checks out one connection; when pooling is enabled that
    connection stays in the pool afterwards (it counts towards ``pool_size``).
    """
    if db.engine is None:
        raise SessionFactoryNotInitializedError()

    async with db.engine.connect() as connection:
        await connection.execute(text("SELECT 1"))


async def connect_to_postgres():
    """Initialiser la connexion async à PostgreSQL."""
    logger.info("Connexion à la base de données PostgreSQL (async)...")
    try:
        settings = get_postgres_settings()

        logger.info("Pool PostgreSQL : %s", describe_postgres_pool(settings))

        db.engine = create_async_engine(
            settings.database_url,
            echo=False,
            **postgres_pool_kwargs(settings),
        )

        SQLAlchemyInstrumentor().instrument(engine=db.engine.sync_engine)

        db.session_factory = async_sessionmaker(
            db.engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )

        await check_postgres_connection()

        logger.info("Connexion réussie à la base de données (async)！")
    except Exception as e:
        logger.critical(f"Échec de la connexion à PostgreSQL : {e}")
        raise


async def get_db() -> AsyncGenerator[AsyncSession]:
    """Dépendance FastAPI : fournit une session async."""
    if db.session_factory is None or db.engine is None:
        raise SessionFactoryNotInitializedError()

    session = db.session_factory()
    try:
        yield session
    finally:
        await session.close()


def session_scope(
    factory: Callable[[], AsyncSession] | None = None,
) -> AbstractAsyncContextManager[AsyncSession]:
    """A session for code running outside FastAPI's dependency injection.

    The MCP authentication (key verifier, OAuth proxy) is called by FastMCP,
    which injects nothing: it opens its own session with ``async with
    session_scope():``. ``factory`` lets a test hand one over; the default is
    the global factory, resolved at call time, once the pool is connected.
    """
    session_factory = factory or db.session_factory
    if session_factory is None:
        raise SessionFactoryNotInitializedError()
    return session_factory()


async def close_postgres_connection():
    """Fermer proprement la connexion à PostgreSQL."""
    logger.info("Fermeture de la connexion à la base de données PostgreSQL...")
    if db.engine:
        await db.engine.dispose()
    logger.info("Connexion fermée.")
