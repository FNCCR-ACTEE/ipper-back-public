"""Unit tests for the deployment database CLI."""

import gzip
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.script.revision import RangeNotAncestorError
import click
from click.testing import CliRunner
import pytest

from app.cli import deploy_db
from app.core.settings import get_postgres_settings


def _object_segment(name: str, kind: str, schema: str, body: bytes) -> bytes:
    """Build one pg_dump-style object segment (banner + statement)."""
    return (
        b"--\n"
        + f"-- Name: {name}; Type: {kind}; Schema: {schema}; Owner: -\n".encode()
        + b"--\n\n"
        + body
        + b"\n\n"
    )


def _c_function_segment(name: str = "asbinary(public.geometry)") -> bytes:
    return _object_segment(
        name,
        "FUNCTION",
        "public",
        b"CREATE FUNCTION public.asbinary(public.geometry) RETURNS bytea\n"
        b"    LANGUAGE c IMMUTABLE STRICT\n"
        b"    AS '$libdir/postgis-3', 'LWGEOM_asBinary';",
    )


def _plpgsql_function_segment() -> bytes:
    return _object_segment(
        "procrastinate_cancel_job_v1(bigint, boolean, boolean)",
        "FUNCTION",
        "public",
        b"CREATE FUNCTION public.procrastinate_cancel_job_v1(\n"
        b"job_id bigint) RETURNS bigint\n"
        b"    LANGUAGE plpgsql\n"
        b"    AS $$\nDECLARE\n    _job_id bigint;\nBEGIN\n"
        b"    DELETE FROM procrastinate_jobs\n"
        b"    WHERE id = job_id\n"
        b"    RETURNING id INTO _job_id;\n"
        b"    RETURN _job_id;\nEND;\n$$;",
    )


@pytest.fixture
def real_script_directory() -> ScriptDirectory:
    return deploy_db.script_directory()


