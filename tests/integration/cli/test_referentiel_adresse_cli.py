"""Integration tests of the address referentiel CLI on a real database.

Each pass runs for real — the BDNB shadow-schema swap, the bootstrap of
``referentiel_adresse`` with its GiST index, the bucketed merge and the
batched incremental writes — with the HTTP files served by in-memory
``httpx.MockTransport`` servers. Only the transport and the database URL are
injected into the service functions.
"""

from collections.abc import Iterator
import gzip
import io
import tarfile
from types import SimpleNamespace
from unittest.mock import patch

from click.testing import CliRunner
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.cli.referentiel_adresse as cli
from app.services.bdnb_adresse import (
    TASK_NAME as BDNB_TASK_NAME,
    WORK_SCHEMA as BDNB_WORK_SCHEMA,
    sync_bdnb_adresse,
)
from app.services.referentiel_adresse_sync import (
    TASK_NAME as ADRESSE_TASK_NAME,
    WORK_SCHEMA as ADRESSE_WORK_SCHEMA,
    bootstrap_referentiel_adresse,
    sync_referentiel_adresse,
)
from app.services.referentiel_sample import open_connection


BAN_HEADER = "id;numero;rep;nom_voie;nom_ld;code_postal;code_insee;nom_commune;lon;lat"
BAN_ROW = "75056_0001;12;;Rue de Rivoli;;75001;75056;Paris;2.3522;48.8566"
BAN_OTHER = "75056_0002;3;bis;Avenue des Amis;;75001;75056;Paris;2.36;48.86"
BAN_THIRD = "75056_0003;5;;Rue du Louvre;;75001;75056;Paris;2.3420;48.8630"
BAN_FOURTH = "75056_0004;7;;Rue de l'Arbre Sec;;75001;75056;Paris;2.3450;48.8610"
BAN_URL = "https://adresse.test/adresses-france.csv.gz"

BDNB_HEADER = (
    "cle_interop_adr;numero;rep;type_voie;nom_voie;code_postal;"
    "code_commune_insee;libelle_commune;geom_adresse"
)
BDNB_ROW = "75056_0001;12;;RUE;de Rivoli;75001;75056;Paris;POINT (652469.02 6862035.26)"
BDNB_OTHER = (
    "2A004_0001;3;bis;CHEMIN;des Amis;20100;2A004;Ajaccio;POINT (1213000 6915000)"
)
BDNB_URL = "https://files.test/open_data_millesime_2025-07-b_france_csv.tar.gz"


class Server:
    """A file served over ``httpx.MockTransport``, with ETag support."""

    def __init__(self, payload: bytes, etag: str = '"v1"') -> None:
        self.payload = payload
        self.etag = etag
        self.downloads = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "HEAD":
            return httpx.Response(
                200,
                headers={
                    "etag": self.etag,
                    "content-length": str(len(self.payload)),
                },
                stream=httpx.ByteStream(b""),
            )
        self.downloads += 1
        return httpx.Response(200, stream=httpx.ByteStream(self.payload))

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


def _ban_gz(*rows: str) -> bytes:
    return gzip.compress(("\n".join([BAN_HEADER, *rows]) + "\n").encode("utf-8"))


def _bdnb_archive(*rows: str) -> bytes:
    payload = ("\n".join([BDNB_HEADER, *rows]) + "\n").encode("utf-8")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("./csv/adresse.csv")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


# --- database ----------------------------------------------------------------


def _seed_bdnb(database_url: str, key: str = "75056_0001") -> None:
    with open_connection(database_url) as conn:
        conn.execute(
            "INSERT INTO public.referentiel_adresse_bdnb (cle_interop_ban,"
            " numero, rep, nom_voie, code_postal, code_insee, nom_commune,"
            " nom_ld, lon, lat) VALUES (%s, 12, NULL, 'Rue BDNB', '75001',"
            " '75056', 'Paris', '', 2.35, 48.85)",
            (key,),
        )
        conn.commit()


