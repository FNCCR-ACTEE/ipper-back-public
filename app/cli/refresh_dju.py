"""Queue a DJU refresh on the worker now, instead of waiting for the 5th.

The job bootstraps the referential when the database has none, refreshes
the actual degree-days from Météo-France, reconciles the past year and
recomputes the site factors (``app.services.dju_refresh``). A worker must be
running to process it.
"""

import asyncio
import sys
import time

import click

from app.worker.app import procrastinate_app
from app.worker.tasks.dju_refresh import defer_dju_refresh


async def _run() -> None:
    async with procrastinate_app.open_async():
        deferred = await defer_dju_refresh(timestamp=int(time.time()))
    if deferred:
        click.echo(click.style("✅ DJU refresh queued on the worker", fg="green"))
    else:
        click.echo(click.style("ℹ️  A DJU refresh is already queued", fg="yellow"))


@click.command()
def main() -> None:
    """Queue the DJU refresh job now."""
    try:
        asyncio.run(_run())
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: could not queue the DJU refresh: {exc}", fg="red"),
            err=True,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
