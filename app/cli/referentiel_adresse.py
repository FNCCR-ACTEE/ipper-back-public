"""Manage the address referentiel from the command line.

Three passes, each backed by the service it wraps:

- ``load-bdnb``: reload ``referentiel_adresse_bdnb`` from the BDNB address
  archive (``.tar.gz``, ``.csv.gz`` or ``.csv``), through the shadow-schema
  swap; skipped when the archive ETag is the one the last succeeded run loaded
  *and* the table still holds rows, unless ``--force``;
- ``sync``: merge the national BAN file with the BDNB table and apply only what
  changed to ``referentiel_adresse``, in short batched transactions; refused
  before any write by the circuit breakers (sample table, BAN under the row
  floor, mass deletion) and a no-op when ``BAN_SYNC_ENABLED`` is false;
- ``bootstrap``: the State-0 load of an environment that has no address table
  yet: build the merged rows in a shadow table — primary key, GiST index,
  comments — and swap it into ``public``. A populated table is refused unless
  ``--force``. It is the operator action that initializes an environment, so
  it is not gated by ``BAN_SYNC_ENABLED``.

Usage::

    python -m app.cli.referentiel_adresse load-bdnb
    python -m app.cli.referentiel_adresse load-bdnb --url https://…/archive.tar.gz --min-rows 10 --force
    python -m app.cli.referentiel_adresse sync
    python -m app.cli.referentiel_adresse sync --dry-run --force --allow-mass-delete
    python -m app.cli.referentiel_adresse bootstrap --skip-bdnb --min-rows 10
"""

import asyncio
from collections.abc import Awaitable, Callable
import json
import sys
from typing import Any, NoReturn

import click
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings import get_rnb_referentiel_settings
from app.db.database import close_postgres_connection, connect_to_postgres, db
import app.services.admin_task as admin_task_service
from app.services.bdnb_adresse import (
    TASK_NAME as BDNB_TASK_NAME,
    sync_bdnb_adresse,
)
from app.services.referentiel_adresse_sync import (
    TASK_NAME as ADRESSE_TASK_NAME,
    bootstrap_referentiel_adresse,
    sync_referentiel_adresse,
)
from app.worker.app import procrastinate_app


def _fail(message: str) -> NoReturn:
    click.echo(click.style(f"ERROR: {message}", fg="red"), err=True)
    sys.exit(1)


def _progress(message: str) -> None:
    click.echo(f"... {message}", err=True)


def _echo_result(title: str, result: dict[str, Any]) -> None:
    click.echo(click.style(f"✅ {title}", fg="green"))
    click.echo(json.dumps(result, indent=2, sort_keys=True, default=str))


async def _call_service(
    task_name: str,
    call: Callable[[AsyncSession], Awaitable[dict[str, Any]]],
    *,
    open_procrastinate: bool = False,
) -> dict[str, Any]:
    """Open a session, run ``call`` recorded as an ``admin_task_run`` row.

    Recording the pass keeps the source ETag watermark shared with the
    periodic tasks and the admin endpoints, and makes a manual CLI run visible
    in ``/api/v1/admin/task-runs``. Live sync and bootstrap paths also open the
    Procrastinate connector for their cache-refresh handoff.
    """
    await connect_to_postgres()
    try:
        session_factory = db.session_factory
        if session_factory is None:
            raise RuntimeError("database session factory is not initialized")

        async def _record() -> dict[str, Any]:
            async with session_factory() as session:
                return await admin_task_service.run_recorded_task(
                    session, task_name, call
                )

        if open_procrastinate:
            async with procrastinate_app.open_async():
                return await _record()
        return await _record()
    finally:
        await close_postgres_connection()


async def _run_load_bdnb(*, url: str | None, min_rows: int | None, force: bool) -> None:
    try:
        result = await _call_service(
            BDNB_TASK_NAME,
            lambda session: sync_bdnb_adresse(
                session,
                force=force,
                url=url,
                min_rows=min_rows,
                on_progress=_progress,
            ),
        )
    except Exception as exc:
        _fail(f"BDNB address referentiel load failed: {exc}")
    _echo_result("BDNB address referentiel loaded", result)


