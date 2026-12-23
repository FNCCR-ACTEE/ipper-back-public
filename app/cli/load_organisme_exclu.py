"""Load the exclusion list of organisations into the database.

Reads the two SIREN lists of ``app/db/data/organisme_exclu`` (state services
and state operators) and upserts them into ``organisme_exclu``. Idempotent:
rerun it when a list changes. Until it has run on an environment, no
organisation is stopped at login there.
"""

import asyncio
from pathlib import Path
import sys

import click

from app.db.database import close_postgres_connection, connect_to_postgres, db
from app.services.organisme_exclu import (
    OPERATEURS_ETAT_CSV,
    SERVICES_ETAT_CSV,
    load_csv_files,
)


async def _run(services_path: Path, operateurs_path: Path) -> None:
    try:
        await connect_to_postgres()
        if db.session_factory is None:
            click.echo(
                click.style("ERROR: session factory not initialized", fg="red"),
                err=True,
            )
            sys.exit(1)
        async with db.session_factory() as session:
            counts = await load_csv_files(session, services_path, operateurs_path)
            await session.commit()
        click.echo(
            click.style(
                "✅ Exclusion list loaded: "
                f"{counts['services_etat']} state services, "
                f"{counts['operateurs_etat']} state operators",
                fg="green",
            )
        )
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: failed to load the exclusion list: {exc}", fg="red"),
            err=True,
        )
        sys.exit(1)
    finally:
        await close_postgres_connection()


@click.command()
@click.option(
    "--services",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=SERVICES_ETAT_CSV,
    show_default=True,
    help="CSV of the state services (column siren)",
)
@click.option(
    "--operateurs",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=OPERATEURS_ETAT_CSV,
    show_default=True,
    help="CSV of the state operators (column Siren)",
)
def main(services: Path, operateurs: Path) -> None:
    """Load the exclusion list (state services and state operators)."""
    asyncio.run(_run(services, operateurs))


if __name__ == "__main__":
    main()
