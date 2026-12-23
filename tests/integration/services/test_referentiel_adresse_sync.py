"""Integration tests for the address referentiel sync, on a real database.

The BAN file is built in memory and served by an ``httpx.MockTransport``; the
passes do the rest for real: the server-side cursor extractions, the bucketed
merge and diff, the batched writes, the shadow-table bootstrap with its GiST
index, and the ``adresse`` cache synchronization chained after them.

The sessions commit for real — the worker threads read the database through
their own connections, and the rows they write must be visible to the
assertions — so each test starts from tables it empties itself.
"""

import asyncio
import gzip
import threading
from types import SimpleNamespace

import httpx
import pytest
from shapely import Point
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncEnvironmentError,
)
from app.models.admin_task_run import AdminTaskRun
from app.models.referentiel.adresse import ReferentielAdresse
from app.services import bdnb_adresse, referentiel_load
from app.services.referentiel_adresse_sync import (
    SHADOW_TABLE,
    TABLE_NAME,
    TASK_NAME,
    WORK_SCHEMA,
    SyncCounts,
    _load_bootstrap,
    _swap_into_public,
    bootstrap_referentiel_adresse,
    sync_referentiel_adresse,
)
from app.services.referentiel_repository import fetch_addresses_around_rows
from app.services.referentiel_sample import open_connection
from app.services.referentiel_write_repository import ReferentielWriteRepository
from app.worker.tasks.adresse_sync import ADRESSE_SYNC_LOCK, sync_adresses_periodic

from tests.factory.adresse import AdresseFactory
from tests.factory.site import SiteFactory


HEADER = "id;numero;rep;nom_voie;nom_ld;code_postal;code_insee;nom_commune;lon;lat"
# 12 rue de Rivoli, Paris.
ROW = "75056_0001;12;;Rue de Rivoli;;75001;75056;Paris;2.3522;48.8566"
# 3 bis avenue des Amis, Paris.
OTHER_ROW = "75056_0002;3;bis;Avenue des Amis;;75001;75056;Paris;2.36;48.86"
BAN_URL = "https://adresse.test/adresses-france.csv.gz"


def _csv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")


def _gz(*rows: str) -> bytes:
    return gzip.compress(_csv(*rows))


class BanServer:
    """The BAN file, served over ``httpx.MockTransport``."""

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


# --- the database, seeded and read through SQL -------------------------------


def _seed_adresse(
    database_url: str,
    key: str,
    *,
    numero: int | None = 12,
    rep: str | None = None,
    nom_voie: str | None = "Rue de Rivoli",
    code_postal: str = "75001",
    code_insee: str = "75056",
    nom_commune: str = "Paris",
    nom_ld: str | None = None,
    lon: float | None = 2.3522,
    lat: float | None = 48.8566,
) -> None:
    """One ``referentiel_adresse`` row, committed for real."""
    position = None if lon is None else f"SRID=4326;POINT({lon} {lat})"
    with open_connection(database_url) as conn:
        conn.execute(
            "INSERT INTO public.referentiel_adresse (cle_interop_ban, numero,"
            " rep, nom_voie, code_postal, code_insee, nom_commune, nom_ld,"
            " position) VALUES (%s, %s, %s, %s, %s, %s, %s, %s,"
            " ST_GeomFromEWKT(%s))",
            (
                key,
                numero,
                rep,
                nom_voie,
                code_postal,
                code_insee,
                nom_commune,
                nom_ld,
                position,
            ),
        )
        conn.commit()


def _seed_bdnb(
    database_url: str,
    key: str,
    *,
    numero: int | None = 12,
    rep: str | None = None,
    nom_voie: str | None = "Rue BDNB",
    code_postal: str = "75001",
    code_insee: str = "75056",
    nom_commune: str = "Paris",
    nom_ld: str | None = "",
    lon: float | None = -61.5,
    lat: float | None = 16.2,
) -> None:
    """One ``referentiel_adresse_bdnb`` row, committed for real."""
    with open_connection(database_url) as conn:
        conn.execute(
            "INSERT INTO public.referentiel_adresse_bdnb (cle_interop_ban,"
            " numero, rep, nom_voie, code_postal, code_insee, nom_commune,"
            " nom_ld, lon, lat) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                key,
                numero,
                rep,
                nom_voie,
                code_postal,
                code_insee,
                nom_commune,
                nom_ld,
                lon,
                lat,
            ),
        )
        conn.commit()


def _seed_bdnb_only(database_url: str, key: str = "75056_0001") -> None:
    """A BDNB source row that changes nothing to the merge of its own key.

    A test that only needs the source table to hold something seeds the key of
    its BAN file with a NULL lieu-dit: the merge keeps the BAN row as it is and
    adds no address of its own.
    """
    _seed_bdnb(database_url, key, nom_ld=None)


def _rows(database_url: str) -> list[tuple]:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal,"
            " code_insee, nom_commune, nom_ld, ST_X(position) AS lon,"
            " ST_Y(position) AS lat FROM public.referentiel_adresse"
            " ORDER BY cle_interop_ban"
        ).fetchall()