def _adresse_rows(database_url: str) -> list[tuple]:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT cle_interop_ban, numero, nom_voie, code_postal, code_insee,"
            " ST_X(position) AS lon, ST_Y(position) AS lat"
            " FROM public.referentiel_adresse ORDER BY cle_interop_ban"
        ).fetchall()


def _task_runs(database_url: str) -> list[tuple]:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT task_name, status, triggered_by_id FROM admin_task_run"
            " WHERE task_name IN (%s, %s) ORDER BY created_at, id",
            (ADRESSE_TASK_NAME, BDNB_TASK_NAME),
        ).fetchall()


def _bdnb_rows(database_url: str) -> list[tuple]:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT cle_interop_ban, numero, nom_voie, code_postal, code_insee,"
            " lon, lat FROM public.referentiel_adresse_bdnb"
            " ORDER BY cle_interop_ban"
        ).fetchall()


@pytest.fixture
def empty_address_tables(test_db_session_scope) -> Iterator[None]:
    """Leave the two tables empty and their work schemas dropped, before and
    after the test: they are seeded on connections of the test's own."""
    with open_connection(test_db_session_scope.sync_url) as conn:
        _empty_address_tables(conn)
    yield
    with open_connection(test_db_session_scope.sync_url) as conn:
        _empty_address_tables(conn)


def _empty_address_tables(conn) -> None:
    """Empty the two address tables, drop the work schemas, forget the runs."""
    conn.execute("SET lock_timeout = '5s'")
    conn.execute("TRUNCATE public.referentiel_adresse")
    conn.execute("TRUNCATE public.referentiel_adresse_bdnb")
    conn.execute(f"DROP SCHEMA IF EXISTS {ADRESSE_WORK_SCHEMA} CASCADE")
    conn.execute(f"DROP SCHEMA IF EXISTS {BDNB_WORK_SCHEMA} CASCADE")
    conn.execute(
        "DELETE FROM admin_task_run WHERE task_name IN (%s, %s)",
        (ADRESSE_TASK_NAME, BDNB_TASK_NAME),
    )
    conn.commit()


@pytest.fixture
def merged_settings(monkeypatch) -> SimpleNamespace:
    values = SimpleNamespace(
        ban_sync_enabled=True,
        ban_sync_url=BAN_URL,
        ban_sync_min_rows=1,
        ban_sync_min_existing_rows=0,
        ban_sync_max_delete_ratio=1.0,
        ban_sync_geometry_tolerance_m=1.0,
        ban_sync_batch_size=2,
        bdnb_sync_enabled=False,
        bdnb_sync_min_rows=1,
        bdnb_sync_dataset_api_url="https://www.data.gouv.fr/api/1/datasets/bdnb/",
        bdnb_sync_url="",
    )
    monkeypatch.setattr(
        "app.services.referentiel_adresse_sync.get_rnb_referentiel_settings",
        lambda: values,
    )
    monkeypatch.setattr(
        "app.services.bdnb_adresse.get_rnb_referentiel_settings", lambda: values
    )
    monkeypatch.setattr(cli, "get_rnb_referentiel_settings", lambda: values)
    return values


