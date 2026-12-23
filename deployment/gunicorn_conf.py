"""Gunicorn configuration for the API image.

The number of worker processes is read from the standard ``WEB_CONCURRENCY``
environment variable (set per environment in ``deployment/env/*.env.enc.yaml``),
defaulting to 4 — the value the image used before it became configurable.

Why it matters: every gunicorn worker runs its own SQLAlchemy pool and its own
Procrastinate connector pool (pools live in the process memory), so the worker
count directly multiplies the application's Postgres connection footprint.

Usage (see the Dockerfiles):

    gunicorn -c gunicorn_conf.py app.main:ipper
"""

import os


bind = "0.0.0.0:80"
# uvicorn_worker, not the uvicorn.workers module: the latter is deprecated and
# warns on every worker start (https://github.com/Kludex/uvicorn-worker).
worker_class = "uvicorn_worker.UvicornWorker"

DEFAULT_WORKERS = 4


def _resolve_workers() -> int:
    """Worker count from WEB_CONCURRENCY.

    Refuses a zero/negative count: gunicorn would start a master with no worker
    at all, i.e. an API that answers nothing while looking "up" to the deploy
    healthcheck.
    """
    configured = os.environ.get("WEB_CONCURRENCY", "").strip()
    if not configured:
        return DEFAULT_WORKERS
    try:
        workers = int(configured)
    except ValueError:
        raise ValueError(
            f"WEB_CONCURRENCY must be an integer, got {configured!r}"
        ) from None
    if workers < 1:
        raise ValueError(f"WEB_CONCURRENCY must be >= 1, got {workers}")
    return workers


workers = _resolve_workers()
