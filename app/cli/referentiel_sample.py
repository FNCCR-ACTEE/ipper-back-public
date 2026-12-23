"""Refresh the referentiel sample an environment runs on.

``refresh`` chains the three steps of a refresh in one command: export the keys
a golden application database references, build a ``pg_dump`` artifact of the
matching subset of a full referentiel source, and — when a target is given —
load that artifact into ``public.referentiel_*``. Without ``--load-into`` or
``--load-into-app`` the command stops at the artifact, which is what a release
job that only publishes it does.

The keys are written to ``keys.json`` next to the artifact, and ``--keys``
rebuilds from a saved set (geography included) without reading the golden
database again.

How much geography the artifact carries is a choice: ``--rank-by ops`` (the
default) takes the territory of the organismes publics the users have rights
on — an OP's ``emprise``, or the communes of its sites when the emprise is not
filled — most-used first. ``--op SIREN`` replaces the ranking with an explicit
list, and ``--cap-mb`` bounds how much of it is kept.

A third approach replaces the ranking altogether: ``--geojson-file PATH`` (or
``--geojson JSON`` inline) takes everything the drawn polygon covers — every
parcel, building and address inside it, on top of the closure — and **ignores
the cap**, because the point of a drawn area is to have all of it. ``--cap-mb``
is then refused rather than silently dropped.

A third kind of source serves the environment that has none at all:
``--from-dataset`` loads the dataset committed with the code
(``app/fixtures/referentiel/dataset.json``), the rows the front-end end-to-end
tests assert on, materialised in ``--keys-from`` and loaded like any other
artifact.

The load target is explicit: ``--load-into URL`` for a database named on the
command line, ``--load-into-app`` for the one this environment is configured
for (the ``DATABASE_*`` of ``.env``, which is also the default of
``--keys-from``).

A load drops ``public.referentiel_*`` of its target before it moves the new
tables in: an environment that serves the full dataset is refused outright, and
an interactive run names its target and asks first. ``--force`` skips the
question, which a scripted run (CI, a deployment job) has to do; it says yes to
the question, and nothing more — the environment allowlist is what keeps a
production target out of reach either way.

``pg_dump`` and ``pg_restore`` must be the same major version as the server, or
the dump and the restore abort. The backend image ships the PostgreSQL 18
client, so the ``make`` targets run the command in that container rather than on
the host.

Usage::

    # local development: the rows are derived from the application data and
    # loaded back into it, no full source needed
    python -m app.cli.referentiel_sample refresh --from-fixtures --load-into-app

    # the committed dataset, on an environment that has no source at all (the
    # e2e stack loads it through `python -m app.cli.load_e2e_data`)
    python -m app.cli.referentiel_sample refresh --from-dataset --load-into-app --force

    # a review application: keys from a golden database, artifact built from
    # the full source, loaded into the database this environment runs on
    # (--force: the deployment job has nobody to answer the confirmation)
    python -m app.cli.referentiel_sample refresh \\
        --keys-from "$GOLDEN_DATABASE_URL" \\
        --source-url "$REFERENTIEL_SOURCE_URL" \\
        --output .local/referentiel-sample/sample.dump \\
        --load-into-app --force

    # a whole region, taken as drawn, whatever its size
    python -m app.cli.referentiel_sample refresh \\
        --keys-from "$GOLDEN_DATABASE_URL" \\
        --source-url "$REFERENTIEL_SOURCE_URL" \\
        --geojson-file region-ile-de-france.geojson \\
        --output .local/referentiel-sample/idf.dump \\
        --load-into-app

    # later, without touching the golden database again
    python -m app.cli.referentiel_sample refresh \\
        --keys .local/referentiel-sample/keys.json \\
        --source-url "$REFERENTIEL_SOURCE_URL" \\
        --output .local/referentiel-sample/sample.dump
"""

from collections.abc import Callable
import json
from pathlib import Path
import subprocess
import sys

import click
import psycopg
from pydantic import ValidationError
from sqlalchemy.exc import ArgumentError

from app.core.settings import get_postgres_settings
from app.services.referentiel_sample import (
    DATASET_PATH,
    DATASET_RELATIVE_PATH,
    DEFAULT_SPARE_CAP_BYTES,
    RANK_BY_CHOICES,
    RANK_BY_GEOJSON,
    RANK_BY_OPS,
    WORK_SCHEMA,
    GeoJSONFilter,
    ReferentielSampleError,
    check_load_environment,
    check_source_options,
    database_label,
    dump_label,
    human_size,
    parse_geojson,
    read_geojson,
    refresh_sample,
)


MIB = 1024**2

