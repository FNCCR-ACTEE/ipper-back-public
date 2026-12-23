"""Load dev data command for loading development fixtures.

This command loads example development data from YAML fixtures into the database.
It performs the same actions as the Makefile target 'load-dev-data'.
"""

import asyncio
import concurrent.futures
import sys

import click
from sqlalchemy import text

from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.fixtures.load import load_fixture


fixtures = [
    "organisme_public.yaml",
    "adresses.yaml",
    "sites.yaml",
    "site_parcelles.yaml",
    "batiments.yaml",
    "batiment_rnb.yaml",
    "pdl.yaml",
    "distribution_pdl.yaml",
    "consommation_pdl.yaml",
    "consommation_eau.yaml",
    "consommation_vehicule.yaml",
    "consommation_eclairage_public.yaml",
    "consentement_collecte.yaml",
]

fixtures_e2e = [
    "organisme_public.yaml",
    "adresses.yaml",
]


@click.command()
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Force loading data even if it may already exist (use with caution)",
)
@click.option(
    "--e2e",
    is_flag=True,
    default=False,
    help="Load only e2e fixtures (organisme_public, adresses)",
)
def load_dev_data(force: bool, e2e: bool) -> None:
    """Load development fixtures into the database.

    This command loads example development data from YAML fixtures into the database.
    """
    if not force:
        click.confirm(
            click.style(
                "This will load development fixtures into the database. Continue?",
                fg="yellow",
            ),
            abort=True,
        )

    coro = run_load_dev_data(e2e=e2e)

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


async def run_load_dev_data(e2e: bool = False) -> None:
    """Load the committed app fixtures, committing them as it goes.

    The e2e dataset chains this with the users and the referentiel dataset
    (``app.cli.load_e2e_data``), so it is importable rather than only reachable
    through the command line.
    """
    try:
        # Connect to database
        await connect_to_postgres()

        # Get async session
        if db.session_factory is None:
            click.echo(
                click.style(
                    "ERROR: Database session factory not initialized", fg="red"
                ),
                err=True,
            )
            sys.exit(1)

        selected_fixtures = fixtures_e2e if e2e else fixtures

        async with db.session_factory() as session:
            label = "e2e" if e2e else "development"
            click.echo(click.style(f"Loading {label} fixtures...", fg="blue"))

            for fixture in selected_fixtures:
                if fixture == "distribution_pdl.yaml":
                    # Override any rows backfilled by migration 2026_05_05_2159
                    # step 3 from the legacy `pdl_distribution_batiments` table
                    # restored from a backup. The fixture is the canonical dev
                    # dataset; wiping first ensures the explicit YAML UUIDs do
                    # not collide on (pdl_id, batiment_id) with the random
                    # `gen_random_uuid()` rows produced by the backfill.
                    await session.execute(text("TRUNCATE distribution_pdl"))
                click.echo(
                    click.style(f"  Loading {fixture}...", fg="cyan"),
                    err=False,
                )
                await load_fixture(session, fixture)
                click.echo(
                    click.style(f"    ✓ {fixture} loaded", fg="green"),
                    err=False,
                )

            await session.commit()

        click.echo(
            click.style("✅ Development data loaded successfully!", fg="green"),
            err=True,
        )

    except Exception as e:
        click.echo(
            click.style(f"ERROR: Failed to load dev data: {e}", fg="red"),
            err=True,
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


if __name__ == "__main__":
    load_dev_data()
