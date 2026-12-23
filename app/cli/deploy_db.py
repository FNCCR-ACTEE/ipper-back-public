"""Deployment database commands.

Commands used by the GitHub Actions deployment pipeline:

- ``check``: exit 0 when the database alembic revision is compatible with the
  migrations embedded in the image, 2 when it is not.
- ``restore``: drop the public schema and reload the latest backup
  embedded in the image (``app/db/backups/*.sql.gz``).
- ``migrate``: check, restore the backup on mismatch when allowed
  (``DB_RESET_ON_MISMATCH=true``), then run ``alembic upgrade head``.
- ``sanitize``: rewrite a pg_dump plain-SQL file, removing extension-owned DDL
  that restricted deployment roles cannot execute; with ``--require-anonymized``
  it also refuses a dump holding an e-mail address outside @example.org.

Deployment environments (e.g. develop) run PostgreSQL with a non-superuser role
and a server-managed PostGIS install. The backups are produced on superuser
local images where legacy PostGIS objects leak into the dump outside of any
extension membership; those statements cannot be replayed there, so they are
stripped at restore time (see :meth:`sanitize_backup_payload`) and no longer
dumped at all since ``make backup-db`` routes generation through it too.
"""

from dataclasses import dataclass
import gzip
import os
from pathlib import Path
import re
import subprocess
import sys

from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import RevisionError
from alembic.util.exc import CommandError
import click
from sqlalchemy import create_engine, text

from app.core.settings import get_postgres_settings


EXIT_OK = 0
EXIT_ERROR = 1
EXIT_MISMATCH = 2

BACKUP_DIR = Path(__file__).resolve().parents[1] / "db" / "backups"
MIGRATIONS_DIR = Path(__file__).resolve().parents[1] / "migrations"

# ---------------------------------------------------------------------------
# Backup sanitization (extension-owned DDL that restricted roles cannot run)
# ---------------------------------------------------------------------------

# pg_dump writes every object after a three-line banner comment:
#     --
#     -- Name: <name>; Type: <TYPE>; Schema: public; Owner: -
#     --
# Table-data sections use "-- Data for Name: ..." instead of "-- Name:".
# The leading bare ``--`` line is optional so the same pattern can be used
# against a raw header line (object-boundary detection) or a whole object
# segment (classification).
_OBJECT_HEADER_RE = re.compile(
    rb"^(?:--\n)?-- (?:Data for )?Name: (?P<name>[^;]+); "
    rb"Type: (?P<type>[A-Z ]+); Schema: (?P<schema>[^;]+);"
)

# C-language functions are provided by the extension owning them (PostGIS);
# creating them requires USAGE on language c, reserved to superusers.
_C_LANGUAGE_RE = re.compile(rb"\bLANGUAGE\s+c\b")

_EXTENSION_COMMENT_RE = re.compile(rb"^COMMENT ON EXTENSION ", re.MULTILINE)

# Operator families/classes shipped by postgis with kernel-C support procs;
# CREATE OPERATOR CLASS additionally requires superuser. The app's GIST
# indexes do not pin an opclass name, the server picks its default one.
_OPERATOR_ZOMBIE_NAMES = (
    b"gist_geometry_ops",
    b"gist_geometry_ops_nd",
    b"gist_geography_ops",
)

# PostGIS legacy-compatibility helpers observed leaking into pg_dump output
# outside the extension membership on the backup-producing image. Nothing in
# IPPER calls those signatures (the ORM uses the canonical ST_* functions),
# so dropping them is lossless and avoids conflicts with genuine extension
# members on differently-packaged targets. Signature spaces are stripped
# before comparison to stay insensitive to pg_dump formatting drift.
_LEGACY_FUNCTION_NAMES = frozenset(
    name.replace(b" ", b"")
    for name in (
        b"asbinary(public.geometry)",
        b"asbinary(public.geometry, text)",
        b"astext(public.geometry)",
        b"estimated_extent(text, text)",
        b"estimated_extent(text, text, text)",
        b"geomfromtext(text)",
        b"geomfromtext(text, integer)",
        b"ndims(public.geometry)",
        b"setsrid(public.geometry, integer)",
        b"srid(public.geometry)",
        b"st_asbinary(text)",
        b"st_astext(bytea)",
    )
)

# Extension-owned tables whose pg_dumped COPY blocks still require write
# rights on them at restore time (e.g. an empty spatial_ref_sys payload on
# environments where postgis was installed by another role).
_EXTENSION_OWNED_DATA_TABLES = (b"spatial_ref_sys",)


