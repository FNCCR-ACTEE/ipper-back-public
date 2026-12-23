"""Integration tests for the BDNB address load, end to end on a real database.

The archive is built in memory and served by an ``httpx.MockTransport``; the
loader does the rest for real: streaming, normalization, deduplication, shadow
schema, primary key, comments, and the swap into ``public``.
"""

import io
import tarfile

import httpx
import psycopg
import pytest

from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.referentiel import ReferentielSyncCircuitBreakerError
from app.models.admin_task_run import AdminTaskRun
from app.models.referentiel.adresse_bdnb import ReferentielAdresseBdnb
from app.services import referentiel_load
from app.services.bdnb_adresse import TASK_NAME, WORK_SCHEMA, sync_bdnb_adresse
from app.services.referentiel_sample import open_connection


HEADER = (
    "cle_interop_adr;numero;rep;type_voie;nom_voie;code_postal;"
    "code_commune_insee;libelle_commune;geom_adresse"
)
ARCHIVE_URL = "https://files.test/open_data_millesime_2025-07-b_france_csv.tar.gz"
# 12 rue de Rivoli and 3 bis chemin des Amis (Ajaccio), plus a duplicate of the
# first row without a position: the deduplication must keep the located one.
ROWS = (
    "75056_0001;12;;RUE;de Rivoli;75001;75056;Paris;POINT (652469.02 6862035.26)",
    "75056_0001;12;;RUE;de Rivoli;75001;75056;Paris;",
    "2A004_0001;3;bis;CHEMIN;des Amis;20100;2A004;Ajaccio;POINT (1213000 6915000)",
)


def _archive(*rows: str) -> bytes:
    payload = ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo("./csv/adresse.csv")
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


class BdnbServer:
    """A data.gouv.fr archive, served over ``httpx.MockTransport``."""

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


@pytest.fixture
def empty_adresse_bdnb(test_db_session_scope):
    """Leave the table as the migration built it: other tests expect it empty."""
    yield
    with open_connection(test_db_session_scope.sync_url) as conn:
        conn.execute("TRUNCATE public.referentiel_adresse_bdnb")
        conn.execute(f"DROP SCHEMA IF EXISTS {WORK_SCHEMA} CASCADE")
        conn.commit()


def _rows(database_url: str) -> list[tuple]:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal,"
            " code_insee, nom_commune, nom_ld, lon, lat"
            " FROM public.referentiel_adresse_bdnb ORDER BY cle_interop_ban"
        ).fetchall()


def _table_comment(database_url: str) -> str | None:
    with open_connection(database_url) as conn:
        return conn.execute(
            "SELECT obj_description('public.referentiel_adresse_bdnb'::regclass)"
        ).fetchone()[0]


def _column_comments(database_url: str) -> dict[str, str | None]:
    with open_connection(database_url) as conn:
        rows = conn.execute(
            """
            SELECT a.attname, col_description(a.attrelid, a.attnum)
            FROM pg_attribute a
            WHERE a.attrelid = 'public.referentiel_adresse_bdnb'::regclass
              AND a.attnum > 0 AND NOT a.attisdropped
            """
        ).fetchall()
    return {name: comment for name, comment in rows}


def _constraints(database_url: str) -> list[str]:
    with open_connection(database_url) as conn:
        rows = conn.execute(
            "SELECT conname FROM pg_constraint"
            " WHERE conrelid = 'public.referentiel_adresse_bdnb'::regclass"
            " AND contype = 'p'"
        ).fetchall()
    return [row[0] for row in rows]


def _work_schema_exists(database_url: str) -> bool:
    with open_connection(database_url) as conn:
        return bool(
            conn.execute(
                "SELECT EXISTS (SELECT 1 FROM information_schema.schemata"
                " WHERE schema_name = %s)",
                (WORK_SCHEMA,),
            ).fetchone()[0]
        )