def _constraints(database_url: str) -> list[str]:
    with open_connection(database_url) as conn:
        rows = conn.execute(
            "SELECT conname FROM pg_constraint"
            " WHERE conrelid = 'public.referentiel_adresse'::regclass"
            " AND contype = 'p'"
        ).fetchall()
    return [row[0] for row in rows]


def _indexes(database_url: str) -> list[str]:
    with open_connection(database_url) as conn:
        rows = conn.execute(
            "SELECT indexname FROM pg_indexes"
            " WHERE schemaname = 'public' AND tablename = 'referentiel_adresse'"
        ).fetchall()
    return sorted(row[0] for row in rows)


def _table_comment(database_url: str) -> str | None:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT obj_description('public.referentiel_adresse'::regclass)"
        ).fetchone()[0]


def _column_comments(database_url: str) -> dict[str, str | None]:
    with open_connection(database_url) as conn:
        rows = conn.execute(
            """
            SELECT a.attname, col_description(a.attrelid, a.attnum)
            FROM pg_attribute a
            WHERE a.attrelid = 'public.referentiel_adresse'::regclass
              AND a.attnum > 0 AND NOT a.attisdropped
            """
        ).fetchall()
    return {name: comment for name, comment in rows}


# --- fixtures ----------------------------------------------------------------


def _settings(**overrides) -> SimpleNamespace:
    values = {
        "ban_sync_enabled": True,
        "ban_sync_url": BAN_URL,
        "ban_sync_min_rows": 1,
        "ban_sync_min_existing_rows": 0,
        "ban_sync_max_delete_ratio": 1.0,
        "ban_sync_geometry_tolerance_m": 1.0,
        "ban_sync_batch_size": 2,
        "bdnb_sync_enabled": False,
        "bdnb_sync_min_rows": 1,
        "bdnb_sync_dataset_api_url": "https://www.data.gouv.fr/api/1/datasets/bdnb/",
        "bdnb_sync_url": "",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture
def merged_settings(monkeypatch):
    """Serve the sync's settings from this test's stub."""

    def _apply(**overrides) -> SimpleNamespace:
        values = _settings(**overrides)
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync.get_rnb_referentiel_settings",
            lambda: values,
        )
        monkeypatch.setattr(
            "app.services.bdnb_adresse.get_rnb_referentiel_settings", lambda: values
        )
        return values

    return _apply


@pytest.fixture
async def committed_session(integration_engine, test_db_session_scope):
    """A session whose commits are real: the worker threads read them.

    The tables are emptied before the session opens and once it is closed: a
    test that seeds rows on a connection of its own cannot leave them to the
    next one, and a session a test left a read transaction open would hold its
    lock and make the TRUNCATE wait for ever.
    """
    _empty_tables(test_db_session_scope.sync_url)
    factory = async_sessionmaker(integration_engine, expire_on_commit=False)
    async with factory() as session:
        yield session
    _empty_tables(test_db_session_scope.sync_url)


@pytest.fixture
def empty_address_tables(test_db_session_scope):
    """Leave the two address tables empty, before and after a test that seeds
    them on a connection of its own."""
    _empty_tables(test_db_session_scope.sync_url)
    yield
    _empty_tables(test_db_session_scope.sync_url)


def _empty_tables(database_url: str) -> None:
    """Leave the two address tables as the migrations built them.

    The task runs of the two syncs go too: their results are the watermarks the
    next test would compare its file with.
    """
    with open_connection(database_url) as conn:
        conn.execute("SET lock_timeout = '5s'")
        conn.execute("TRUNCATE public.referentiel_adresse")
        conn.execute("TRUNCATE public.referentiel_adresse_bdnb")
        conn.execute(f"DROP SCHEMA IF EXISTS {WORK_SCHEMA} CASCADE")
        conn.execute(
            "DELETE FROM admin_task_run WHERE task_name IN (%s, %s)",
            (TASK_NAME, bdnb_adresse.TASK_NAME),
        )
        conn.commit()


async def _record_succeeded(session, task_name: str, result: dict) -> None:
    """Store a succeeded task run, the watermark the next run compares with."""
    session.add(
        AdminTaskRun(
            task_name=task_name,
            status=WorkerJobStatusEnum.succeeded.value,
            result=result,
        )
    )
    await session.commit()


def _cache_jobs(connector, *, status: str | None = None) -> list[dict]:
    return [
        job
        for job in connector.jobs.values()
        if job["task_name"] == sync_adresses_periodic.name
        and (status is None or job["status"] == status)
    ]


def _assert_cache_job(connector) -> dict:
    jobs = _cache_jobs(connector, status="todo")
    assert len(jobs) == 1
    job = jobs[0]
    assert job["lock"] == ADRESSE_SYNC_LOCK
    assert job["queueing_lock"] == ADRESSE_SYNC_LOCK
    return job


async def _run_cache_job(job: dict, engine, monkeypatch) -> dict:
    monkeypatch.setattr(
        "app.worker.tasks.adresse_sync.require_session_factory",
        lambda: async_sessionmaker(engine, expire_on_commit=False),
    )
    return await sync_adresses_periodic(timestamp=job["args"]["timestamp"])


# --- bootstrap ---------------------------------------------------------------


