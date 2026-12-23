"""Catch-up of the climatic data of every site: station, altitude and
adjustment factors, computed inline (IGN altitudes by batches of 500).

Run it after loading the DJU referential on a stock of sites, after a new
decree, or after a refresh of the degree-days.
"""

import asyncio
import sys

import click
from sqlalchemy import func, select

from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.models import Site
from app.services import site_climat as site_climat_service


async def recompute_all(stations: bool) -> dict:
    """Assign the stations (when ``stations``) then recompute the factors of
    every site."""
    async with db.session_factory() as session:
        counts = {
            "sites": await session.scalar(select(func.count()).select_from(Site)),
            "stations": 0,
            "facteurs": 0,
        }
        if stations:
            counts["stations"] = await site_climat_service.assign_all_stations(session)
        counts["facteurs"] = await site_climat_service.recompute_all_factors(session)
    return counts


async def _run(stations: bool) -> None:
    try:
        await connect_to_postgres()
        counts = await recompute_all(stations)
        click.echo(
            click.style(
                f"✅ {counts['sites']} sites: {counts['stations']} stations assigned, "
                f"{counts['facteurs']} factor rows",
                fg="green",
            )
        )
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: climat recompute failed: {exc}", fg="red"), err=True
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


@click.command()
@click.option(
    "--stations/--no-stations",
    default=True,
    show_default=True,
    help="Reassign the stations (IGN altitude + rule) before recomputing the factors",
)
def main(stations: bool) -> None:
    """Recompute the weather stations and adjustment factors of all sites."""
    asyncio.run(_run(stations))


if __name__ == "__main__":
    main()
