"""Integration tests for the deployment database CLI (restore/migrate)."""

import gzip
import uuid

from click.testing import CliRunner
import pytest

from app.cli import deploy_db
from app.core.settings import get_postgres_settings

from tests.integration.database_util import (
    DatabaseConfig,
    _admin_conn,
    _create_database,
    _drop_database,
    _enable_postgis,
    patch_postgres_settings,
)


@pytest.fixture
def scratch_dbconfig():
    """Dedicated throwaway database with postgis and patched settings."""
    postgres_settings = get_postgres_settings()
    dbname = f"deploy_db_{uuid.uuid4().hex[:12]}"
    dbconfig = DatabaseConfig(
        username=postgres_settings.database_user,
        password=postgres_settings.database_password,
        host=postgres_settings.database_host,
        port=postgres_settings.database_port,
        dbname=dbname,
    )
    _create_database(dbconfig)
    _enable_postgis(dbconfig)
    try:
        with patch_postgres_settings(dbconfig=dbconfig):
            yield dbconfig
    finally:
        _drop_database(dbconfig)


def _query_scalar(dbconfig: DatabaseConfig, sql: str):
    with _admin_conn(dbconfig, dbname=dbconfig.dbname) as conn:
        with conn.cursor() as cur:
            cur.execute(sql)
            row = cur.fetchone()
            return row[0] if row else None


def _code_head() -> str:
    return deploy_db.script_directory().get_heads()[0]


def _stamp_unknown_revision(dbconfig: DatabaseConfig) -> None:
    """Simulate a database whose revision does not exist in the code."""
    with _admin_conn(dbconfig, dbname=dbconfig.dbname) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "CREATE TABLE alembic_version "
                "(version_num character varying(32) NOT NULL)"
            )
            cur.execute("INSERT INTO alembic_version VALUES ('9999_99_99_9999')")


def test_restore_database_from_latest_backup(scratch_dbconfig):
    deploy_db.restore_database()

    revision = _query_scalar(
        scratch_dbconfig, "SELECT version_num FROM alembic_version"
    )
    user_count = _query_scalar(scratch_dbconfig, "SELECT count(*) FROM users")

    assert revision is not None
    assert user_count > 0


def test_migrate_on_fresh_database(scratch_dbconfig):
    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 0, result.output
    assert (
        _query_scalar(scratch_dbconfig, "SELECT version_num FROM alembic_version")
        == _code_head()
    )


def test_check_compatible_then_mismatch(scratch_dbconfig):
    compatible = CliRunner().invoke(deploy_db.cli, ["check"])
    assert compatible.exit_code == 0

    _stamp_unknown_revision(scratch_dbconfig)

    mismatch = CliRunner().invoke(deploy_db.cli, ["check"])
    assert mismatch.exit_code == 2


def test_migrate_fails_on_mismatch_without_reset(scratch_dbconfig, monkeypatch):
    _stamp_unknown_revision(scratch_dbconfig)
    monkeypatch.delenv("DB_RESET_ON_MISMATCH", raising=False)

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 1
    assert (
        _query_scalar(scratch_dbconfig, "SELECT version_num FROM alembic_version")
        == "9999_99_99_9999"
    )


def test_migrate_resets_on_mismatch(scratch_dbconfig, monkeypatch):
    _stamp_unknown_revision(scratch_dbconfig)
    monkeypatch.setenv("DB_RESET_ON_MISMATCH", "true")

    result = CliRunner().invoke(deploy_db.cli, ["migrate"])

    assert result.exit_code == 0, result.output
    assert (
        _query_scalar(scratch_dbconfig, "SELECT version_num FROM alembic_version")
        == _code_head()
    )
    # The backup data must be present after the reset.
    assert _query_scalar(scratch_dbconfig, "SELECT count(*) FROM users") > 0


_CONTAMINATED_DUMP = b"""
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;

--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA public;


--
-- Name: postgis; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;


--
-- Name: asbinary_zombie(public.geometry); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.asbinary_zombie(public.geometry) RETURNS bytea
    LANGUAGE c IMMUTABLE STRICT
    AS '$libdir/postgis-3', 'LWGEOM_asBinary';


--
-- Name: gist_geometry_ops; Type: OPERATOR FAMILY; Schema: public; Owner: -
--

CREATE OPERATOR FAMILY public.gist_geometry_ops USING gist;
ALTER OPERATOR FAMILY public.gist_geometry_ops USING gist ADD
    OPERATOR 1 public.<<(public.geometry,public.geometry);


--
-- Name: EXTENSION postgis; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION postgis IS 'PostGIS geometry and geography spatial types and functions';


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: restore_probe; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.restore_probe (
    id integer NOT NULL,
    label text
);
COPY public.restore_probe (id, label) FROM stdin;
1\tbefore-reset
\\.


--
-- Data for Name: alembic_version; Type: TABLE DATA; Schema: public; Owner: -
--

COPY public.alembic_version (version_num) FROM stdin;
2026_01_28_0846
\\.
"""


def test_restore_strips_extension_owned_ddl(scratch_dbconfig, monkeypatch, tmp_path):
    """A polluted dump replays on a restricted environment.

    Regression guard for a restricted-role deployment failure ('permission denied for
    language c'): the LANGUAGE c function below would be created by this
    superuser-connected harness if sanitization were skipped, so asserting its
    absence after the restore proves the filter actually ran. The GIST operator
    family block requires superuser rights to recreate at all — replaying it
    there fails the whole restore.
    """
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    backup = backup_dir / "dump_gis_contaminated.sql.gz"
    backup.write_bytes(gzip.compress(_CONTAMINATED_DUMP))
    monkeypatch.setattr(deploy_db, "BACKUP_DIR", backup_dir)

    deploy_db.restore_database()

    revision = _query_scalar(
        scratch_dbconfig, "SELECT version_num FROM alembic_version"
    )
    probe_rows = _query_scalar(scratch_dbconfig, "SELECT count(*) FROM restore_probe")
    zombie_leftovers = _query_scalar(
        scratch_dbconfig,
        """
        SELECT count(*)
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname = 'asbinary_zombie'
        """,
    )
    opclass_leftovers = _query_scalar(
        scratch_dbconfig,
        "SELECT count(*) FROM pg_opfamily f "
        "JOIN pg_namespace n ON n.oid = f.opfnamespace "
        "WHERE n.nspname = 'public' AND f.opfname = 'gist_geometry_ops'",
    )

    assert revision == "2026_01_28_0846"
    assert probe_rows == 1
    assert zombie_leftovers == 0
    assert opclass_leftovers == 0


def test_restore_leaves_postgis_functional(scratch_dbconfig):
    """After a full restore-cycle reset, PostGIS keeps serving the schema.

    The harness pre-installs postgis into public of the scratch database;
    restore_database() drops that schema before replaying the backup, so the
    dump itself must bring PostGIS back through its
    ``CREATE EXTENSION IF NOT EXISTS`` statement (it does, running as the
    superuser-ish role these tests connect with) and the application geometry
    columns must stay usable.
    """
    deploy_db.restore_database()

    assert (
        _query_scalar(
            scratch_dbconfig,
            "SELECT ST_IsValid(ST_GeomFromText('POINT(0 0)'))",
        )
        is True
    )
    assert (
        _query_scalar(
            scratch_dbconfig, "SELECT postgis_full_version() LIKE '%POSTGIS=%'"
        )
        is True
    )