class TestBootstrap:
    async def test_the_table_is_built_from_the_ban_merged_with_the_bdnb(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a BDNB source row and a BAN file holding the same key and
        another one
        WHEN the bootstrap runs
        THEN the table holds the merge — the BAN winning over the BDNB — and
        its rows are counted."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb(database_url, "75056_0001", numero=12, nom_voie="Rue BDNB")
        server = BanServer(_gz(ROW, OTHER_ROW))

        result = await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["ban_rows_valid"] == 2
        assert result["bdnb_rows"] == 1
        rows = _rows(database_url)
        assert [row[0] for row in rows] == ["75056_0001", "75056_0002"]
        rivoli = rows[0]
        assert rivoli[1:8] == (
            12,
            None,
            "Rue de Rivoli",
            "75001",
            "75056",
            "Paris",
            # the BDNB fills the BAN's NULL lieu-dit with the empty string the
            # table already holds for its own rows
            "",
        )
        assert round(rivoli[8], 4) == 2.3522
        assert round(rivoli[9], 4) == 48.8566
        job = _assert_cache_job(procrastinate_in_memory)
        assert result["adresse_cache_sync"] == {
            "job_id": job["id"],
            "queued": True,
            "already_queued": False,
        }
        assert server.downloads == 1

    async def test_the_table_carries_its_key_index_and_comments(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BDNB source row and a BAN file
        WHEN the bootstrap has swapped its table into public
        THEN the table carries the canonical primary key, the GiST index and the
        comments the model declares."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))

        await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        table = ReferentielAdresse.__table__
        assert _constraints(database_url) == [table.primary_key.name]
        assert "idx_referentiel_adresse_position" in _indexes(database_url)
        assert _table_comment(database_url) == table.comment
        assert _column_comments(database_url) == {
            column.name: column.comment for column in table.columns
        }

    async def test_the_spatial_query_finds_the_bootstrapped_rows(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a bootstrapped table
        WHEN the addresses around a point are queried
        THEN the bootstrapped rows are found: the GiST index serves the suggestion
        query."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))

        await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        found = await fetch_addresses_around_rows(
            committed_session, Point(2.3522, 48.8566), 50, 10, None
        )

        assert [row["cle_interop_ban"] for row in found] == ["75056_0001"]

    async def test_a_populated_table_is_refused_before_the_download(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a table that already holds addresses
        WHEN a bootstrap runs without ``force``
        THEN it is refused: the bootstrap loads an empty environment."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_adresse(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncEnvironmentError, match="already holds"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=1,
                database_url=database_url,
                transport=server.transport,
            )

        assert server.downloads == 0
        assert [row[0] for row in _rows(database_url)] == ["75056_0009"]

    async def test_force_replaces_the_populated_table(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a table that already holds an address
        WHEN a bootstrap runs with ``force``
        THEN the table is replaced with the merged rows."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            force=True,
            database_url=database_url,
            transport=server.transport,
        )

        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_a_merge_under_the_floor_leaves_the_table_empty(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BAN file under the row floor
        WHEN the bootstrap runs
        THEN the circuit breaker closes before anything is copied."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="floor"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=10,
                database_url=database_url,
                transport=server.transport,
            )

        assert _rows(database_url) == []

    async def test_the_floor_counts_the_ban_rows_not_the_merged_ones(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a truncated BAN file of one valid row and a BDNB address of
        its own, so that the merge holds the two rows the floor asks for
        WHEN the bootstrap runs
        THEN the floor is measured on the BAN rows alone and refuses: the
        addresses of the BDNB do not vouch for a file."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="floor"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=2,
                database_url=database_url,
                transport=server.transport,
            )

        assert _rows(database_url) == []

    async def test_an_empty_bdnb_source_is_refused(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN no BDNB millésime loaded at all
        WHEN the bootstrap runs without ``skip_bdnb``
        THEN it refuses: the table would hold the BAN addresses alone, and no
        later run would fill the BDNB ones."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="holds no"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=1,
                database_url=database_url,
                transport=server.transport,
            )

        assert _rows(database_url) == []
        assert server.downloads == 0

    async def test_the_bdnb_can_be_left_out(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a database holding a BDNB source and a BAN file
        WHEN the bootstrap runs with ``--skip-bdnb``
        THEN it loads the BAN alone, even on a database whose BDNB table cannot
        be read, and counts no BDNB rows."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        result = await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            skip_bdnb=True,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["bdnb_rows"] == 0
        assert result["bdnb_etag"] is None
        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_a_bootstrap_without_the_bdnb_does_not_watermark_it(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a BDNB millésime already loaded, and a bootstrap that left
        the BDNB out
        WHEN the next sync runs on the same BAN file and that millésime
        THEN it merges instead of skipping: the bootstrap recorded no BDNB
        ETag, so the millésime is still to be merged."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb_only(database_url)
        await _record_succeeded(
            committed_session,
            bdnb_adresse.TASK_NAME,
            {"etag": '"bdnb-2026"', "source_url": "https://bdnb.test/archive.tar.gz"},
        )
        server = BanServer(_gz(ROW))

        bootstrapped = await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            skip_bdnb=True,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, bootstrapped)

        synced = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert bootstrapped["bdnb_skipped"] is True
        assert synced["skipped_unchanged_etag"] is False
        assert synced["bdnb_etag"] == '"bdnb-2026"'
        assert server.downloads == 2

    async def test_a_millesime_the_bootstrap_left_out_is_still_merged(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a BDNB millésime whose ETag the app never saw — its table was
        filled outside the app — and a bootstrap that left the BDNB out
        WHEN the next sync runs on the same BAN file
        THEN it merges the millésime all the same: the bootstrap recorded that
        it skipped the BDNB, so nothing makes the pair look unchanged."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb_only(database_url)
        server = BanServer(_gz(ROW))

        bootstrapped = await bootstrap_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            min_rows=1,
            skip_bdnb=True,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, bootstrapped)

        synced = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert bootstrapped["bdnb_etag"] is None
        assert synced["skipped_unchanged_etag"] is False
        assert server.downloads == 2

    def test_the_swap_refuses_a_table_filled_meanwhile(
        self, test_db_session_scope, empty_address_tables
    ):
        """GIVEN a shadow table ready to swap in, and rows another writer
        committed into the target during the minutes the load took
        WHEN the swap runs without ``force``
        THEN the second check, under the exclusive lock, refuses it and the
        target keeps the rows that writer put there."""
        database_url = test_db_session_scope.sync_url
        _seed_adresse(database_url, "75056_0009")

        with open_connection(database_url) as conn:
            referentiel_load.create_shadow_table(
                conn,
                schema=WORK_SCHEMA,
                shadow_table=SHADOW_TABLE,
                like_table=TABLE_NAME,
            )
            conn.commit()

            with pytest.raises(ReferentielSyncEnvironmentError, match="already holds"):
                _swap_into_public(conn, force=False)

        assert [row[0] for row in _rows(database_url)] == ["75056_0009"]


# --- the incremental sync ----------------------------------------------------


class TestSyncReferentielAdresse:
    async def test_the_first_run_inserts_the_merged_rows(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BDNB source row and a BAN file of two rows
        WHEN the sync runs for the first time
        THEN the merged rows are inserted."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_bdnb(database_url, "75056_0002")
        server = BanServer(_gz(ROW, OTHER_ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["inserted"] == 2
        assert result["updated"] == 0
        assert result["deleted"] == 0
        assert [row[0] for row in _rows(database_url)] == ["75056_0001", "75056_0002"]

    async def test_an_unchanged_etag_is_not_downloaded_again(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync whose cache job exhausted its retries
        WHEN it runs again on the same ETag
        THEN it downloads nothing but queues a fresh, locked cache refresh."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        first_job = _assert_cache_job(procrastinate_in_memory)
        first_job["status"] = "failed"

        second = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is True
        assert second["etag"] == '"v1"'
        assert "inserted" not in second
        second_job = _assert_cache_job(procrastinate_in_memory)
        assert second_job["id"] != first_job["id"]
        assert second["adresse_cache_sync"] == {
            "job_id": second_job["id"],
            "queued": True,
            "already_queued": False,
        }
        assert server.downloads == 1

    async def test_a_successful_cache_job_is_not_deferred_again(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync whose cache job also succeeded
        WHEN the sync runs again on the same ETag
        THEN it downloads nothing and defers no new cache job."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        job = _assert_cache_job(procrastinate_in_memory)
        job["status"] = "succeeded"

        second = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is True
        assert "adresse_cache_sync" not in second
        assert len(_cache_jobs(procrastinate_in_memory)) == 1
        assert server.downloads == 1

    async def test_a_new_bdnb_millesime_merges_again(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BAN file whose ETag did not move and a BDNB millésime loaded
        since the last run (its ETag is new)
        WHEN the sync runs
        THEN it merges again: the fingerprint covers the BDNB ETag too."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        await _record_succeeded(
            committed_session,
            bdnb_adresse.TASK_NAME,
            {"etag": '"bdnb-2026"', "source_url": "https://bdnb.test/archive.tar.gz"},
        )

        second = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is False
        assert second["bdnb_etag"] == '"bdnb-2026"'
        assert server.downloads == 2

    async def test_the_diff_updates_inserts_and_deletes(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a table holding an unchanged row, a changed one and a row the
        merge no longer has
        WHEN the sync runs
        THEN each one gets what the diff asks for, and nothing else."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0001")
        _seed_adresse(database_url, "75056_0002", nom_voie="Ancienne Avenue")
        _seed_adresse(database_url, "75056_0003")
        server = BanServer(
            _gz(ROW, OTHER_ROW, "75056_0004;5;;Rue Neuve;;75001;75056;Paris;2.36;48.86")
        )

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert (result["inserted"], result["updated"], result["unchanged"]) == (
            1,
            1,
            1,
        )
        assert result["deleted"] == 1
        rows = {row[0]: row for row in _rows(database_url)}
        assert sorted(rows) == ["75056_0001", "75056_0002", "75056_0004"]
        assert rows["75056_0002"][3] == "Avenue des Amis"

    async def test_a_position_under_the_tolerance_is_not_rewritten(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a table row whose position is fifteen centimetres away from the BAN one
        WHEN the sync runs
        THEN the row is counted as unchanged and not rewritten."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0001", lon=2.3522, lat=48.8566015)
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert (result["updated"], result["unchanged"]) == (0, 1)

    async def test_a_dry_run_counts_without_writing(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a changed address and a dry run
        WHEN the sync runs
        THEN the counters are there, the table is untouched, and the run is not
        a watermark: no run had merged the file before, so the next one reads
        it again."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0001", nom_voie="Ancienne Rue")
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            dry_run=True,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["dry_run"] is True
        assert result["updated"] == 1
        assert "etag" not in result
        assert _rows(database_url)[0][3] == "Ancienne Rue"
        assert _cache_jobs(procrastinate_in_memory) == []

        await _record_succeeded(committed_session, TASK_NAME, result)
        forced = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert forced["skipped_unchanged_etag"] is False
        assert server.downloads == 2
        assert _rows(database_url)[0][3] == "Rue de Rivoli"
        _assert_cache_job(procrastinate_in_memory)

    async def test_a_dry_run_does_not_hide_the_previous_watermark(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync on a BAN ETag, then a dry run recorded as
        succeeded at that same ETag
        WHEN the scheduled run comes
        THEN it skips the file: the watermark is still the last run that wrote
        something, not the dry run that only counted it."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0001", nom_voie="Ancienne Rue")
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        job = _assert_cache_job(procrastinate_in_memory)
        job["status"] = "succeeded"

        dry = await sync_referentiel_adresse(
            committed_session,
            dry_run=True,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, dry)
        scheduled = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert dry["dry_run"] is True
        assert dry["updated"] == 0
        assert scheduled["skipped_unchanged_etag"] is True
        assert scheduled["etag"] == '"v1"'
        assert server.downloads == 2

    async def test_a_dry_run_does_not_load_the_bdnb_source(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN an enabled BDNB sync
        WHEN the sync runs as a dry run
        THEN the BDNB load is not even considered: a dry run writes nothing,
        the source table included."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings(bdnb_sync_enabled=True)
        probed: list[bool] = []
        loaded: list[dict] = []

        async def _fake_probe(session):
            probed.append(True)
            return False

        async def _fake_sync(session, **kwargs):
            loaded.append(kwargs)
            return {"etag": '"bdnb-2026"'}

        monkeypatch.setattr(bdnb_adresse, "bdnb_source_is_loaded", _fake_probe)
        monkeypatch.setattr(bdnb_adresse, "sync_bdnb_adresse", _fake_sync)
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            dry_run=True,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["dry_run"] is True
        assert probed == []
        assert loaded == []
        assert _rows(database_url) == []

    async def test_an_empty_bdnb_source_refuses_the_merge(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BDNB source table empty and its load disabled
        WHEN the sync runs
        THEN it refuses before downloading anything: the merge would drop every
        address only the BDNB knows."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        _seed_adresse(database_url, "75056_0001")
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="holds no"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        assert server.downloads == 0
        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_the_disabled_sync_does_not_even_download(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN the BAN sync disabled in the settings
        WHEN the sync runs
        THEN it answers that it is disabled and downloads nothing."""
        database_url = test_db_session_scope.sync_url
        merged_settings(ban_sync_enabled=False)
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["enabled"] is False
        assert server.downloads == 0
        assert _rows(database_url) == []

    async def test_a_file_under_the_floor_leaves_the_table_in_place(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BAN file under the configured row floor and a table holding a row
        WHEN the sync runs
        THEN the circuit breaker opens and the table keeps its rows."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings(ban_sync_min_rows=10)
        _seed_adresse(database_url, "75056_0001")
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="floor"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_a_sample_table_is_refused_before_the_download(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a table the size of a sample
        WHEN an incremental sync runs
        THEN it is refused before the file is transferred."""
        database_url = test_db_session_scope.sync_url
        merged_settings(ban_sync_min_existing_rows=1_000_000)
        _seed_adresse(database_url, "75056_0001")
        server = BanServer(_gz(ROW))

        with pytest.raises(ReferentielSyncEnvironmentError, match="sample"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        assert server.downloads == 0

    async def test_a_mass_delete_opens_the_circuit_breaker(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BAN file that would delete the whole table
        WHEN the sync runs with a 5 % ceiling
        THEN nothing is deleted."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url, "75056_0003")
        merged_settings(ban_sync_max_delete_ratio=0.05)
        _seed_adresse(database_url, "75056_0001")
        _seed_adresse(database_url, "75056_0002")
        server = BanServer(_gz("75056_0003;5;;Rue Neuve;;75001;75056;Paris;2.36;48.86"))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="would delete"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        assert sorted(row[0] for row in _rows(database_url)) == [
            "75056_0001",
            "75056_0002",
        ]

    async def test_allow_mass_delete_lets_the_deletion_through(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
    ):
        """GIVEN a BAN file that would delete a table row and mass deletion allowed
        WHEN the sync runs with a 5 % ceiling
        THEN the table row is deleted and the BAN row inserted."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings(ban_sync_max_delete_ratio=0.05)
        _seed_adresse(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            allow_mass_delete=True,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["deleted"] == 1
        assert result["inserted"] == 1

    async def test_force_syncs_the_adresse_cache_though_nothing_changed(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a table row identical to the merged one
        WHEN the sync runs with ``force``
        THEN the pass writes nothing and the adresse cache is refreshed all the same."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        _seed_adresse(database_url, "75056_0001")
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            force=True,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["inserted"] + result["updated"] + result["deleted"] == 0
        assert result["adresse_cache_sync"]["queued"] is True
        _assert_cache_job(procrastinate_in_memory)

    async def test_a_zero_diff_refreshes_nothing_at_a_new_etag(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync whose cache refresh went through, then a new
        BAN ETag that changes no address
        WHEN the sync runs on that file
        THEN the table is not written to and the cache is not refreshed again:
        a new ETag alone is not a reason to re-read what the sites point at."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        _seed_adresse(database_url, "75056_0001", nom_voie="Ancienne Rue")
        merged_settings()
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        job = _assert_cache_job(procrastinate_in_memory)
        job["status"] = "succeeded"
        server.etag = '"v2"'

        second = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert first["updated"] == 1
        assert second["inserted"] + second["updated"] + second["deleted"] == 0
        assert "adresse_cache_sync" not in second
        assert len(_cache_jobs(procrastinate_in_memory)) == 1
        await _record_succeeded(committed_session, TASK_NAME, second)

        third = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert third["skipped_unchanged_etag"] is True
        assert "adresse_cache_sync" not in third
        assert len(_cache_jobs(procrastinate_in_memory)) == 1
        assert server.downloads == 2

    async def test_a_failed_new_source_recovers_despite_an_older_watermark(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync at a BAN ETag, then a new ETag whose cache refresh job
        failed
        WHEN the sync runs again on that new ETag
        THEN it defers a fresh cache job at its first attempt — an older watermark
        does not hide the failed handoff — and skips the file once that job has
        succeeded."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)
        first_job = _assert_cache_job(procrastinate_in_memory)
        first_job["status"] = "succeeded"

        server.payload = _gz(ROW, OTHER_ROW)
        server.etag = '"v2"'
        await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        second_job = _assert_cache_job(procrastinate_in_memory)
        second_job["status"] = "failed"

        third = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert third["inserted"] + third["updated"] + third["deleted"] == 0
        third_job = _assert_cache_job(procrastinate_in_memory)
        assert third["adresse_cache_sync"]["job_id"] == third_job["id"]
        assert third_job["id"] not in {first_job["id"], second_job["id"]}
        assert third_job["id"] > second_job["id"]
        assert third_job["args"]["attempt"] == 0
        assert len(_cache_jobs(procrastinate_in_memory)) == 3

        third_job["status"] = "succeeded"
        await _record_succeeded(committed_session, TASK_NAME, third)
        fourth = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert fourth["skipped_unchanged_etag"] is True
        assert "adresse_cache_sync" not in fourth
        assert len(_cache_jobs(procrastinate_in_memory)) == 3
        assert server.downloads == 3

    async def test_a_partial_write_failure_still_defers_the_cache_refresh(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
        procrastinate_in_memory,
    ):
        """GIVEN a sync writing in batches of one row whose second batch fails
        WHEN the sync runs
        THEN the failure is raised after one committed row and the cache handoff is
        deferred all the same."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings(ban_sync_batch_size=1)
        server = BanServer(_gz(ROW, OTHER_ROW))
        original_upsert = ReferentielWriteRepository.upsert_rows
        calls = 0

        async def _fail_second_upsert(self, table, rows):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("second batch failed")
            return await original_upsert(self, table, rows)

        monkeypatch.setattr(
            ReferentielWriteRepository, "upsert_rows", _fail_second_upsert
        )

        with pytest.raises(RuntimeError, match="second batch failed"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        assert calls == 2
        assert len(_rows(database_url)) == 1
        _assert_cache_job(procrastinate_in_memory)

    async def test_a_zero_diff_retry_retries_a_failed_cache_handoff(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a sync whose write succeeded and whose cache handoff failed
        WHEN the sync runs again on the same file, with an empty diff
        THEN the handoff is retried and the result carries the queued cache sync."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        attempts = 0

        async def _fail_first_handoff():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("broker down")
            return {"job_id": 42, "queued": True, "already_queued": False}

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _fail_first_handoff,
        )

        with pytest.raises(RuntimeError, match="broker down"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["inserted"] + result["updated"] + result["deleted"] == 0
        assert result["adresse_cache_sync"] == {
            "job_id": 42,
            "queued": True,
            "already_queued": False,
        }
        assert attempts == 2

    async def test_an_empty_bdnb_source_is_loaded_first(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a BDNB sync that is enabled and an empty source table
        WHEN the BAN sync runs
        THEN the BDNB millésime is loaded before the merge, and its counters
        ride along in the result."""
        database_url = test_db_session_scope.sync_url
        merged_settings(bdnb_sync_enabled=True)
        loaded: list[object] = []

        async def _fake_sync(session, **kwargs):
            loaded.append(kwargs)
            _seed_bdnb_only(database_url)
            return {"etag": '"bdnb-2026"', "rows_loaded": 2}

        monkeypatch.setattr(bdnb_adresse, "sync_bdnb_adresse", _fake_sync)
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert loaded == [{"force": True}]
        assert result["bdnb_sync"] == {"etag": '"bdnb-2026"', "rows_loaded": 2}
        # the millésime loaded by this run is the one the result carries
        assert result["bdnb_etag"] == '"bdnb-2026"'
        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_a_millesime_this_run_loaded_is_merged_at_once(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
        procrastinate_in_memory,
    ):
        """GIVEN a succeeded sync whose result carries the BAN ETag the source
        still serves and no BDNB ETag at all, an empty BDNB source table and its
        sync enabled
        WHEN the next sync loads a millésime whose archive carries no ETag
        THEN that run merges it: a millésime loaded now has never been merged,
        whatever ETag it has."""
        database_url = test_db_session_scope.sync_url
        merged_settings(bdnb_sync_enabled=True)
        await _record_succeeded(
            committed_session,
            TASK_NAME,
            {"source_url": BAN_URL, "etag": '"v1"', "bdnb_etag": None},
        )

        async def _fake_sync(session, **kwargs):
            _seed_bdnb_only(database_url)
            return {"etag": None, "rows_loaded": 1}

        monkeypatch.setattr(bdnb_adresse, "sync_bdnb_adresse", _fake_sync)
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["skipped_unchanged_etag"] is False
        assert result["bdnb_sync"] == {"etag": None, "rows_loaded": 1}
        assert server.downloads == 1
        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_a_millesime_loaded_by_the_sync_is_the_next_runs_watermark(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
        procrastinate_in_memory,
    ):
        """GIVEN a millésime the address sync loaded itself (the source table was
        empty), recorded on its own task run
        WHEN it runs again on the same BAN ETag
        THEN it merges nothing again: the ETag of that load is what the run
        recorded, with no BDNB task run of its own."""
        database_url = test_db_session_scope.sync_url
        merged_settings(bdnb_sync_enabled=True)

        async def _fake_sync(session, **kwargs):
            _seed_bdnb_only(database_url)
            return {"etag": '"bdnb-2026"'}

        monkeypatch.setattr(bdnb_adresse, "sync_bdnb_adresse", _fake_sync)
        server = BanServer(_gz(ROW))
        first = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )
        await _record_succeeded(committed_session, TASK_NAME, first)

        second = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert first["bdnb_etag"] == '"bdnb-2026"'
        assert second["skipped_unchanged_etag"] is True
        job = _assert_cache_job(procrastinate_in_memory)
        assert second["adresse_cache_sync"] == {
            "job_id": job["id"],
            "queued": False,
            "already_queued": True,
        }
        assert server.downloads == 1

    async def test_the_bdnb_load_finds_no_lock_left_by_this_session(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a session that has just read the BDNB source is empty
        WHEN the load takes the table over on its own connection
        THEN the exclusive lock the swap needs is free — the read of the
        session was committed, not left holding the table."""
        database_url = test_db_session_scope.sync_url
        merged_settings(bdnb_sync_enabled=True)
        took: list[bool] = []

        async def _fake_sync(session, **kwargs):
            with open_connection(database_url) as conn:
                conn.execute("SET lock_timeout = '2s'")
                conn.execute("TRUNCATE public.referentiel_adresse_bdnb")
                conn.commit()
            took.append(True)
            _seed_bdnb_only(database_url)
            return {"etag": '"bdnb-2026"'}

        monkeypatch.setattr(bdnb_adresse, "sync_bdnb_adresse", _fake_sync)
        server = BanServer(_gz(ROW))

        await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert took == [True]
        assert [row[0] for row in _rows(database_url)] == ["75056_0001"]

    async def test_the_adresse_cache_follows_a_referentiel_update(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        integration_engine,
        monkeypatch,
        procrastinate_in_memory,
    ):
        """GIVEN an ``adresse`` row a site points at, holding an older street name than
        the merged one
        WHEN the sync runs and the deferred cache task is executed
        THEN the ``adresse`` row carries the merged values: sites and buildings read
        ``adresse``, not ``referentiel_adresse``."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        adresse = await AdresseFactory.create(
            session=committed_session,
            cle_interop_ban="75056_0001",
            numero=99,
            nom_voie="Ancienne Rue",
            position="POINT (2.4255611 48.8481729)",
        )
        await SiteFactory.create(session=committed_session, adresse_principale=adresse)
        await committed_session.commit()
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["adresse_cache_sync"]["queued"] is True
        job = _assert_cache_job(procrastinate_in_memory)
        cache_result = await _run_cache_job(job, integration_engine, monkeypatch)
        assert cache_result["updated"] == 1
        stored = (
            await committed_session.execute(
                text(
                    "SELECT numero, nom_voie FROM adresse"
                    " WHERE cle_interop_ban = '75056_0001'"
                )
            )
        ).one()
        assert tuple(stored) == (12, "Rue de Rivoli")

    async def test_a_referenced_address_survives_a_referentiel_deletion(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        integration_engine,
        monkeypatch,
        procrastinate_in_memory,
    ):
        """GIVEN a site pointing at an ``adresse`` row whose key the sync deletes from
        the referentiel
        WHEN the deferred cache task is executed
        THEN the ``adresse`` row is kept: the local row is what the site is
        located by."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        adresse = await AdresseFactory.create(
            session=committed_session, cle_interop_ban="75056_0009"
        )
        await SiteFactory.create(session=committed_session, adresse_principale=adresse)
        await committed_session.commit()
        _seed_adresse(database_url, "75056_0009")
        server = BanServer(_gz(ROW))

        result = await sync_referentiel_adresse(
            committed_session,
            url=BAN_URL,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["deleted"] == 1
        assert result["adresse_cache_sync"]["queued"] is True
        job = _assert_cache_job(procrastinate_in_memory)
        cache_result = await _run_cache_job(job, integration_engine, monkeypatch)
        assert cache_result["deleted_unreferenced"] == 0
        stored = (
            await committed_session.execute(
                text(
                    "SELECT count(*) FROM adresse WHERE cle_interop_ban = '75056_0009'"
                )
            )
        ).scalar()
        assert stored == 1


class TestCacheHandoffFailures:
    async def test_incremental_write_error_survives_a_handoff_error(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a write that fails and a cache handoff that fails too
        WHEN the incremental sync runs
        THEN the write error is the one raised."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))

        async def _fail_write(*args, **kwargs):
            raise RuntimeError("write failed")

        async def _fail_handoff():
            raise RuntimeError("broker down")

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync.apply_diff", _fail_write
        )
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _fail_handoff,
        )

        with pytest.raises(RuntimeError, match="write failed"):
            await sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )

    async def test_bootstrap_write_error_survives_a_handoff_error(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a bootstrap write that fails and a cache handoff that fails too
        WHEN the bootstrap runs
        THEN the write error is the one raised."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        server = BanServer(_gz(ROW))

        def _fail_write(**kwargs):
            kwargs["on_write_start"]()
            raise RuntimeError("bootstrap write failed")

        async def _fail_handoff():
            raise RuntimeError("broker down")

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._bootstrap", _fail_write
        )
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _fail_handoff,
        )

        with pytest.raises(RuntimeError, match="bootstrap write failed"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=1,
                skip_bdnb=True,
                database_url=database_url,
                transport=server.transport,
            )

    async def test_bootstrap_pre_write_failure_does_not_defer_the_cache(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a bootstrap that fails before it starts writing
        WHEN the bootstrap runs
        THEN the failure is raised and no cache handoff is deferred."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        server = BanServer(_gz(ROW))
        handoffs = 0

        def _fail_before_write(**kwargs):
            raise ReferentielSyncCircuitBreakerError("too few rows")

        async def _handoff():
            nonlocal handoffs
            handoffs += 1
            return {"queued": True, "already_queued": False}

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._bootstrap", _fail_before_write
        )
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _handoff,
        )

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="too few"):
            await bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=1,
                skip_bdnb=True,
                database_url=database_url,
                transport=server.transport,
            )

        assert handoffs == 0

    async def test_bootstrap_repeated_cancellation_waits_for_write_and_handoff(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN a bootstrap blocked in its write
        WHEN it is cancelled twice
        THEN it still runs the write and its cache handoff before the cancellation
        is raised."""
        database_url = test_db_session_scope.sync_url
        merged_settings()
        server = BanServer(_gz(ROW))
        started = threading.Event()
        release = threading.Event()
        events: list[str] = []

        def _blocked_bootstrap(**kwargs):
            started.set()
            assert release.wait(timeout=5)
            kwargs["on_write_start"]()
            events.append("write")
            return SyncCounts()

        async def _handoff():
            events.append("defer")
            return {"queued": True, "already_queued": False}

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._bootstrap", _blocked_bootstrap
        )
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _handoff,
        )

        task = asyncio.create_task(
            bootstrap_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                min_rows=1,
                skip_bdnb=True,
                database_url=database_url,
                transport=server.transport,
            )
        )
        assert await asyncio.to_thread(started.wait)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["write", "defer"]

    async def test_incremental_repeated_cancellation_waits_for_write_and_handoff(
        self,
        committed_session,
        test_db_session_scope,
        merged_settings,
        monkeypatch,
    ):
        """GIVEN an incremental sync blocked in its write
        WHEN it is cancelled twice
        THEN it still runs the write and its cache handoff before the cancellation
        is raised."""
        database_url = test_db_session_scope.sync_url
        _seed_bdnb_only(database_url)
        merged_settings()
        server = BanServer(_gz(ROW))
        started = asyncio.Event()
        release = asyncio.Event()
        events: list[str] = []

        async def _blocked_apply(*args, **kwargs):
            started.set()
            await release.wait()
            events.append("write")

        async def _handoff():
            events.append("defer")
            return {"job_id": 42, "queued": True, "already_queued": False}

        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync.apply_diff", _blocked_apply
        )
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync._defer_adresse_cache_sync",
            _handoff,
        )

        task = asyncio.create_task(
            sync_referentiel_adresse(
                committed_session,
                url=BAN_URL,
                database_url=database_url,
                transport=server.transport,
            )
        )
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert events == ["write", "defer"]

    def test_bootstrap_guard_does_not_mark_the_write_phase(
        self, test_db_session_scope, empty_address_tables, tmp_path
    ):
        """GIVEN a populated table and a bootstrap run without ``force``
        WHEN the bootstrap guard refuses it
        THEN the write phase callback is never called."""
        database_url = test_db_session_scope.sync_url
        _seed_adresse(database_url, "75056_0001")
        marked = False

        def _mark_write():
            nonlocal marked
            marked = True

        with pytest.raises(ReferentielSyncEnvironmentError, match="already holds"):
            _load_bootstrap(
                database_url,
                tmp_path,
                force=False,
                on_write_start=_mark_write,
            )

        assert marked is False
