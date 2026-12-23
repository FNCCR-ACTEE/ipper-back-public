"""Fill dev databases with Enedis consumption data through the mock pipeline.

Defers one full-history Enedis backfill per organisme public holding an
active ``enedis`` collection consent — the exact production path (worker
task fan-out → SGE wrapper → ``upsert_from_api``), except the SGE calls are
served by the deterministic mock. The Procrastinate worker must be running
for the deferred jobs to execute.

Guard: the command refuses to run unless ``ENEDIS_SGE_MOCK_ENABLED`` is
true, so it can never trigger real SGE traffic (or run against production,
where the mock is always disabled).

Performs the same actions as the Makefile target 'fill-conso-data'.
"""

import asyncio
import concurrent.futures
import sys

import click

from app.core.settings import get_enedis_sge_settings
from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.services.enedis_sync import defer_mock_conso_backfills
from app.worker.app import procrastinate_app


@click.command()
@click.option(
    "--op-id",
    "op_ids",
    multiple=True,
    help="Restrict to these OP ids (repeatable). Default: every OP with an "
    "active Enedis consent.",
)
def fill_conso_data(op_ids: tuple[str, ...]) -> None:
    """Backfill mock Enedis consumptions for consented OPs (dev helper)."""
    if not get_enedis_sge_settings().mock_enabled:
        click.echo(
            click.style(
                "ERROR: ENEDIS_SGE_MOCK_ENABLED is false. This command only "
                "runs against the SGE mock — enable it (and restart the "
                "backend/worker) before filling dev data.",
                fg="red",
            ),
            err=True,
        )
        sys.exit(1)

    coro = _run_fill_conso_data(op_ids)

    # Check if we're in a running event loop
    try:
        _ = asyncio.get_running_loop()
        # We're in an event loop - use ThreadPoolExecutor
        with concurrent.futures.ThreadPoolExecutor() as executor:
            future = executor.submit(asyncio.run, coro)
            future.result()  # Wait for completion
    except RuntimeError:
        # No event loop running, use asyncio.run()
        asyncio.run(coro)


async def _run_fill_conso_data(op_ids: tuple[str, ...]) -> None:
    """Defer one full-history backfill per consented OP asynchronously."""
    try:
        await connect_to_postgres()

        if db.session_factory is None:
            click.echo(
                click.style(
                    "ERROR: Database session factory not initialized", fg="red"
                ),
                err=True,
            )
            sys.exit(1)

        # The CLI runs outside the API lifespan, so it must open the
        # Procrastinate connector itself before deferring.
        async with db.session_factory() as session:
            async with procrastinate_app.open_async():
                result = await defer_mock_conso_backfills(session, list(op_ids) or None)

        deferred = result["deferred_op_ids"]
        already_queued = result["already_queued_op_ids"]

        if not deferred and not already_queued:
            click.echo(
                click.style(
                    "No OP with an active Enedis consent matches — nothing to defer.",
                    fg="yellow",
                )
            )
            return

        for op_id in deferred:
            click.echo(click.style(f"  ✓ OP {op_id} backfill queued", fg="green"))
        for op_id in already_queued:
            click.echo(
                click.style(f"  - OP {op_id} already queued (skipped)", fg="yellow")
            )

        click.echo(
            click.style(
                "✅ Backfills queued. The worker will fill consommation_pdl "
                "shortly (PDL jobs are spaced by a few seconds).",
                fg="green",
            ),
            err=True,
        )

    except Exception as e:
        click.echo(
            click.style(f"ERROR: Failed to fill conso data: {e}", fg="red"),
            err=True,
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


if __name__ == "__main__":
    fill_conso_data()