def _invoke(
    arguments: list[str],
    *,
    database_url: str,
    ban_server: Server,
    bdnb_server: Server,
):
    """Run the CLI group with real services on the test database."""
    fake_db = SimpleNamespace(engine=None, session_factory=None)

    async def _connect():
        engine = create_async_engine(database_url, future=True)
        fake_db.engine = engine
        fake_db.session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async def _close():
        if fake_db.engine is not None:
            await fake_db.engine.dispose()
            fake_db.engine = None
            fake_db.session_factory = None

    async def _bdnb(session, **kwargs):
        return await sync_bdnb_adresse(
            session,
            database_url=database_url,
            transport=bdnb_server.transport,
            **kwargs,
        )

    async def _sync(session, **kwargs):
        return await sync_referentiel_adresse(
            session,
            database_url=database_url,
            transport=ban_server.transport,
            **kwargs,
        )

    async def _bootstrap(session, **kwargs):
        return await bootstrap_referentiel_adresse(
            session,
            database_url=database_url,
            transport=ban_server.transport,
            **kwargs,
        )

    with (
        patch.object(cli, "connect_to_postgres", _connect),
        patch.object(cli, "close_postgres_connection", _close),
        patch.object(cli, "db", fake_db),
        patch.object(cli, "sync_bdnb_adresse", _bdnb),
        patch.object(cli, "sync_referentiel_adresse", _sync),
        patch.object(cli, "bootstrap_referentiel_adresse", _bootstrap),
    ):
        return CliRunner().invoke(cli.main, arguments)


# --- tests -------------------------------------------------------------------


