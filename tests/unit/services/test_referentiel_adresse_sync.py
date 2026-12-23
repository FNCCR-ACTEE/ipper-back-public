"""Unit tests for the address referentiel sync: watermark, breakers, write rows.

No database and no network: the guards and the encodings are pinned on the
values they receive.
"""

import gzip
from types import SimpleNamespace

import httpx
import polars as pl
import pytest

from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncEnvironmentError,
)
from app.services.referentiel_adresse_sync import (
    BanSource,
    SyncCounts,
    _check_ban_floor,
    _check_incremental_target,
    _check_mass_delete,
    _existing_rows,
    bootstrap_referentiel_adresse,
    download_ban,
    same_source,
    upsert_rows,
)


BAN_URL = "https://adresse.test/adresses-france.csv.gz"


def _source(etag: str | None = '"v1"', url: str = BAN_URL) -> BanSource:
    return BanSource(url=url, etag=etag, last_modified=None, content_length=10)


def _previous(**overrides) -> dict:
    result = {"source_url": BAN_URL, "etag": '"v1"', "bdnb_etag": '"bdnb-1"'}
    result.update(overrides)
    return result


class TestSameSource:
    def test_the_same_file_and_the_same_bdnb_is_not_read_again(self):
        """GIVEN a previous run on the same BAN URL and ETag, and the same BDNB ETag
        WHEN the source is compared with the previous run
        THEN the pair is the same and the file is not read again."""
        assert same_source(_previous(), _source(), '"bdnb-1"') is True

    def test_a_first_run_always_reads_the_file(self):
        """GIVEN no previous run recorded
        WHEN the source is compared with that empty watermark
        THEN they are not the same source and the file is read."""
        assert same_source(None, _source(), '"bdnb-1"') is False

    def test_a_new_ban_etag_is_read_again(self):
        """GIVEN a previous run and a BAN source carrying a new ETag
        WHEN the two are compared
        THEN they are not the same source and the file is read again."""
        assert same_source(_previous(), _source(etag='"v2"'), '"bdnb-1"') is False

    def test_a_new_bdnb_millesime_is_merged_again_at_the_same_ban_etag(self):
        """GIVEN a BAN ETag that did not move and a BDNB millésime newer than the one
        the previous run recorded
        WHEN the source is compared with that run
        THEN they are not the same source: the BDNB ETag is part of the
        fingerprint, so the millésime is merged again."""
        assert same_source(_previous(), _source(), '"bdnb-2"') is False

    def test_another_url_is_not_the_same_source(self):
        """GIVEN a previous run and a source served at another URL
        WHEN the two are compared
        THEN they are not the same source."""
        other = _source(url="https://adresse.test/other.csv.gz")

        assert same_source(_previous(), other, '"bdnb-1"') is False

    def test_a_source_without_an_etag_is_read_every_time(self):
        """GIVEN a source carrying no ETag
        WHEN it is compared with a previous run
        THEN they are not the same source and the file is read every time."""
        assert same_source(_previous(), _source(etag=None), '"bdnb-1"') is False

    def test_a_missing_bdnb_watermark_matches_a_source_without_one(self):
        """GIVEN an environment whose BDNB table was loaded outside the app, with no
        BDNB ETag on either side
        WHEN the source and the previous run are compared
        THEN the pair is the same."""
        assert same_source(_previous(bdnb_etag=None), _source(), None) is True

    def test_a_bootstrap_that_left_the_bdnb_out_is_never_the_same_source(self):
        """GIVEN the watermark of a ``--skip-bdnb`` bootstrap, which merged no
        millésime at all
        WHEN it is compared with the source at the BAN ETag it recorded
        THEN they are not the same: the millésime the bootstrap left out is
        still to be merged."""
        previous = _previous(bdnb_etag=None, bdnb_skipped=True)

        assert same_source(previous, _source(), None) is False
        assert same_source(previous, _source(), '"bdnb-1"') is False