#: The cap a refresh applies when nothing else is asked for, in MiB — the
#: default the ``--cap-mb`` help shows. The option itself has no default, so
#: that "the user typed a cap" can be told from "no cap was given": a geojson
#: geography and a local source refuse one, even at its default value.
DEFAULT_CAP_MB = DEFAULT_SPARE_CAP_BYTES // MIB

#: Where a refresh writes its artifact when nothing else is asked for.
DEFAULT_OUTPUT = Path(".local/referentiel-sample/sample.dump")


def _geojson_filter(inline: str | None, path: Path | None) -> GeoJSONFilter | None:
    """The drawn area of ``--geojson``/``--geojson-file``, read once.

    The two spellings are exclusive: a filter is one area, and two of them would
    mean one silently wins. The polygon is normalised and validated here, so a
    bad export fails before any database is opened (see
    :func:`~app.services.referentiel_sample.parse_geojson`).
    """
    if inline is not None and path is not None:
        raise ReferentielSampleError(
            "--geojson and --geojson-file are exclusive: give the filter inline,"
            " or in a file"
        )
    if path is not None:
        return read_geojson(path)
    if inline is not None:
        try:
            payload = json.loads(inline)
        except json.JSONDecodeError as error:
            raise ReferentielSampleError(
                f"--geojson is not valid JSON: {error}"
            ) from error
        return parse_geojson(payload, label="inline --geojson")
    return None


def _run(action: Callable[[], None]) -> None:
    """Run a command body, turning the known failures into a clean exit code."""
    try:
        action()
    except ReferentielSampleError as error:
        raise click.ClickException(str(error)) from error
    except (OSError, psycopg.Error) as error:
        raise click.ClickException(str(error)) from error
    except (json.JSONDecodeError, ArgumentError) as error:
        # a mistyped URL or a hand-edited keys/coverage file: say what is wrong
        # instead of showing a traceback
        raise click.ClickException(str(error)) from error
    except ValidationError as error:
        # no complete DATABASE_* configuration: the settings are only read when
        # the command needs the database of .env
        raise click.ClickException(
            "the DATABASE_* of .env are incomplete: pass --keys-from and"
            " --load-into instead"
        ) from error
    except subprocess.CalledProcessError as error:
        program = Path(error.cmd[0]).name if error.cmd else "command"
        raise click.ClickException(
            f"{program} exited with code {error.returncode}: see its output above"
        ) from error


def _step(message: str) -> None:
    click.echo(click.style(message, fg="cyan"))


def _done(message: str) -> None:
    click.echo(click.style(message, fg="green"))


@click.group()
def referentiel_sample() -> None:
    """Refresh the geographic reference sample of an environment."""


