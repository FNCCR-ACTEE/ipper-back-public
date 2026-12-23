"""Seed a database with everything the front-end end-to-end tests need.

The e2e stack reads its reference data from the merged tables, so that data has
to be in place *before* the API starts: a process refuses to boot on empty
``referentiel_*`` tables (``check_referentiel_ready``). This
command chains the three steps the stack used to list one by one — the app
fixtures, the users, and the committed referentiel dataset — so the CI workflow,
the local setup script and the ``make`` target cannot drift apart.

Migrations are not run here: ``alembic upgrade head`` creates the tables and
stays a step of its own, before this one.

``pg_dump`` and ``pg_restore`` must be on PATH: the dataset is loaded through the
same artifact as any other sample, so this runs in the backend container like
every other ``referentiel_sample`` command.

Usage::

    python -m app.cli.load_e2e_data --force
"""

import asyncio
from pathlib import Path
import subprocess
import sys

import click
import psycopg
from pydantic import ValidationError

from app.cli.load_dev_data import run_load_dev_data
from app.core.settings import get_postgres_settings
from app.fixtures.load_users import load_users
from app.services.referentiel_sample import (
    DATASET_PATH,
    DATASET_RELATIVE_PATH,
    ReferentielSampleError,
    check_load_environment,
    database_label,
    dump_label,
    refresh_sample,
)


#: Where the dataset artifact of a run lands, when nothing else is asked for.
#: Relative, like every other sample path: it lives as long as the container.
DEFAULT_OUTPUT = Path(".local/referentiel-sample/e2e.dump")


def _step(message: str) -> None:
    click.echo(click.style(message, fg="cyan"))


def _done(message: str) -> None:
    click.echo(click.style(message, fg="green"))


@click.command()
@click.option(
    "--dataset",
    "dataset_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=DATASET_PATH,
    help=(
        "Referentiel dataset to load into public.referentiel_*"
        f" (default: {DATASET_RELATIVE_PATH})"
    ),
)
@click.option(
    "--output",
    type=click.Path(path_type=Path, dir_okay=False),
    default=DEFAULT_OUTPUT,
    show_default=True,
    help="Where to write the pg_dump artifact of the dataset",
)
@click.option(
    "--pg-dump", default=None, help="pg_dump binary to use for the dataset artifact"
)
@click.option(
    "--pg-restore", default=None, help="pg_restore binary to use for the dataset"
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help=(
        "Seed without asking. The dataset replaces public.referentiel_* of its"
        " target, so an interactive run names it and asks first; a scripted one"
        " (CI, a setup script) has nobody to answer and must pass this"
    ),
)
def load_e2e_data(
    dataset_path: Path,
    output: Path,
    force: bool,
    pg_dump: str | None,
    pg_restore: str | None,
) -> None:
    """Load the app fixtures, the users and the referentiel dataset."""
    try:
        target = get_postgres_settings().database_url
        # the load replaces public.referentiel_*: an environment that serves the
        # full dataset is refused here, before anything has been written
        check_load_environment(target)
        if not force:
            click.confirm(
                click.style(
                    "This loads the e2e fixtures and replaces"
                    f" public.referentiel_* of {database_label(target)}. Continue?",
                    fg="yellow",
                ),
                abort=True,
            )
        _load(
            target, dataset_path, output=output, pg_dump=pg_dump, pg_restore=pg_restore
        )
    except ValidationError as error:
        raise click.ClickException(
            "the DATABASE_* of .env are incomplete: this command seeds the"
            " database this environment is configured for"
        ) from error
    except (
        ReferentielSampleError,
        subprocess.CalledProcessError,
        psycopg.Error,
        OSError,
    ) as error:
        # the last step's own failures (a missing pg_dump, an unwritable
        # --output, a database that went away) are worth a message, not a
        # traceback: the step being run is the last one printed
        raise click.ClickException(str(error)) from error


def _load(
    target: str,
    dataset_path: Path,
    *,
    output: Path,
    pg_dump: str | None,
    pg_restore: str | None,
) -> None:
    """Run the three steps, in the order the e2e stack needs them."""
    _step(f"App fixtures of the e2e stack into {database_label(target)}")
    asyncio.run(run_load_dev_data(e2e=True))

    _step("Users")
    asyncio.run(load_users("update"))

    _step(f"Referentiel dataset {dataset_path}")
    outcome = refresh_sample(
        keys_from_url=target,
        output=output,
        load_into_url=target,
        from_dataset=dataset_path,
        pg_dump=pg_dump,
        pg_restore=pg_restore,
        on_progress=_step,
    )
    # a refresh told where to load always reports it: the artifact shape is
    # what a process needs to boot, so say what landed
    loaded = outcome.loaded
    if loaded is None:
        raise ReferentielSampleError(
            "the dataset was built but nothing was loaded into"
            f" {database_label(target)}: public.referentiel_* was not replaced"
        )
    _done(
        f"✅ {database_label(target)} serves public.referentiel_*: {dump_label(loaded)}"
    )


if __name__ == "__main__":
    sys.exit(load_e2e_data())