class TestGuards:
    def test_a_ban_file_under_the_floor_opens_the_circuit_breaker(self):
        """GIVEN a BAN file holding fewer valid rows than the floor
        WHEN the floor is checked
        THEN the circuit breaker opens."""
        with pytest.raises(ReferentielSyncCircuitBreakerError, match="floor"):
            _check_ban_floor(rows_valid=10, min_rows=11)

    def test_a_ban_file_at_the_floor_is_accepted(self):
        """GIVEN a BAN file holding exactly the floor number of valid rows
        WHEN the floor is checked
        THEN it is accepted."""
        _check_ban_floor(rows_valid=11, min_rows=11)

    def test_a_sample_table_is_refused(self):
        """GIVEN a table holding fewer rows than an incremental sync expects
        WHEN the target is checked
        THEN it is refused as a sample."""
        settings = SimpleNamespace(ban_sync_min_existing_rows=1_000_000)

        with pytest.raises(ReferentielSyncEnvironmentError, match="sample"):
            _check_incremental_target(current_rows=5, settings=settings)

    def test_a_full_table_is_accepted(self):
        """GIVEN a table holding at least the rows an incremental sync expects
        WHEN the target is checked
        THEN it is accepted."""
        settings = SimpleNamespace(ban_sync_min_existing_rows=1_000_000)

        _check_incremental_target(current_rows=1_000_000, settings=settings)

    def test_a_deletion_within_the_ratio_is_accepted(self):
        """GIVEN a sync that would delete a share of the table within the ceiling
        WHEN the mass deletion is checked
        THEN it is accepted."""
        counts = SyncCounts(current_rows=1000, deleted=50)

        _check_mass_delete(counts, allow_mass_delete=False, ratio=0.05)

    def test_a_deletion_over_the_ratio_opens_the_circuit_breaker(self):
        """GIVEN a sync that would delete a share of the table above the ceiling
        WHEN the mass deletion is checked
        THEN the circuit breaker opens."""
        counts = SyncCounts(current_rows=1000, deleted=51)

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="would delete"):
            _check_mass_delete(counts, allow_mass_delete=False, ratio=0.05)

    def test_allow_mass_delete_bypasses_the_breaker(self):
        """GIVEN a sync that would delete the whole table, with mass deletion allowed
        WHEN the mass deletion is checked
        THEN the breaker is bypassed."""
        counts = SyncCounts(current_rows=1000, deleted=1000)

        _check_mass_delete(counts, allow_mass_delete=True, ratio=0.05)


class TestUpsertRows:
    def test_the_row_carries_the_columns_of_the_write_port(self):
        """GIVEN a merged address row carrying a position
        WHEN it is turned into write rows
        THEN the row carries the columns of the write port, the position as hex
        EWKB."""
        frame = pl.DataFrame(
            [
                {
                    "cle_interop_ban": "75056_0001",
                    "numero": 12,
                    "rep": None,
                    "nom_voie": "Rue de Rivoli",
                    "code_postal": "75001",
                    "code_insee": "75056",
                    "nom_commune": "Paris",
                    "nom_ld": None,
                    "lon": 2.3522,
                    "lat": 48.8566,
                }
            ]
        )

        row = upsert_rows(frame)[0]

        assert row == {
            "cle_interop_ban": "75056_0001",
            "numero": 12,
            "rep": None,
            "nom_voie": "Rue de Rivoli",
            "code_postal": "75001",
            "code_insee": "75056",
            "nom_commune": "Paris",
            "nom_ld": None,
            "position": "0101000020e6100000a835cd3b4ed1024076e09c11a56d4840",
        }

    def test_a_row_without_a_position_gets_none(self):
        """GIVEN a merged address row with neither longitude nor latitude
        WHEN it is turned into write rows
        THEN its position column is None."""
        frame = pl.DataFrame(
            [
                {
                    "cle_interop_ban": "75056_0001",
                    "numero": 12,
                    "rep": None,
                    "nom_voie": "Rue de Rivoli",
                    "code_postal": "75001",
                    "code_insee": "75056",
                    "nom_commune": "Paris",
                    "nom_ld": None,
                    "lon": None,
                    "lat": None,
                }
            ]
        )

        assert upsert_rows(frame)[0]["position"] is None


