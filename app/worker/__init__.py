"""Procrastinate integration package.

Holds the Procrastinate application, the task definitions and the worker
entrypoint. Tasks run in a dedicated worker process while jobs are deferred
from the FastAPI process (see ``app.main.app_lifespan``).
"""