class TestBdnbAdresseLoad:
    async def test_the_table_is_replaced_with_the_archive_rows(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a BDNB archive served over HTTP
        WHEN the sync runs
        THEN the shadow table is swapped into public, deduplicated, with its
        primary key and the comments of the model."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url

        result = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["skipped_unchanged_etag"] is False
        assert result["source_url"] == ARCHIVE_URL
        assert result["etag"] == '"v1"'
        assert result["rows_read"] == 3
        assert result["rows_rejected"] == 0
        assert result["duplicates_dropped"] == 1
        assert result["rows_loaded"] == 2
        assert server.downloads == 1

        rows = _rows(database_url)
        assert [row[0] for row in rows] == ["2A004_0001", "75056_0001"]
        paris = rows[1]
        assert paris[1:8] == (
            12,
            None,
            "RUE de Rivoli",
            "75001",
            "75056",
            "Paris",
            "",
        )
        assert round(paris[8], 4) == 2.3522
        assert round(paris[9], 4) == 48.8566

    async def test_the_primary_key_and_the_comments_are_the_model_ones(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a BDNB archive served over HTTP
        WHEN the sync has swapped its table into public
        THEN the canonical primary key and the comments ``alembic check``
        compares are the model's: the loader owns the shape of what it loads."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url

        await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        table = ReferentielAdresseBdnb.__table__
        assert _constraints(database_url) == [table.primary_key.name]
        assert _table_comment(database_url) == table.comment
        assert _column_comments(database_url) == {
            column.name: column.comment for column in table.columns
        }

    async def test_an_unchanged_etag_is_not_downloaded_again(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a sync whose result was stored as a succeeded task run
        WHEN it runs again on the same ETag
        THEN it answers without downloading anything."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        first = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )
        integration_db_session.add(
            AdminTaskRun(
                task_name=TASK_NAME,
                status=WorkerJobStatusEnum.succeeded.value,
                result=first,
            )
        )
        await integration_db_session.flush()

        second = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is True
        assert second["etag"] == '"v1"'
        assert "rows_loaded" not in second
        assert server.downloads == 1

    async def test_a_failed_run_is_not_a_watermark(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN the last run of the task failed on the same ETag
        WHEN the sync runs again
        THEN the archive is read: only a succeeded run says what was loaded."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        integration_db_session.add(
            AdminTaskRun(
                task_name=TASK_NAME,
                status=WorkerJobStatusEnum.failed.value,
                result={"source_url": ARCHIVE_URL, "etag": '"v1"'},
            )
        )
        await integration_db_session.flush()

        result = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert result["skipped_unchanged_etag"] is False
        assert result["rows_loaded"] == 2
        assert server.downloads == 1

    async def test_a_new_etag_is_read_again(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a millésime the publisher replaced, carrying a new ETag
        WHEN the sync runs again
        THEN the archive is read again even though the URL did not move."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        first = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )
        integration_db_session.add(
            AdminTaskRun(
                task_name=TASK_NAME,
                status=WorkerJobStatusEnum.succeeded.value,
                result=first,
            )
        )
        await integration_db_session.flush()
        server.etag = '"v2"'

        second = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is False
        assert second["etag"] == '"v2"'
        assert server.downloads == 2
        assert [row[0] for row in _rows(database_url)] == ["2A004_0001", "75056_0001"]

    async def test_force_reads_the_archive_again(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a table loaded from this exact archive
        WHEN the sync runs with force
        THEN the archive is downloaded and loaded again."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        first = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )
        integration_db_session.add(
            AdminTaskRun(
                task_name=TASK_NAME,
                status=WorkerJobStatusEnum.succeeded.value,
                result=first,
            )
        )
        await integration_db_session.flush()

        forced = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
            force=True,
        )

        assert forced["skipped_unchanged_etag"] is False
        assert forced["rows_loaded"] == 2
        assert server.downloads == 2

    async def test_an_empty_table_is_read_again_on_an_unchanged_etag(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a succeeded run whose table was emptied since — a downgrade
        followed by an upgrade, a TRUNCATE or a DROP
        WHEN the sync runs again on the same ETag
        THEN the archive is read again: the watermark alone would leave the
        table empty."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        first = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )
        integration_db_session.add(
            AdminTaskRun(
                task_name=TASK_NAME,
                status=WorkerJobStatusEnum.succeeded.value,
                result=first,
            )
        )
        await integration_db_session.commit()
        with open_connection(database_url) as conn:
            conn.execute("TRUNCATE public.referentiel_adresse_bdnb")
            conn.commit()

        second = await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        assert second["skipped_unchanged_etag"] is False
        assert second["rows_loaded"] == 2
        assert server.downloads == 2
        assert [row[0] for row in _rows(database_url)] == ["2A004_0001", "75056_0001"]

    async def test_a_failure_after_the_copy_drops_the_work_schema(
        self,
        integration_db_session,
        test_db_session_scope,
        empty_adresse_bdnb,
        monkeypatch,
    ):
        """GIVEN a load whose primary key cannot be built
        WHEN the failure propagates
        THEN the work schema holding the copied rows is dropped, and public is
        left as it was."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url

        def _fail(*args, **kwargs):
            raise RuntimeError("disk is full")

        monkeypatch.setattr(referentiel_load, "build_primary_key", _fail)

        with pytest.raises(RuntimeError, match="disk is full"):
            await sync_bdnb_adresse(
                integration_db_session,
                url=ARCHIVE_URL,
                min_rows=1,
                database_url=database_url,
                transport=server.transport,
            )

        assert _work_schema_exists(database_url) is False
        assert _rows(database_url) == []

    async def test_a_failure_inside_the_copy_drops_the_aborted_work_schema(
        self,
        integration_db_session,
        test_db_session_scope,
        empty_adresse_bdnb,
        monkeypatch,
    ):
        """GIVEN a COPY that fails inside its transaction, leaving it aborted
        WHEN the failure propagates
        THEN the transaction is rolled back and the work schema is dropped: a
        failed statement is what a load failure looks like in practice."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url

        def _abort(conn, **kwargs):
            conn.execute("SELECT 1 / 0")

        monkeypatch.setattr(referentiel_load, "copy_rows", _abort)

        with pytest.raises(psycopg.errors.DivisionByZero):
            await sync_bdnb_adresse(
                integration_db_session,
                url=ARCHIVE_URL,
                min_rows=1,
                database_url=database_url,
                transport=server.transport,
            )

        assert _work_schema_exists(database_url) is False
        assert _rows(database_url) == []

    async def test_a_source_under_the_floor_leaves_the_table_in_place(
        self, integration_db_session, test_db_session_scope, empty_adresse_bdnb
    ):
        """GIVEN a populated table
        WHEN a source under the floor is loaded
        THEN the circuit breaker opens and the current rows are still there."""
        server = BdnbServer(_archive(*ROWS))
        database_url = test_db_session_scope.sync_url
        await sync_bdnb_adresse(
            integration_db_session,
            url=ARCHIVE_URL,
            min_rows=1,
            database_url=database_url,
            transport=server.transport,
        )

        with pytest.raises(ReferentielSyncCircuitBreakerError):
            await sync_bdnb_adresse(
                integration_db_session,
                url=ARCHIVE_URL,
                min_rows=1_000,
                database_url=database_url,
                transport=server.transport,
            )

        assert [row[0] for row in _rows(database_url)] == ["2A004_0001", "75056_0001"]
