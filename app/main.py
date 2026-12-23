"""
main.py

Point d'entrée principal de l'application FastAPI.

"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import create_app
from app.core.settings import get_audit_settings
from app.db.audit import enable_sql_audit
from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.services.referentiel import check_referentiel_ready
from app.worker.app import procrastinate_app


@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    try:
        # Inside the ``try``: a failed connection probe still creates the
        # engine, which the ``finally`` below disposes.
        await connect_to_postgres()

        # Validate database engine initialization
        if db.engine is None:
            raise RuntimeError("Database engine initialization failed")

        # Log SQL audit listeners registration (listeners auto-registered at import time)
        audit_settings = get_audit_settings()
        if audit_settings.sql_http_logs:
            enable_sql_audit(db.engine.sync_engine)

        # Refuse to serve from unreadable or empty referentiel tables
        await check_referentiel_ready()

        # Open the Procrastinate connector so HTTP handlers can defer jobs without
        # blocking the response. The worker runs in its own process.
        async with procrastinate_app.open_async():
            yield
    finally:
        # Also reached when a startup guard refuses to boot: the pool the
        # previous step opened is disposed instead of being abandoned with the
        # process.
        await close_postgres_connection()


ipper = create_app(app_lifespan)