HEADER = "id;numero;rep;nom_voie;nom_ld;code_postal;code_insee;nom_commune;lon;lat"
ROW = "75056_0001;12;;Rue de Rivoli;;75001;75056;Paris;2.3522;48.8566"


def _gz() -> bytes:
    return gzip.compress(f"{HEADER}\n{ROW}\n".encode())


def _serving(payload: bytes) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    return httpx.MockTransport(handler)


class TestDownloadBan:
    def test_a_download_of_the_announced_length_is_read(self, tmp_path):
        """GIVEN a download whose body holds the announced number of bytes
        WHEN it is read
        THEN its rows are parsed and counted."""
        payload = _gz()

        counts = download_ban(
            BAN_URL,
            tmp_path,
            expected_bytes=len(payload),
            transport=_serving(payload),
        )

        assert counts.rows_valid == 1

    def test_a_download_short_of_the_announced_length_is_a_transient_failure(
        self, tmp_path
    ):
        """GIVEN a transfer the server closed before the byte count it announced
        WHEN it is read
        THEN it fails as a transport error the task retries, rather than as a
        file that happens to end on a member boundary."""
        payload = _gz()

        with pytest.raises(httpx.RemoteProtocolError, match="server announced"):
            download_ban(
                BAN_URL,
                tmp_path,
                expected_bytes=len(payload) + 1,
                transport=_serving(payload),
            )


class _Counted:
    """The result of an exact count."""

    def __init__(self, value: int) -> None:
        self._value = value

    def scalar_one(self) -> int:
        return self._value


class _FakeSession:
    """Just enough of a session for the size of the table."""

    def __init__(self, estimate: int | None, counted: int) -> None:
        self._estimate = estimate
        self._counted = counted
        self.counts = 0

    async def scalar(self, statement):
        return self._estimate

    async def execute(self, statement):
        self.counts += 1
        return _Counted(self._counted)


class TestExistingRows:
    async def test_an_estimate_above_the_floor_answers_without_counting(self):
        """GIVEN a table the size of the national dataset
        WHEN its size is read with a planner estimate above the floor
        THEN the estimate is the answer: no count scans 28 M rows."""
        session = _FakeSession(estimate=28_000_000, counted=0)

        assert await _existing_rows(session, floor=1_000_000) == 28_000_000
        assert session.counts == 0

    @pytest.mark.parametrize("estimate", [None, -1, 500, 999])
    async def test_an_estimate_under_the_floor_is_confirmed_by_a_count(self, estimate):
        """GIVEN a table whose planner estimate is missing or under the floor, as a
        table with no statistics at all reports -1
        WHEN its size is read
        THEN an exact count confirms it: the count is the only answer, and it is
        instant on the small table such an estimate describes."""
        session = _FakeSession(estimate=estimate, counted=5)

        assert await _existing_rows(session, floor=1_000_000) == 5
        assert session.counts == 1


class TestBootstrapFloor:
    async def test_a_floor_below_one_is_refused(self, monkeypatch):
        """GIVEN a ``--min-rows`` below one
        WHEN the bootstrap runs
        THEN the floor is refused before anything is read or written."""
        monkeypatch.setattr(
            "app.services.referentiel_adresse_sync.get_rnb_referentiel_settings",
            lambda: SimpleNamespace(ban_sync_min_rows=10),
        )

        with pytest.raises(ValueError, match="at least 1"):
            await bootstrap_referentiel_adresse(object(), min_rows=0)