async def _run_sync(
    *,
    dry_run: bool,
    force: bool,
    allow_mass_delete: bool,
    ban_url: str | None,
) -> None:
    if not get_rnb_referentiel_settings().ban_sync_enabled:
        _fail("the address referentiel sync is disabled: BAN_SYNC_ENABLED=false")
    try:
        result = await _call_service(
            ADRESSE_TASK_NAME,
            lambda session: sync_referentiel_adresse(
                session,
                dry_run=dry_run,
                force=force,
                allow_mass_delete=allow_mass_delete,
                url=ban_url,
                on_progress=_progress,
            ),
            open_procrastinate=not dry_run,
        )
    except Exception as exc:
        _fail(f"address referentiel sync failed: {exc}")
    if not result.get("enabled", True):
        _fail("the address referentiel sync is disabled: BAN_SYNC_ENABLED=false")
    title = (
        "Address referentiel sync (dry run) finished"
        if dry_run
        else "Address referentiel sync finished"
    )
    _echo_result(title, result)


async def _run_bootstrap(
    *,
    ban_url: str | None,
    min_rows: int | None,
    skip_bdnb: bool,
    force: bool,
) -> None:
    try:
        result = await _call_service(
            ADRESSE_TASK_NAME,
            lambda session: bootstrap_referentiel_adresse(
                session,
                url=ban_url,
                min_rows=min_rows,
                skip_bdnb=skip_bdnb,
                force=force,
                on_progress=_progress,
            ),
            open_procrastinate=True,
        )
    except Exception as exc:
        _fail(f"address referentiel bootstrap failed: {exc}")
    _echo_result("Address referentiel bootstrapped", result)


@click.group()
def main() -> None:
    """Load, synchronize or bootstrap the address referentiel."""


@main.command("load-bdnb")
@click.option(
    "--url",
    default=None,
    help="Archive URL (.tar.gz, .csv.gz or .csv); default: discover on data.gouv.fr",
)
@click.option(
    "--min-rows",
    type=click.IntRange(min=1),
    default=None,
    help=(
        "Circuit breaker floor of deduplicated rows, at least 1"
        " (default: BDNB_SYNC_MIN_ROWS)"
    ),
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Reload the archive even when its ETag is the one already loaded",
)
def load_bdnb(url: str | None, min_rows: int | None, force: bool) -> None:
    """Reload referentiel_adresse_bdnb from the BDNB address archive."""
    asyncio.run(_run_load_bdnb(url=url, min_rows=min_rows, force=force))


@main.command("sync")
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Compare and count without writing (leaves no ETag watermark)",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Merge even when the sources are the ones the last run merged",
)
@click.option(
    "--allow-mass-delete",
    is_flag=True,
    default=False,
    help="Lift the mass-deletion circuit breaker",
)
@click.option(
    "--ban-url",
    default=None,
    help="BAN file URL; default: BAN_SYNC_URL",
)
def sync(
    dry_run: bool,
    force: bool,
    allow_mass_delete: bool,
    ban_url: str | None,
) -> None:
    """Merge the BAN file with the BDNB table and apply the diff."""
    asyncio.run(
        _run_sync(
            dry_run=dry_run,
            force=force,
            allow_mass_delete=allow_mass_delete,
            ban_url=ban_url,
        )
    )


@main.command("bootstrap")
@click.option(
    "--ban-url",
    default=None,
    help="BAN file URL; default: BAN_SYNC_URL",
)
@click.option(
    "--min-rows",
    type=click.IntRange(min=1),
    default=None,
    help=(
        "Circuit breaker floor of valid BAN rows, at least 1"
        " (default: BAN_SYNC_MIN_ROWS)"
    ),
)
@click.option(
    "--skip-bdnb",
    is_flag=True,
    default=False,
    help="Merge the BAN file alone, without loading the BDNB source table",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Replace a table that already holds rows",
)
def bootstrap(
    ban_url: str | None,
    min_rows: int | None,
    skip_bdnb: bool,
    force: bool,
) -> None:
    """Build referentiel_adresse from scratch (State 0).

    The explicit operator action that initializes an environment, run before
    the daily sync takes over: it is not gated by ``BAN_SYNC_ENABLED``.
    """
    asyncio.run(
        _run_bootstrap(
            ban_url=ban_url,
            min_rows=min_rows,
            skip_bdnb=skip_bdnb,
            force=force,
        )
    )


if __name__ == "__main__":
    main()