@dataclass
class SanitizeReport:
    """Counters of statements removed from a dump by sanitization."""

    extension_functions: int = 0
    operator_families: int = 0
    extension_comments: int = 0
    extension_data_blocks: int = 0

    @property
    def removed(self) -> int:
        return sum(
            (
                self.extension_functions,
                self.operator_families,
                self.extension_comments,
                self.extension_data_blocks,
            )
        )

    def summary(self) -> str:
        parts = [
            f"{count} {label}"
            for count, label in (
                (self.extension_functions, "extension/leftover function(s)"),
                (self.operator_families, "operator family/class(es)"),
                (self.extension_comments, "COMMENT ON EXTENSION"),
                (self.extension_data_blocks, "extension data block(s)"),
            )
            if count
        ]
        return ", ".join(parts) if parts else "nothing"


def _iter_dump_objects(payload: bytes) -> list[bytes]:
    """Split a plain pg_dump payload into object segments.

    Segments start at each ``-- Name: ...`` / ``-- Data for Name: ...`` banner
    triplet emitted by pg_dump. Anything before the first banner (the
    ``\\restrict`` token and SET preamble) forms an initial untagged segment.
    Data rows inside COPY blocks never reproduce the exact banner grammar, so
    a segment covers one full object definition plus its trailing blanks.
    """
    lines = payload.splitlines(keepends=True)
    segments: list[list[bytes]] = []
    current: list[bytes] = []
    index = 0
    total = len(lines)
    while index < total:
        if (
            lines[index] == b"--\n"
            and index + 2 < total
            and _OBJECT_HEADER_RE.match(lines[index + 1]) is not None
            and lines[index + 2] == b"--\n"
        ):
            # Banner triplet found: everything accumulated so far belongs to
            # the previous object (or the file preamble for the first one).
            segments.append(current)
            current = []
        current.append(lines[index])
        index += 1
    if current:
        segments.append(current)
    return [b"".join(segment) for segment in segments]


def _object_is_extension_owned(segment: bytes) -> bool:
    """Whether one dump segment contains restricted-role-hostile DDL."""
    match = _OBJECT_HEADER_RE.match(segment)
    kind = match.group("type") if match else None

    if kind == b"FUNCTION":
        # Any LANGUAGE c function is extension-owned by construction (only
        # superusers can create those); the named legacy helpers cover the
        # sql/plpgsql leftovers pg_dump cannot attribute to the extension.
        if _C_LANGUAGE_RE.search(segment):
            return True
        name = match.group("name").replace(b" ", b"") if match else b""
        return name in _LEGACY_FUNCTION_NAMES
    if kind in (b"OPERATOR FAMILY", b"OPERATOR CLASS"):
        name = match.group("name").strip() if match else b""
        return any(zombie in name for zombie in _OPERATOR_ZOMBIE_NAMES)
    if kind == b"TABLE DATA":
        name = match.group("name").strip() if match else b""
        return any(table in name for table in _EXTENSION_OWNED_DATA_TABLES)
    if kind == b"COMMENT" and _EXTENSION_COMMENT_RE.search(segment):
        return True
    return False


def sanitize_backup_payload(payload: bytes) -> tuple[bytes, SanitizeReport]:
    """Strip DDL owned by installed extensions from a pg_dump payload.

    Deployment targets run PostgreSQL as a non-superuser role on top of a
    server-managed extension set. pg_dump snapshots of the local environment
    carry categories of objects such roles cannot replay:

    - PostGIS legacy helpers living *outside* the extension membership in the
      source database (zombies): the ``LANGUAGE c`` aliases raise
      ``permission denied for language c``, the leftover GIST operator family
      needs superuser rights to recreate, ``COMMENT ON EXTENSION`` requires
      extension ownership and copying ``spatial_ref_sys`` requires write
      access to it.
    - For the same conflict-avoidance reason the legacy text/bytea converters
      go too: IPPER only ever calls the canonical ST_* signatures the
      extension itself provides.

    Everything else passes through unchanged, byte for byte: the bare
    ``CREATE SCHEMA public;`` stays so restores can rebuild from an empty
    schema like ``scripts/restore-db.sh`` does locally, and procrastinate's
    PL/pgSQL queue functions stay because nothing recreates them transparently
    outside migration 2026_07_06_1000 (plpgsql needs no special grant).
    """
    report = SanitizeReport()
    kept: list[bytes] = []
    for segment in _iter_dump_objects(payload):
        if not segment.strip(b"\n"):
            kept.append(segment)  # inter-object blank spacing
            continue
        if _object_is_extension_owned(segment):
            header = _OBJECT_HEADER_RE.match(segment)
            kind = header.group("type") if header else None
            if kind == b"FUNCTION":
                report.extension_functions += 1
            elif kind in (b"OPERATOR FAMILY", b"OPERATOR CLASS"):
                report.operator_families += 1
            elif kind == b"COMMENT":
                report.extension_comments += 1
            elif kind == b"TABLE DATA":
                report.extension_data_blocks += 1
            continue
        kept.append(segment)
    return b"".join(kept), report