@pytest.fixture
def branching_script_directory(tmp_path: Path) -> ScriptDirectory:
    """Synthetic migration directory with two unmerged heads."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "aaaa0001_base.py").write_text(
        'revision = "aaaa0001"\ndown_revision = None\n\n'
        "def upgrade():\n    pass\n\ndef downgrade():\n    pass\n"
    )
    (versions / "bbbb0001_first_branch.py").write_text(
        'revision = "bbbb0001"\ndown_revision = "aaaa0001"\n\n'
        "def upgrade():\n    pass\n\ndef downgrade():\n    pass\n"
    )
    (versions / "cccc0001_second_branch.py").write_text(
        'revision = "cccc0001"\ndown_revision = "aaaa0001"\n\n'
        "def upgrade():\n    pass\n\ndef downgrade():\n    pass\n"
    )
    config = Config()
    config.set_main_option("script_location", str(tmp_path))
    return ScriptDirectory.from_config(config)


def test_db_revision_matches_fresh_database(real_script_directory):
    assert deploy_db.db_revision_matches(real_script_directory, ()) is True


def test_db_revision_matches_current_head(real_script_directory):
    head = real_script_directory.get_heads()[0]
    assert deploy_db.db_revision_matches(real_script_directory, (head,)) is True


def test_db_revision_matches_ancestor(real_script_directory):
    assert (
        deploy_db.db_revision_matches(real_script_directory, ("2026_03_12_0947",))
        is True
    )


def test_db_revision_matches_unknown_revision(real_script_directory):
    assert (
        deploy_db.db_revision_matches(real_script_directory, ("9999_99_99_9999",))
        is False
    )


def test_db_revision_matches_multiple_code_heads(
    branching_script_directory,
):
    # A broken migration graph is not a database mismatch: no reset should
    # happen, alembic will report the multi-head error itself.
    assert len(branching_script_directory.get_heads()) == 2
    assert (
        deploy_db.db_revision_matches(branching_script_directory, ("bbbb0001",)) is True
    )


def test_db_revision_matches_revision_not_an_ancestor():
    script = MagicMock(spec=ScriptDirectory)
    script.get_heads.return_value = ["head_revision"]
    script.iterate_revisions.side_effect = RangeNotAncestorError(
        "db_revision", "head_revision"
    )
    assert deploy_db.db_revision_matches(script, ("db_revision",)) is False


def test_latest_backup_picks_newest(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy_db, "BACKUP_DIR", tmp_path)
    (tmp_path / "dump_gis_20260101_000000.sql.gz").touch()
    newest = tmp_path / "dump_gis_20261231_235959.sql.gz"
    newest.touch()
    (tmp_path / "unrelated.txt").touch()

    assert deploy_db.latest_backup() == newest


def test_latest_backup_without_backups(monkeypatch, tmp_path):
    monkeypatch.setattr(deploy_db, "BACKUP_DIR", tmp_path)
    with pytest.raises(click.ClickException):
        deploy_db.latest_backup()


def test_psql_args_and_env(monkeypatch):
    monkeypatch.setenv("DATABASE_USER", "dbuser")
    monkeypatch.setenv("DATABASE_PASSWORD", "dbpassword")
    monkeypatch.setenv("DATABASE_HOST", "dbhost")
    monkeypatch.setenv("DATABASE_PORT", "5433")
    monkeypatch.setenv("DATABASE_NAME", "dbname")
    get_postgres_settings.cache_clear()
    try:
        assert deploy_db._psql_args() == [
            "psql",
            "-X",
            "-v",
            "ON_ERROR_STOP=1",
            "-h",
            "dbhost",
            "-p",
            "5433",
            "-U",
            "dbuser",
            "-d",
            "dbname",
        ]
        assert deploy_db._psql_env()["PGPASSWORD"] == "dbpassword"
    finally:
        get_postgres_settings.cache_clear()


def test_restore_database_flow(monkeypatch, tmp_path):
    # The backup contains a LANGUAGE c function the deployment role cannot
    # replay: restore_database() must sanitize before piping to psql.
    dump = (
        b"--\n-- PostgreSQL database dump\n--\n\n"
        + _object_segment(
            "public",
            "SCHEMA",
            "-",
            b"CREATE SCHEMA public;",
        )
        + _object_segment(
            "postgis",
            "EXTENSION",
            "-",
            b"CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;",
        )
        + _object_segment(
            "asbinary(public.geometry)",
            "FUNCTION",
            "public",
            b"CREATE FUNCTION public.asbinary(public.geometry) RETURNS bytea\n"
            b"    LANGUAGE c IMMUTABLE STRICT\n"
            b"    AS '$libdir/postgis-3', 'LWGEOM_asBinary';",
        )
    )
    monkeypatch.setattr(deploy_db, "BACKUP_DIR", tmp_path)
    backup = tmp_path / "dump_gis_20260101_000000.sql.gz"
    backup.write_bytes(gzip.compress(dump))

    settings_stub = MagicMock(database_url="postgresql+psycopg://dbuser@dbhost/dbname")
    monkeypatch.setattr(deploy_db, "get_postgres_settings", lambda: settings_stub)

    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value.execute.return_value.scalar.return_value = "2026_01_28_0846"
    monkeypatch.setattr(deploy_db, "create_engine", lambda url: engine)

    run_calls = []

    def fake_run_psql(extra_args, input_bytes=None):
        run_calls.append((extra_args, input_bytes))

    monkeypatch.setattr(deploy_db, "_run_psql", fake_run_psql)

    deploy_db.restore_database()

    expected_payload, _ = deploy_db.sanitize_backup_payload(dump)
    assert run_calls == [
        (["-c", "DROP SCHEMA IF EXISTS public CASCADE;"], None),
        ([], expected_payload),
        (["-c", "ANALYZE;"], None),
    ]
    # Extension-owned function stripped; schema & extension statements stay.
    assert b"asbinary" not in run_calls[1][1]
    assert b"CREATE EXTENSION" in run_calls[1][1]
    assert b"CREATE SCHEMA public;" in run_calls[1][1]


def test_migrate_runs_upgrade_when_revisions_match(monkeypatch):
    monkeypatch.setattr(deploy_db, "script_directory", lambda: MagicMock())
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("2026_03_12_0947",))
    monkeypatch.setattr(deploy_db, "db_revision_matches", lambda script, heads: True)
    restore = MagicMock()
    monkeypatch.setattr(deploy_db, "restore_database", restore)

    run_calls = []
    fake_subprocess = MagicMock()
    fake_subprocess.run = lambda args, check=False: (
        run_calls.append(args) or SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(deploy_db, "subprocess", fake_subprocess)

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 0
    restore.assert_not_called()
    assert run_calls == [[sys.executable, "-m", "alembic", "upgrade", "head"]]


def test_migrate_fails_without_restore_when_reset_disabled(monkeypatch):
    monkeypatch.setattr(deploy_db, "script_directory", lambda: MagicMock())
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("9999_99_99_9999",))
    monkeypatch.setattr(deploy_db, "db_revision_matches", lambda script, heads: False)
    restore = MagicMock()
    monkeypatch.setattr(deploy_db, "restore_database", restore)
    fake_subprocess = MagicMock()
    monkeypatch.setattr(deploy_db, "subprocess", fake_subprocess)
    monkeypatch.delenv("DB_RESET_ON_MISMATCH", raising=False)

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 1
    restore.assert_not_called()
    fake_subprocess.run.assert_not_called()


def test_migrate_restores_and_upgrades_on_mismatch(monkeypatch):
    monkeypatch.setattr(deploy_db, "script_directory", lambda: MagicMock())
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("9999_99_99_9999",))
    monkeypatch.setattr(deploy_db, "db_revision_matches", lambda script, heads: False)
    restore = MagicMock()
    monkeypatch.setattr(deploy_db, "restore_database", restore)
    fake_subprocess = MagicMock()
    fake_subprocess.run = MagicMock(
        side_effect=lambda args, check=False: SimpleNamespace(returncode=0)
    )
    monkeypatch.setattr(deploy_db, "subprocess", fake_subprocess)
    monkeypatch.setenv("DB_RESET_ON_MISMATCH", "true")

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 0
    restore.assert_called_once()
    fake_subprocess.run.assert_called_once_with(
        [sys.executable, "-m", "alembic", "upgrade", "head"], check=False
    )


def test_migrate_propagates_alembic_failure(monkeypatch):
    monkeypatch.setattr(deploy_db, "script_directory", lambda: MagicMock())
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("2026_03_12_0947",))
    monkeypatch.setattr(deploy_db, "db_revision_matches", lambda script, heads: True)
    fake_subprocess = MagicMock()
    fake_subprocess.run = lambda args, check=False: SimpleNamespace(returncode=3)
    monkeypatch.setattr(deploy_db, "subprocess", fake_subprocess)

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 3


def test_migrate_error_exits_one(monkeypatch):
    """A database inspection error must fail the deployment, not exit 0."""

    def fail():
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(deploy_db, "script_directory", fail)

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 1
    assert "database migration failed: database unreachable" in result.output


def test_check_compatible_exits_zero(monkeypatch):
    script = MagicMock()
    script.get_heads.return_value = ["2026_08_21_1200"]
    monkeypatch.setattr(deploy_db, "script_directory", lambda: script)
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("2026_08_21_1200",))

    result = CliRunner().invoke(deploy_db.cli, ["check"])

    assert result.exit_code == 0


def test_check_mismatch_exits_two(monkeypatch, real_script_directory):
    monkeypatch.setattr(deploy_db, "script_directory", lambda: real_script_directory)
    monkeypatch.setattr(deploy_db, "current_db_heads", lambda: ("9999_99_99_9999",))

    result = CliRunner().invoke(deploy_db.cli, ["check"])

    assert result.exit_code == 2


def test_check_error_exits_one(monkeypatch):
    def fail():
        raise RuntimeError("database unreachable")

    monkeypatch.setattr(deploy_db, "script_directory", fail)

    result = CliRunner().invoke(deploy_db.cli, ["check"])

    assert result.exit_code == 1


def test_restore_command_calls_restore_database(monkeypatch):
    restore = MagicMock()
    monkeypatch.setattr(deploy_db, "restore_database", restore)

    result = CliRunner().invoke(deploy_db.cli, ["restore"])

    assert result.exit_code == 0
    restore.assert_called_once()


def test_restore_command_reports_errors(monkeypatch):
    def fail():
        raise RuntimeError("psql failed")

    monkeypatch.setattr(deploy_db, "restore_database", fail)

    result = CliRunner().invoke(deploy_db.cli, ["restore"])

    assert result.exit_code == 1


# ---------------------------------------------------------------------------
# sanitize_backup_payload: stripping extension-owned DDL
# ---------------------------------------------------------------------------

_PREAMBLE = b"--\n-- PostgreSQL database dump\n--\n\n\\restrict TOKEN1234\nSET client_encoding = 'UTF8';\n"


def test_sanitize_drops_language_c_and_legacy_named_functions():
    payload = (
        _PREAMBLE
        + _object_segment(
            "postgis",
            "EXTENSION",
            "-",
            b"CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;",
        )
        + _c_function_segment()
        + _object_segment(
            "declarationopenfantstatusenum",
            "TYPE",
            "public",
            b"CREATE TYPE public.declarationopenfantstatusenum AS ENUM (\n"
            b"    'pending',\n    'accepted',\n    'refused'\n);",
        )
    )

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert b"asbinary" not in sanitized
    assert b"$libdir/postgis" not in sanitized
    assert b"CREATE EXTENSION IF NOT EXISTS postgis" in sanitized
    assert b"'pending'," in sanitized  # neighbouring object survives byte-exact
    assert report.extension_functions == 1
    assert report.removed == 1


def test_sanitize_keeps_plpgsql_functions_intact():
    """Procrastinate queue functions must survive, internal `;` included."""
    procrastinate = _plpgsql_function_segment()
    payload = _PREAMBLE + _c_function_segment() + procrastinate

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert sanitized == _PREAMBLE + procrastinate
    assert report.extension_functions == 1
    assert b"RETURNING id INTO _job_id;" in sanitized


def test_sanitize_drops_legacy_sql_language_shims():
    """Legacy text/bytea converters go too: IPPER never calls them, and on
    targets where postgis owns identical members the CREATE would conflict."""
    shim = _object_segment(
        "st_asbinary(text)",
        "FUNCTION",
        "public",
        b"CREATE FUNCTION public.st_asbinary(text) RETURNS bytea\n"
        b"    LANGUAGE sql IMMUTABLE STRICT\n"
        b"    AS $_$ SELECT ST_AsBinary($1::geometry);$_$;",
    )
    payload = _PREAMBLE + shim

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert b"st_asbinary" not in sanitized
    assert report.extension_functions == 1


def test_sanitize_drops_comment_on_extension_but_keeps_other_comments():
    extension_comment = _object_segment(
        "EXTENSION postgis",
        "COMMENT",
        "-",
        b"COMMENT ON EXTENSION postgis IS "
        b"'PostGIS geometry and geography spatial types and functions';",
    )
    schema_comment = _object_segment(
        "SCHEMA public", "COMMENT", "-", b"COMMENT ON SCHEMA public IS 'standard';"
    )
    table_comment = _object_segment(
        "users",
        "COMMENT",
        "public",
        b"COMMENT ON TABLE public.users IS 'Application users';",
    )
    payload = _PREAMBLE + extension_comment + schema_comment + table_comment

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert b"COMMENT ON EXTENSION" not in sanitized
    assert b"COMMENT ON SCHEMA public IS 'standard'" in sanitized
    assert b"COMMENT ON TABLE public.users" in sanitized
    assert report.extension_comments == 1


def test_sanitize_drops_postgis_operator_family_and_class():
    opfamily = _object_segment(
        "gist_geometry_ops",
        "OPERATOR FAMILY",
        "public",
        b"CREATE OPERATOR FAMILY public.gist_geometry_ops USING gist;\n"
        b"ALTER OPERATOR FAMILY public.gist_geometry_ops USING gist ADD\n"
        b"    OPERATOR 1 public.<<(public.geometry,public.geometry) ,\n"
        b"    FUNCTION 3 (public.geometry, public.geometry)"
        b" public.geometry_gist_compress_2d(internal);",
    )
    opclass = _object_segment(
        "gist_geometry_ops",
        "OPERATOR CLASS",
        "public",
        b"CREATE OPERATOR CLASS public.gist_geometry_ops\n"
        b"    FOR TYPE public.geometry USING gist AS STORAGE box2df,\n"
        b"    FUNCTION 1 (public.geometry, public.geometry)"
        b" public.geometry_gist_consistent_2d(internal,public.geometry,integer);",
    )
    unrelated_opclass = _object_segment(
        "custom_app_ops",
        "OPERATOR CLASS",
        "public",
        b"CREATE OPERATOR CLASS custom_app_ops FOR TYPE text USING btree;",
    )
    payload = _PREAMBLE + opfamily + opclass + unrelated_opclass

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert b"gist_geometry_ops" not in sanitized
    assert b"geometry_gist_compress_2d" not in sanitized
    assert b"custom_app_ops" in sanitized
    assert report.operator_families == 2


def test_sanitize_keeps_create_schema_public():
    """Restores rebuild from an empty schema, so the dumped definition stays."""
    schema_segment = _object_segment("public", "SCHEMA", "-", b"CREATE SCHEMA public;")
    payload = _PREAMBLE + schema_segment

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert sanitized == payload
    assert report.removed == 0


def test_sanitize_preserves_preamble_and_data_lines_verbatim():
    preamble = (
        b"--\n-- PostgreSQL database dump\n--\n\n\\restrict ABC123xyz\n"
        b"SET statement_timeout = 0;\nSELECT pg_catalog.set_config("
        b"'search_path', '', false);\n"
    )
    copy_block = _object_segment(
        "users",
        "TABLE DATA",
        "public",
        b"COPY public.users (id) FROM stdin;\nrow-one-id\n-- trailing-ish\n"
        b"row-two-id\n\\.\n",
    )
    payload = preamble + copy_block

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    # Copy-data rows that happen to look like comments are not misread as
    # object banners, so the whole block passes through untouched.
    assert sanitized == payload
    assert report.removed == 0


def test_sanitize_drops_extension_data_copy_blocks():
    srid_data = _object_segment(
        "spatial_ref_sys",
        "TABLE DATA",
        "public",
        b"COPY public.spatial_ref_sys (srid) FROM stdin;\n\\.\n",
    )
    app_data = _object_segment(
        "users",
        "TABLE DATA",
        "public",
        b"COPY public.users (id) FROM stdin;\nu1\n\\.\n",
    )
    payload = _PREAMBLE + srid_data + app_data

    sanitized, report = deploy_db.sanitize_backup_payload(payload)

    assert b"spatial_ref_sys" not in sanitized
    assert b"COPY public.users" in sanitized
    assert report.extension_data_blocks == 1


def test_sanitize_is_idempotent_on_realistic_mixed_dump():
    payload = (
        _PREAMBLE
        + _object_segment("public", "SCHEMA", "-", b"CREATE SCHEMA public;")
        + _object_segment(
            "postgis",
            "EXTENSION",
            "-",
            b"CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;",
        )
        + _c_function_segment()
        + _plpgsql_function_segment()
    )

    once, first_report = deploy_db.sanitize_backup_payload(payload)
    twice, second_report = deploy_db.sanitize_backup_payload(once)

    assert once == twice
    assert first_report.removed > 0
    assert second_report.removed == 0


def test_sanitize_cli_writes_sanitized_files(tmp_path):
    source = tmp_path / "dump.sql.gz"
    target = tmp_path / "clean.sql.gz"
    source.write_bytes(gzip.compress(_PREAMBLE + _c_function_segment()))

    result = CliRunner().invoke(
        deploy_db.cli,
        ["sanitize", "--in", str(source), "--out", str(target)],
    )

    assert result.exit_code == 0, result.output
    cleaned = gzip.decompress(target.read_bytes())
    assert b"asbinary" not in cleaned
    assert "1 statement(s) removed" in result.output
    assert result.exit_code == 0


# ---------------------------------------------------------------------------
# Anonymization guard: no real e-mail address in a committed dump
# ---------------------------------------------------------------------------

_USERS_DATA = (
    b"COPY public.users (id, email, prenom, nom) FROM stdin;\n"
    b"1\tuser01@example.org\tUtilisateur\tTest 01\n"
    b"2\tJane.Doe@Example.com\tJane\tDoe\n"
    b"3\tjohn@gmail.com\tJohn\tDoe\n"
    b"4\tjohn@gmail.com\tJohn\tDoe\n"
    b"\\.\n"
)


def test_find_non_anonymized_emails_lists_distinct_foreign_addresses():
    # GIVEN a dump mixing a test address and real-looking ones, one repeated
    payload = _PREAMBLE + _USERS_DATA

    # WHEN the guard scans it
    leaked = deploy_db.find_non_anonymized_emails(payload)

    # THEN only the addresses outside @example.org come back, once each
    assert leaked == ["Jane.Doe@Example.com", "john@gmail.com"]


def test_find_non_anonymized_emails_accepts_an_anonymized_dump():
    # GIVEN a dump whose only addresses belong to the test domain
    payload = _PREAMBLE + b"1\tadmin@example.org\n2\tADMIN@EXAMPLE.ORG\n"

    # WHEN the guard scans it
    leaked = deploy_db.find_non_anonymized_emails(payload)

    # THEN nothing is reported
    assert leaked == []


def test_sanitize_cli_require_anonymized_refuses_a_real_address(tmp_path):
    # GIVEN a dump still holding a real address
    source = tmp_path / "dump.sql"
    target = tmp_path / "clean.sql"
    source.write_bytes(_PREAMBLE + _USERS_DATA)

    # WHEN it is sanitized with the anonymization guard
    result = CliRunner().invoke(
        deploy_db.cli,
        [
            "sanitize",
            "--require-anonymized",
            "--in",
            str(source),
            "--out",
            str(target),
        ],
    )

    # THEN the command fails, names the addresses and writes nothing
    assert result.exit_code == 1
    assert "john@gmail.com" in result.output
    assert not target.exists()


def test_sanitize_cli_require_anonymized_writes_an_anonymized_dump(tmp_path):
    # GIVEN a dump whose addresses are all in the test domain
    source = tmp_path / "dump.sql"
    target = tmp_path / "clean.sql"
    source.write_bytes(_PREAMBLE + b"1\tuser01@example.org\n")

    # WHEN it is sanitized with the anonymization guard
    result = CliRunner().invoke(
        deploy_db.cli,
        [
            "sanitize",
            "--require-anonymized",
            "--in",
            str(source),
            "--out",
            str(target),
        ],
    )

    # THEN the dump is written
    assert result.exit_code == 0, result.output
    assert b"user01@example.org" in target.read_bytes()
