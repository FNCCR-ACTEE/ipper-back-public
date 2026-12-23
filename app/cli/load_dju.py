"""Load the DJU referential into the database.

Reads the workbooks of ``app/db/data/dju`` produced by ``scripts/dju``
(annexe III stations with their frozen 2001-2020 normal and actual monthly
degree-days, and the loi littoral communes) and upserts them. Idempotent:
rerun it after a new decree or a new workbook. The monthly refresh task of
the worker does the same on its first run when the referential is empty.
"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
import sys

import click

from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.services.dju_referentiel import (
    COASTAL_WORKBOOK,
    STATIONS_WORKBOOK,
    load_workbooks,
)


async def _run(stations_path: Path, coastal_path: Path) -> None:
    try:
        await connect_to_postgres()
        if db.session_factory is None:
            click.echo(
                click.style("ERROR: session factory not initialized", fg="red"),
                err=True,
            )
            sys.exit(1)
        async with db.session_factory() as session:
            counts = await load_workbooks(
                session, datetime.now(UTC), stations_path, coastal_path
            )
            await session.commit()
        click.echo(
            click.style(
                "✅ DJU referential loaded: "
                f"{counts['stations']} stations, {counts['normales']} normals, "
                f"{counts['mensuels']} monthly values, {counts['communes']} communes",
                fg="green",
            )
        )
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: failed to load the DJU referential: {exc}", fg="red"),
            err=True,
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


@click.command()
@click.option(
    "--stations",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=STATIONS_WORKBOOK,
    show_default=True,
    help="Workbook with the stations, dju_normale and dju_mensuel sheets",
)
@click.option(
    "--communes",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=COASTAL_WORKBOOK,
    show_default=True,
    help="Workbook with the loi littoral communes sheet",
)
def main(stations: Path, communes: Path) -> None:
    """Load the DJU referential (stations, normals, actuals, coastal communes)."""
    asyncio.run(_run(stations, communes))


if __name__ == "__main__":
    main()
