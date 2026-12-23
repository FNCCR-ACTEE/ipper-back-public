from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from urllib.parse import quote

from alembic import command
from alembic.config import Config
import psycopg
import pytest

from app.core.settings import get_postgres_settings


@dataclass
class DatabaseConfig:
    username: str
    password: str
    host: str
    port: int
    dbname: str

    @property
    def sync_url(self) -> str:
        return f"postgresql+psycopg://{quote(self.username)}:{quote(self.password)}@{self.host}:{self.port}/{self.dbname}"


def _alembic_config_for_pyproject(sync_url: str, pyproject="pyproject.toml") -> Config:
    """
    Read alembic config from pyproject.toml
    """
    # Read [tool.alembic] and resolve script_location even if it uses %(here)s
    data = tomllib.loads(Path(pyproject).read_text("utf-8"))
    tool = data.get("tool", {})
    acfg = tool.get("alembic", {})
    script_location = acfg.get("script_location", "migrations")

    # Resolve "%(here)s" against the pyproject directory
    proj_dir = Path(pyproject).resolve().parent
    script_location = script_location.replace("%(here)s", str(proj_dir))

    cfg = Config()  # no alembic.ini
    cfg.set_main_option("script_location", script_location)
    # Escape % → %% to prevent configparser interpolation errors on
    # percent-encoded characters in the URL (e.g. %40 for "@")
    cfg.set_main_option("sqlalchemy.url", sync_url.replace("%", "%%"))
    # Optional: pass through other keys you keep in [tool.alembic]
    for k, v in acfg.items():
        if k not in {"script_location"}:
            cfg.set_main_option(k, str(v))
    return cfg


@contextmanager
def _admin_conn(dbconfig: DatabaseConfig, dbname: str = "postgres"):
    conn = psycopg.connect(
        dbname=dbname,
        user=dbconfig.username,
        password=dbconfig.password,
        host=dbconfig.host,
        port=dbconfig.port,
    )
    conn.autocommit = True
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def patch_postgres_settings(dbconfig: DatabaseConfig):
    # Make sure PostgresSettings picks up the test DB (env-driven)
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setenv("DATABASE_USER", dbconfig.username)
    monkeypatch.setenv("DATABASE_PASSWORD", dbconfig.password)
    monkeypatch.setenv("DATABASE_HOST", dbconfig.host)
    monkeypatch.setenv("DATABASE_PORT", str(dbconfig.port))
    monkeypatch.setenv("DATABASE_NAME", dbconfig.dbname)

    get_postgres_settings.cache_clear()

    try:
        yield
    finally:
        monkeypatch.undo()
        get_postgres_settings.cache_clear()


def _create_database(dbconfig: DatabaseConfig):
    with _admin_conn(dbconfig, dbname="postgres") as conn:
        with conn.cursor() as cur:
            cur.execute(f'CREATE DATABASE "{dbconfig.dbname}"')


def _enable_postgis(dbconfig: DatabaseConfig):
    # connect to the NEW database and enable extensions
    with _admin_conn(dbconfig, dbname=dbconfig.dbname) as c, c.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS postgis")


def _drop_database(dbconfig: DatabaseConfig):
    with _admin_conn(dbconfig, dbname="postgres") as conn:
        with conn.cursor() as cur:
            # terminate active conns to allow drop
            cur.execute(
                """
                SELECT pg_terminate_backend(pid)
                FROM pg_stat_activity
                WHERE datname = %s AND pid <> pg_backend_pid()
                """,
                (dbconfig.dbname,),
            )
            cur.execute(f'DROP DATABASE IF EXISTS "{dbconfig.dbname}"')


def _run_migrations(dbconfig: DatabaseConfig):
    """
    Run migrations (sync) with Alembic, reading settings from pyproject.toml
    """

    pyproject_path = os.path.join(
        os.path.dirname(__file__), "..", "..", "pyproject.toml"
    )

    with patch_postgres_settings(dbconfig=dbconfig):
        alembic_cfg = _alembic_config_for_pyproject(
            dbconfig.sync_url, pyproject=pyproject_path
        )
        command.upgrade(alembic_cfg, "head")