def test_load_bdnb_swaps_the_source_and_skips_an_unchanged_archive(
    test_db_session_scope, empty_address_tables, merged_settings
):
    """GIVEN a BDNB archive holding a duplicate row
    WHEN load-bdnb runs twice with the same archive
    THEN the shadow table is swapped into public with the deduplicated rows,
    and the second run is skipped on the ETag."""
    database_url = test_db_session_scope.sync_url
    bdnb_server = Server(_bdnb_archive(BDNB_ROW, BDNB_ROW, BDNB_OTHER))
    ban_server = Server(_ban_gz(BAN_ROW))

    first = _invoke(
        ["load-bdnb", "--url", BDNB_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert first.exit_code == 0, first.output
    assert '"rows_loaded": 2' in first.output
    assert bdnb_server.downloads == 1

    assert _task_runs(database_url) == [
        ("sync_referentiel_adresse_bdnb", "succeeded", None)
    ]
    rows = _bdnb_rows(database_url)
    assert [row[0] for row in rows] == ["2A004_0001", "75056_0001"]
    assert rows[1][2] == "RUE de Rivoli"
    assert rows[1][3:5] == ("75001", "75056")
    assert rows[1][5] == pytest.approx(2.3522, abs=1e-4)
    assert rows[1][6] == pytest.approx(48.8566, abs=1e-4)

    second = _invoke(
        ["load-bdnb", "--url", BDNB_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert second.exit_code == 0, second.output
    assert '"skipped_unchanged_etag": true' in second.output
    assert bdnb_server.downloads == 1
    assert _task_runs(database_url) == [
        ("sync_referentiel_adresse_bdnb", "succeeded", None),
        ("sync_referentiel_adresse_bdnb", "succeeded", None),
    ]


def test_bootstrap_then_sync_end_to_end(
    test_db_session_scope, empty_address_tables, merged_settings
):
    """GIVEN a seeded BDNB source and a BAN file
    WHEN bootstrap builds the table, then sync applies a new BAN file
    THEN the table holds the merge and only the changed rows are written;
    a dry run counts without writing, the live run applies it."""
    database_url = test_db_session_scope.sync_url
    _seed_bdnb(database_url)
    ban_server = Server(_ban_gz(BAN_ROW, BAN_OTHER), etag='"v1"')
    bdnb_server = Server(_bdnb_archive(BDNB_ROW))

    boot = _invoke(
        ["bootstrap", "--ban-url", BAN_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert boot.exit_code == 0, boot.output
    assert '"merged_rows"' in boot.output
    assert _task_runs(database_url) == [("sync_referentiel_adresse", "succeeded", None)]
    rows = _adresse_rows(database_url)
    assert [row[0] for row in rows] == ["75056_0001", "75056_0002"]
    # the BAN wins over the BDNB on the shared key
    assert rows[0][2] == "Rue de Rivoli"

    # Second BAN millésime: one new address.
    ban_server.payload = _ban_gz(BAN_ROW, BAN_OTHER, BAN_THIRD)
    ban_server.etag = '"v2"'

    dry = _invoke(
        ["sync", "--ban-url", BAN_URL, "--dry-run"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert dry.exit_code == 0, dry.output
    assert '"dry_run": true' in dry.output
    assert '"inserted": 1' in dry.output
    assert len(_adresse_rows(database_url)) == 2

    live = _invoke(
        ["sync", "--ban-url", BAN_URL],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert live.exit_code == 0, live.output
    assert '"dry_run": false' in live.output
    assert '"inserted": 1' in live.output
    assert [row[0] for row in _adresse_rows(database_url)] == [
        "75056_0001",
        "75056_0002",
        "75056_0003",
    ]

    # Third BAN millésime with an update, an insert and a delete of 0002:
    # the delete ratio is lifted in these test settings.
    ban_server.payload = _ban_gz(
        BAN_ROW.replace("Rue de Rivoli", "Rue de Rivoli Updated"),
        BAN_THIRD,
        BAN_FOURTH,
    )
    ban_server.etag = '"v3"'

    forced = _invoke(
        ["sync", "--ban-url", BAN_URL, "--allow-mass-delete"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert forced.exit_code == 0, forced.output
    rows = _adresse_rows(database_url)
    assert [row[0] for row in rows] == ["75056_0001", "75056_0003", "75056_0004"]
    assert rows[0][2] == "Rue de Rivoli Updated"


def test_bootstrap_refuses_a_populated_table_unless_forced(
    test_db_session_scope, empty_address_tables, merged_settings
):
    """GIVEN a referentiel_adresse that already holds rows
    WHEN bootstrap runs without --force
    THEN it exits 1 without touching the table; with --force it rebuilds it."""
    database_url = test_db_session_scope.sync_url
    _seed_bdnb(database_url)
    ban_server = Server(_ban_gz(BAN_ROW, BAN_OTHER))
    bdnb_server = Server(_bdnb_archive(BDNB_ROW))

    first = _invoke(
        ["bootstrap", "--ban-url", BAN_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert first.exit_code == 0, first.output

    second = _invoke(
        ["bootstrap", "--ban-url", BAN_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert second.exit_code == 1
    assert "already holds addresses" in second.output
    assert [row[1] for row in _task_runs(database_url)] == [
        "succeeded",
        "failed",
    ]

    forced = _invoke(
        ["bootstrap", "--ban-url", BAN_URL, "--min-rows", "1", "--force"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert forced.exit_code == 0, forced.output
    assert len(_adresse_rows(database_url)) == 2


def test_sync_failure_on_the_mass_delete_breaker_exits_1_and_writes_nothing(
    test_db_session_scope,
    empty_address_tables,
    merged_settings,
    monkeypatch,
):
    """GIVEN a BAN file deleting a majority of the table and the delete ratio
    at its default
    WHEN sync runs without --allow-mass-delete
    THEN it exits 1 before writing anything."""
    database_url = test_db_session_scope.sync_url
    merged_settings.ban_sync_max_delete_ratio = 0.05
    _seed_bdnb(database_url)
    ban_server = Server(_ban_gz(BAN_ROW, BAN_OTHER, BAN_THIRD, BAN_FOURTH))
    bdnb_server = Server(_bdnb_archive(BDNB_ROW))

    boot = _invoke(
        ["bootstrap", "--ban-url", BAN_URL, "--min-rows", "1"],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )
    assert boot.exit_code == 0, boot.output

    ban_server.payload = _ban_gz(BAN_ROW)
    ban_server.etag = '"v2"'
    refused = _invoke(
        ["sync", "--ban-url", BAN_URL],
        database_url=database_url,
        ban_server=ban_server,
        bdnb_server=bdnb_server,
    )

    assert refused.exit_code == 1
    assert "delete" in refused.output
    assert len(_adresse_rows(database_url)) == 4
    assert [row[1] for row in _task_runs(database_url)] == [
        "succeeded",
        "failed",
    ]