# ---------------------------------------------------------------------------
# Anonymization guard (the tracked dump must not carry real e-mail addresses)
# ---------------------------------------------------------------------------

# Only domain allowed in a committed dump: app/db/anonymize_dump.sql rewrites
# every address to it, so anything else means personal data slipped through.
ANONYMIZED_EMAIL_DOMAIN = b"example.org"

_EMAIL_RE = re.compile(
    rb"[A-Za-z0-9._%+-]+@(?P<domain>[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,})"
)


def find_non_anonymized_emails(payload: bytes) -> list[str]:
    """Return the distinct e-mail addresses of a dump outside the test domain."""
    found = {
        match.group(0).decode()
        for match in _EMAIL_RE.finditer(payload)
        if match.group("domain").lower() != ANONYMIZED_EMAIL_DOMAIN
    }
    return sorted(found)


def script_directory() -> ScriptDirectory:
    """Return the alembic ScriptDirectory for the migrations in this image."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return ScriptDirectory.from_config(config)


def db_revision_matches(
    script: ScriptDirectory, current_heads: tuple[str, ...]
) -> bool:
    """Whether the database current revision can be upgraded to the code head.

    An empty ``current_heads`` means the database has no ``alembic_version``
    table yet (fresh database): migrations will create the schema from
    scratch, so the revisions are considered compatible.

    When the migration graph has several heads, the mismatch is a branch
    problem that restoring the database cannot fix: let ``alembic upgrade
    head`` fail with its own error instead.
    """
    if not current_heads:
        return True

    heads = script.get_heads()
    if len(heads) != 1:
        return True

    head = heads[0]
    try:
        for current in current_heads:
            script.get_revision(current)
            list(script.iterate_revisions(head, current))
    except RevisionError, CommandError:
        return False
    return True


def current_db_heads() -> tuple[str, ...]:
    """Return the revisions stored in the database alembic_version table."""
    settings = get_postgres_settings()
    engine = create_engine(settings.database_url)
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        return context.get_current_heads()


def latest_backup() -> Path:
    """Return the most recent backup embedded in the image."""
    backups = sorted(BACKUP_DIR.glob("*.sql.gz"))
    if not backups:
        raise click.ClickException(f"No database backup found in {BACKUP_DIR}")
    return backups[-1]


def _psql_args() -> list[str]:
    settings = get_postgres_settings()
    return [
        "psql",
        "-X",
        "-v",
        "ON_ERROR_STOP=1",
        "-h",
        settings.database_host,
        "-p",
        str(settings.database_port),
        "-U",
        settings.database_user,
        "-d",
        settings.database_name,
    ]


def _psql_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PGPASSWORD"] = get_postgres_settings().database_password
    return env


def _run_psql(
    extra_args: list[str], input_bytes: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [*_psql_args(), *extra_args],
            input=input_bytes,
            env=_psql_env(),
            check=True,
        )
    except FileNotFoundError:
        raise click.ClickException("psql is not installed in this image") from None


def restore_database() -> None:
    """Drop the public schema, reload it from the latest backup and refresh
    the planner statistics."""
    settings = get_postgres_settings()
    backup = latest_backup()
    engine = create_engine(settings.database_url)

    click.echo(
        click.style(f"Restoring database from backup: {backup.name}", fg="yellow")
    )

    click.echo("Dropping the public schema...")
    _run_psql(["-c", "DROP SCHEMA IF EXISTS public CASCADE;"])

    click.echo("Loading backup dump...")
    with gzip.open(backup, "rb") as file:
        payload = file.read()
    payload, report = sanitize_backup_payload(payload)
    if report.removed:
        click.echo(
            click.style(
                f"Sanitized dump before replay (removed: {report.summary()})",
                fg="yellow",
            )
        )
    _run_psql([], input_bytes=payload)

    # A dump carries no planner statistics and autovacuum only analyzes a
    # table once it is written to: without this, the first heavy readers
    # (the DJU bootstrap, the exports) run on default estimates and pick
    # poor plans for hours.
    click.echo("Refreshing the planner statistics...")
    _run_psql(["-c", "ANALYZE;"])

    with engine.connect() as connection:
        revision = connection.execute(
            text("SELECT version_num FROM alembic_version")
        ).scalar()
    click.echo(
        click.style(f"Database restored at alembic revision: {revision}", fg="green")
    )


@click.group()
def cli() -> None:
    """Deployment database management commands."""


@cli.command()
def check() -> None:
    """Check that the database revision matches the code migrations.

    Exit codes: 0 = compatible, 2 = mismatch, 1 = error.
    """
    try:
        script = script_directory()
        current = current_db_heads()
        matches = db_revision_matches(script, current)
    except click.ClickException:
        raise
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: could not inspect the database: {exc}", fg="red"),
            err=True,
        )
        sys.exit(EXIT_ERROR)

    if matches:
        click.echo(
            f"Database revision {current or 'empty'} is compatible with code "
            f"migrations (head: {script.get_heads()})"
        )
        sys.exit(EXIT_OK)

    click.echo(
        click.style(
            f"Database revision {current} does not match code migrations "
            f"(head: {script.get_heads()})",
            fg="red",
        ),
        err=True,
    )
    sys.exit(EXIT_MISMATCH)


@cli.command()
def restore() -> None:
    """Drop the public schema and restore the latest embedded backup."""
    click.echo(
        click.style(
            "⚠️  This will DROP the public schema and reload the latest backup!",
            fg="yellow",
        )
    )
    try:
        restore_database()
    except click.ClickException:
        raise
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: database restore failed: {exc}", fg="red"),
            err=True,
        )
        sys.exit(EXIT_ERROR)
    click.echo(click.style("✅ Database restored successfully!", fg="green"))


@cli.command()
def migrate() -> None:
    """Apply migrations, restoring the database first when revisions mismatch.

    The restore is only performed when ``DB_RESET_ON_MISMATCH=true`` (intended
    for sandbox deployments). Without it, a mismatch aborts the deployment.
    """
    try:
        script = script_directory()
        current = current_db_heads()

        if not db_revision_matches(script, current):
            if os.getenv("DB_RESET_ON_MISMATCH", "").lower() != "true":
                click.echo(
                    click.style(
                        f"ERROR: database revision {current or 'unknown'} does "
                        f"not match code migrations (head: {script.get_heads()}). "
                        "Set DB_RESET_ON_MISMATCH=true to reset the database "
                        "from a backup.",
                        fg="red",
                    ),
                    err=True,
                )
                sys.exit(EXIT_ERROR)

            click.echo(
                click.style(
                    "Database revision mismatch detected — resetting the "
                    "database from the latest backup before migrating...",
                    fg="yellow",
                )
            )
            restore_database()

        click.echo("Applying database migrations (alembic upgrade head)...")
        completed = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            check=False,
        )
        sys.exit(completed.returncode)
    except click.ClickException:
        raise
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: database migration failed: {exc}", fg="red"),
            err=True,
        )
        sys.exit(EXIT_ERROR)


@cli.command()
@click.option(
    "--in",
    "input_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Dump file to read (.sql or .sql.gz). Defaults to stdin.",
)
@click.option(
    "--out",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Sanitized dump to write (.sql or .sql.gz). Defaults to stdout.",
)
@click.option(
    "--require-anonymized",
    is_flag=True,
    default=False,
    help="Fail, writing nothing, if the dump holds an e-mail outside @example.org.",
)
def sanitize(
    input_path: Path | None, output_path: Path | None, require_anonymized: bool
) -> None:
    """Remove extension-owned DDL a restricted role cannot replay.

    Used by ``make backup-db`` so freshly generated dumps are clean, and by
    anyone retrofitting an older backup before restoring it on a restricted
    environment. ``make backup-db`` also passes ``--require-anonymized`` so a
    dump carrying a real e-mail address is never written to the repository.
    """
    try:
        raw = input_path.read_bytes() if input_path else sys.stdin.buffer.read()
        if raw[:2] == b"\x1f\x8b":
            payload = gzip.decompress(raw)
            gzipped = True
        else:
            payload = raw
            gzipped = False

        sanitized, report = sanitize_backup_payload(payload)
        if require_anonymized:
            leaked = find_non_anonymized_emails(sanitized)
            if leaked:
                raise ValueError(
                    f"{len(leaked)} e-mail address(es) outside "
                    f"@{ANONYMIZED_EMAIL_DOMAIN.decode()}: {', '.join(leaked)}"
                )

        output = gzip.compress(sanitized) if gzipped else sanitized
        if output_path:
            output_path.write_bytes(output)
        else:
            sys.stdout.buffer.write(output)
        click.echo(
            f"sanitize: {report.removed} statement(s) removed ({report.summary()})",
            err=True,
        )
    except Exception as exc:
        click.echo(
            click.style(f"ERROR: could not sanitize dump: {exc}", fg="red"),
            err=True,
        )
        sys.exit(EXIT_ERROR)
        sys.exit(EXIT_ERROR)


if __name__ == "__main__":
    cli()