@referentiel_sample.command("refresh")
@click.option(
    "--keys-from",
    "keys_from_url",
    default=None,
    help="Golden application database to read the keys from (default: the DATABASE_* of .env)",
)
@click.option(
    "--source-url",
    default=None,
    help=(
        "Full referentiel database to build from: the data team's `referentiel`"
        " schema or the merged referentiel_* tables (required, unless"
        " --from-fixtures or --from-dataset, which read no source at all)"
    ),
)
@click.option(
    "--output",
    type=click.Path(path_type=Path, dir_okay=False),
    default=DEFAULT_OUTPUT,
    show_default=True,
    help="Where to write the pg_dump artifact",
)
@click.option(
    "--coverage",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Where to write coverage.json (default: next to the artifact)",
)
@click.option(
    "--load-into",
    "load_into_url",
    default=None,
    help="Database to load the artifact into (default: stop at the artifact)",
)
@click.option(
    "--load-into-app",
    is_flag=True,
    default=False,
    help="Load the artifact into the database of .env (the default of --keys-from)",
)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help=(
        "Load without asking for confirmation. The load replaces"
        " public.referentiel_* of its target, so an interactive run asks first;"
        " a scripted one (CI, a deployment job) has nobody to answer and must"
        " pass this"
    ),
)
@click.option(
    "--keys",
    "keys_path",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help=(
        "Rebuild from a saved key set, geography included, instead of exporting"
        " one (a refresh writes keys.json next to the artifact); the ranking"
        " options are then ignored, and a filter is refused"
    ),
)
@click.option(
    "--from-fixtures",
    is_flag=True,
    default=False,
    help=(
        "Derive the local dataset from the application rows instead of a full"
        " source; it has no geography to rank, so --rank-by/--op/--op-emprise/"
        " --geojson/--cap-mb do not apply"
    ),
)
@click.option(
    "--from-dataset",
    "dataset_path",
    is_flag=False,
    flag_value=str(DATASET_PATH),
    default=None,
    type=click.Path(path_type=Path, dir_okay=False),
    help=(
        "Load the dataset committed with the code instead of building from a"
        f" source (default: {DATASET_RELATIVE_PATH} when the option is given"
        " without a value); it is materialised in --keys-from and loaded where"
        " asked, and"
        " has no geography to rank, so --rank-by/--op/--op-emprise/--geojson/"
        " --cap-mb do not apply"
    ),
)
@click.option(
    "--rank-by",
    type=click.Choice(RANK_BY_CHOICES),
    default=None,
    show_default="ops, or geojson with a filter",
    help=(
        f"{RANK_BY_OPS}: the emprise (or the communes of the sites) of the"
        " organismes publics the users have rights on, most-used first;"
        f" {RANK_BY_GEOJSON}: everything the polygon of --geojson/--geojson-file"
        " covers, without a cap (implied by those two options)"
    ),
)
@click.option(
    "--op",
    "ops",
    multiple=True,
    metavar="SIREN",
    help=(
        "Take this organisme public instead of ranking them (repeatable, keeps"
        " the order given); needs --rank-by ops, the default"
    ),
)
@click.option(
    "--op-emprise/--no-op-emprise",
    default=True,
    show_default=True,
    help=(
        "Take an OP through its emprise or its bbox when the data team filled"
        " one, and through the communes of its sites otherwise"
        " (--no-op-emprise always takes the communes); ops ranking only"
    ),
)
@click.option(
    "--geojson",
    "geojson_text",
    default=None,
    metavar="JSON",
    help=(
        "Take every parcel, building and address inside this GeoJSON area, on"
        " top of the closure, and ignore --cap-mb (inline JSON: a Feature, a"
        " FeatureCollection or a Polygon)"
    ),
)
@click.option(
    "--geojson-file",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    metavar="PATH",
    help=(
        "Take the same drawn area from a GeoJSON file, and ignore --cap-mb"
        " (the polygon is kept in keys.json, so --keys reproduces it)"
    ),
)
@click.option(
    "--cap-mb",
    type=click.IntRange(min=0),
    default=None,
    show_default=DEFAULT_CAP_MB,
    metavar="INTEGER",
    help=(
        "Ceiling of the spare geography (the areas), in MiB; a single area above"
        " it leaves the artifact with the closure only, and says so. A geojson"
        " filter is never capped, and refuses an explicit cap"
    ),
)
@click.option(
    "--schema",
    default=WORK_SCHEMA,
    show_default=True,
    help="Working schema of the build and of the load (ours to drop; never `referentiel`)",
)
@click.option("--pg-dump", default=None, help="pg_dump binary to use")
@click.option("--pg-restore", default=None, help="pg_restore binary to use")
def refresh_command(
    keys_from_url: str | None,
    source_url: str | None,
    output: Path,
    coverage: Path | None,
    load_into_url: str | None,
    load_into_app: bool,
    force: bool,
    keys_path: Path | None,
    from_fixtures: bool,
    dataset_path: Path | None,
    rank_by: str | None,
    ops: tuple[str, ...],
    op_emprise: bool,
    geojson_text: str | None,
    geojson_file: Path | None,
    cap_mb: int | None,
    schema: str,
    pg_dump: str | None,
    pg_restore: str | None,
) -> None:
    """Export the keys, build the artifact, and load it where asked."""

    def _refresh() -> None:
        geojson = _geojson_filter(geojson_text, geojson_file)
        # a drawn area is uncapped; otherwise the cap is the option, or the
        # default one the help shows. These are the bytes refresh_sample
        # receives, so that what is judged here is what it will be given.
        if geojson is not None:
            cap_bytes = None
        else:
            cap_bytes = DEFAULT_SPARE_CAP_BYTES if cap_mb is None else cap_mb * MIB
        # what a local source cannot do with these options is decided once, by
        # check_source_options: this command and `load_e2e_data` both go through
        # it, and running it here refuses an impossible refresh before the
        # question a load asks and before anything is written. cap_given is the
        # one thing the bytes cannot carry: --cap-mb typed at its default value
        # is still an option the user gave.
        check_source_options(
            source_url=source_url,
            keys_path=keys_path,
            from_fixtures=from_fixtures,
            from_dataset=dataset_path,
            rank_by=rank_by,
            ops=ops,
            op_emprise=op_emprise,
            geojson=geojson,
            cap_bytes=cap_bytes,
            cap_given=cap_mb is not None,
        )
        # the geography asked for: a drawn area replaces the ranking, so the
        # ranking is resolved here rather than left to the default of the option
        # (which is why --rank-by has none: it cannot be told from an explicit
        # --rank-by ops when a filter is given)
        geography = rank_by or RANK_BY_OPS
        if geojson is not None:
            if geography != RANK_BY_GEOJSON and rank_by is not None:
                raise ReferentielSampleError(
                    "a geojson filter replaces the geography: it does not go"
                    f" with --rank-by {geography}"
                )
            if ops or not op_emprise:
                raise ReferentielSampleError(
                    "a geojson filter replaces the geography: --op and"
                    " --op-emprise pick organismes publics, they do not apply"
                )
            if cap_mb is not None:
                # the approach is defined as uncapped: a cap given on purpose
                # must not be dropped in silence (a value equal to the default
                # counts: the user typed it)
                raise ReferentielSampleError(
                    "the geojson filter takes everything it covers: --cap-mb does"
                    " not apply — drop it, or drop the filter"
                )
            if keys_path is not None:
                # one geography per refresh, decided where the keys are exported:
                # a filter on top of a key set would be dropped in silence, and
                # the key set's geography may well be a capped one
                raise ReferentielSampleError(
                    "--keys reuses the geography of the key set: drop --keys, or"
                    " export the keys again with --geojson/--geojson-file, which"
                    " writes the polygon into the new keys.json"
                )
            geography = RANK_BY_GEOJSON
        elif geography == RANK_BY_GEOJSON:
            if keys_path is not None:
                # --keys carries the geography with it, so --geojson is refused
                # above: pointing the user at it would be a dead end
                raise ReferentielSampleError(
                    "--keys takes the geography of the key set: drop --rank-by"
                    " geojson, or drop --keys to draw a new area"
                )
            raise ReferentielSampleError(
                "the geojson geography takes its polygon from a filter: give one"
                " (--geojson JSON, --geojson-file PATH), or pick another ranking"
            )
        if load_into_app and load_into_url is not None:
            raise ReferentielSampleError(
                "--load-into and --load-into-app are exclusive: name the target"
                " database, or load into the one this environment is configured"
                " for"
            )
        # the database this environment is configured for is the default source
        # of the keys and the target of --load-into-app: read only when one of
        # the two needs it, so a refresh that names both URLs runs anywhere
        application_url = (
            get_postgres_settings().database_url
            if keys_from_url is None or load_into_app
            else None
        )
        target = application_url if load_into_app else load_into_url
        if target is None and force:
            raise ReferentielSampleError(
                "--force answers the confirmation of a load: without"
                " --load-into/--load-into-app the command only builds the"
                " artifact and replaces nothing"
            )
        if target is not None:
            # the load drops the current tables before moving the new ones in:
            # the environments that do not run on a sample are refused here, and
            # an interactive run names its target and asks before spending the
            # build
            check_load_environment(target)
            if not force:
                click.confirm(
                    click.style(
                        "This replaces public.referentiel_* of"
                        f" {database_label(target)}. Continue?",
                        fg="yellow",
                    ),
                    abort=True,
                )
        outcome = refresh_sample(
            keys_from_url=keys_from_url or application_url,
            source_url=source_url,
            output=output,
            load_into_url=target,
            keys_path=keys_path,
            coverage_path=coverage,
            cap_bytes=cap_bytes,
            # None when nothing was asked for: the service resolves the default,
            # and a reused key set can then tell what was actually asked for
            rank_by=(RANK_BY_GEOJSON if geojson is not None else rank_by),
            ops=ops,
            op_emprise=op_emprise,
            geojson=geojson,
            schema=schema,
            from_fixtures=from_fixtures,
            from_dataset=dataset_path,
            pg_dump=pg_dump,
            pg_restore=pg_restore,
            on_progress=_step,
        )
        if outcome.keys_exported and outcome.keys is not None:
            counts = outcome.keys.counts
            _done(
                f"✅ {outcome.keys_path}: {counts['parcelle_references']} parcel"
                f" references, {counts['rnb_ids']} RNB ids,"
                f" {counts['adresse_keys']} addresses,"
                f" {counts['areas']} areas ranked by {outcome.keys.rank_by}"
            )
        _done(
            f"✅ {output}"
            f" ({human_size(outcome.coverage['artifact']['size_bytes'])}):"
            f" {dump_label(outcome.counts)}"
        )
        _done(f"✅ {outcome.coverage_path} describes what it contains")
        if target is None:
            _done(
                "ℹ️  No --load-into/--load-into-app: the artifact is ready to be"
                " carried away"
            )
            return
        # a refresh told where to load always reports it: a target without a
        # count is a load that did not happen, not a run that stopped at the
        # artifact
        loaded = outcome.loaded
        if loaded is None:
            raise ReferentielSampleError(
                "the artifact was built but nothing was loaded into"
                f" {database_label(target)}"
            )
        _done(
            f"✅ {database_label(target)} serves public.referentiel_*:"
            f" {dump_label(loaded)}"
        )

    _run(_refresh)


if __name__ == "__main__":
    sys.exit(referentiel_sample())
