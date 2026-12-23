"""Unit tests for the BDNB address loader (streaming, normalization, deduplication).

No database and no network: the archive is built in memory and served by an
``httpx.MockTransport``, and the frames are handed to the Polars steps as
``pl.read_csv`` would produce them.
"""

import gzip
import io
import os
import tarfile
import zlib

import httpx
import polars as pl
import pytest

from app.exceptions.referentiel import (
    ReferentielSyncCircuitBreakerError,
    ReferentielSyncSourceError,
)
from app.services.adresse_bucket import BUCKET_SCHEMA
from app.services.bdnb_adresse import (
    READ_COLUMNS,
    BdnbCounts,
    BdnbSource,
    _project_points,
    deduplicate_bdnb_frame,
    discover_archive_url,
    iter_adresse_csv,
    load_bdnb_adresse,
    masked_url,
    normalize_bdnb_frame,
    probe_bdnb_source,
    same_source,
    write_buckets,
)


HEADER = (
    "cle_interop_adr;numero;rep;type_voie;nom_voie;code_postal;"
    "code_commune_insee;libelle_commune;geom_adresse"
)
DATASET_URL = "https://www.data.gouv.fr/api/1/datasets/bdnb/"
ARCHIVE_URL = "https://files.test/open_data_millesime_2025-07-b_france_csv.tar.gz"
PARIS_WKT = "POINT (652469.02 6862035.26)"

# One valid row: 12 rue de Rivoli, Paris.
VALID_ROW = f"75056_0001;12;;RUE;de Rivoli;75001;75056;Paris;{PARIS_WKT}"


def _csv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")


def _tar_gz(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, payload in members:
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def _raw(*rows: dict[str, str | None]) -> pl.DataFrame:
    """A chunk of ``adresse.csv`` as the CSV reader hands it: text, "" empty."""
    return pl.DataFrame(
        {name: [row.get(name) for row in rows] for name in READ_COLUMNS},
        schema={name: pl.String for name in READ_COLUMNS},
    )


def _row(**overrides: str | None) -> dict[str, str | None]:
    """A BDNB address row, before normalization."""
    row: dict[str, str | None] = {
        "cle_interop_adr": "75056_0001",
        "numero": "12",
        "rep": "",
        "type_voie": "RUE",
        "nom_voie": "de Rivoli",
        "code_postal": "75001",
        "code_commune_insee": "75056",
        "libelle_commune": "Paris",
        "geom_adresse": PARIS_WKT,
    }
    row.update(overrides)
    return row


def _serving(payload: bytes) -> httpx.MockTransport:
    """A server that answers any GET with ``payload``, byte for byte."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        # ``content=`` would load the body before the stream is read, and the
        # response would already be consumed: a ByteStream streams.
        return httpx.Response(200, stream=httpx.ByteStream(payload))

    return httpx.MockTransport(handler)


def _part(**overrides: object) -> dict[str, object]:
    """A normalized row, ready for the deduplication."""
    row: dict[str, object] = {
        "cle_interop_ban": "75056_0001",
        "numero": 12,
        "rep": None,
        "nom_voie": "RUE de Rivoli",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": "",
        "lon": 2.3522,
        "lat": 48.8566,
        "bdnb_order": 0,
    }
    row.update(overrides)
    return row


def _part_frame(*rows: dict[str, object]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema={**BUCKET_SCHEMA, "bdnb_order": pl.Int64})


class TestIterAdresseCsv:
    def test_reading_stops_at_the_end_of_the_address_member(self):
        """GIVEN an archive whose adresse.csv comes first, followed by a member
        as heavy as the real ones
        WHEN the address file is read
        THEN the archive is abandoned as soon as the member is complete.
        """
        address = _csv(VALID_ROW)
        archive = _tar_gz(
            ("./csv/adresse.csv", address),
            ("./csv/batiment.csv", os.urandom(2 * 1024 * 1024)),
        )
        consumed = {"bytes": 0}

        def chunks():
            for start in range(0, len(archive), 1 << 16):
                block = archive[start : start + (1 << 16)]
                consumed["bytes"] += len(block)
                yield block

        content = b"".join(iter_adresse_csv(ARCHIVE_URL, chunks()))

        assert content == address
        assert consumed["bytes"] < len(archive) // 10

    def test_the_address_member_is_found_behind_another_member(self):
        """GIVEN an archive whose members come in another order
        WHEN the address file is read
        THEN it is still found, after the members that precede it."""
        address = _csv(VALID_ROW)
        archive = _tar_gz(
            ("./csv/autre.csv", b"a;b\n" * 1000), ("./csv/adresse.csv", address)
        )

        assert b"".join(iter_adresse_csv(ARCHIVE_URL, [archive])) == address

    def test_a_gzipped_csv_is_accepted(self):
        """GIVEN an address file served gzipped
        WHEN it is read
        THEN its bytes come out of the gzip layer as they are."""
        address = _csv(VALID_ROW)

        assert (
            b"".join(
                iter_adresse_csv(
                    "https://files.test/adresse.csv.gz", [gzip.compress(address)]
                )
            )
            == address
        )

    def test_a_plain_csv_is_accepted(self):
        """GIVEN a plain address file
        WHEN it is read
        THEN its bytes are read as they are."""
        address = _csv(VALID_ROW)

        assert (
            b"".join(iter_adresse_csv("https://files.test/adresse.csv", [address]))
            == address
        )

    def test_an_archive_without_an_address_member_is_refused(self):
        """GIVEN an archive of other tables
        WHEN it is read
        THEN the missing address member is reported."""
        archive = _tar_gz(("./csv/batiment.csv", b"x" * 100))

        with pytest.raises(ReferentielSyncSourceError, match="adresse.csv"):
            b"".join(iter_adresse_csv(ARCHIVE_URL, [archive]))

    def test_a_truncated_gzip_stream_is_a_transient_failure(self):
        """GIVEN a download the server cut before the gzip trailer
        WHEN it is read
        THEN it fails as a transport error the task retries — not as a partial
        file silently loaded."""
        cut = gzip.compress(_csv(VALID_ROW))[:-10]

        with pytest.raises(httpx.RemoteProtocolError, match="before its trailer"):
            b"".join(iter_adresse_csv("https://files.test/adresse.csv.gz", [cut]))

    def test_a_truncated_archive_is_a_transient_failure(self):
        """GIVEN an archive the server closed in the middle of its member
        WHEN it is read
        THEN the cut is reported, not an archive without an address file."""
        archive = _tar_gz(("./csv/adresse.csv", _csv(*[VALID_ROW] * 100)))

        with pytest.raises((httpx.RemoteProtocolError, zlib.error)):
            b"".join(iter_adresse_csv(ARCHIVE_URL, [archive[: len(archive) // 2]]))

    def test_an_archive_cut_before_its_first_header_is_a_transient_failure(self):
        """GIVEN an archive whose download stopped after ten bytes
        WHEN it is read
        THEN the cut is a transport error the task retries."""
        archive = _tar_gz(("./csv/adresse.csv", _csv(VALID_ROW)))

        with pytest.raises(httpx.RemoteProtocolError):
            b"".join(iter_adresse_csv(ARCHIVE_URL, [archive[:10]]))

    def test_a_body_that_is_not_gzip_is_a_corrupt_transfer(self):
        """GIVEN an HTML error page served with a 200 at the archive URL
        WHEN it is read
        THEN the gzip layer refuses it (a failure the task retries)."""
        with pytest.raises(zlib.error):
            b"".join(iter_adresse_csv(ARCHIVE_URL, [b"<html>maintenance</html>"]))

    def test_a_query_string_does_not_hide_the_kind_of_file(self):
        """GIVEN an archive URL carrying a download flag in its query string
        WHEN it is read
        THEN its tar.gz member is still found: the kind comes from the path."""
        address = _csv(VALID_ROW)
        archive = _tar_gz(("./csv/adresse.csv", address))

        assert (
            b"".join(iter_adresse_csv(ARCHIVE_URL + "?X-Amz-Signature=abc", [archive]))
            == address
        )


class TestNormalizeBdnbFrame:
    def test_columns_are_the_table_ones_and_the_source_order(self):
        """GIVEN one raw BDNB row
        WHEN it is normalized
        THEN the frame carries the bucket columns plus the source order."""
        frame = normalize_bdnb_frame(_raw(_row()))

        assert list(frame.columns) == [*BUCKET_SCHEMA, "bdnb_order"]

    def test_the_fields_are_mapped_to_the_table(self):
        """GIVEN one raw BDNB row
        WHEN it is normalized
        THEN each field lands in the column of the same meaning."""
        row = normalize_bdnb_frame(_raw(_row())).to_dicts()[0]

        assert row["cle_interop_ban"] == "75056_0001"
        assert row["numero"] == 12
        assert row["rep"] is None
        assert row["nom_voie"] == "RUE de Rivoli"
        assert row["code_postal"] == "75001"
        assert row["code_insee"] == "75056"
        assert row["nom_commune"] == "Paris"
        assert row["nom_ld"] == ""

    def test_lambert_93_points_are_projected_to_wgs84(self):
        """GIVEN an address with a Lambert-93 point
        WHEN it is normalized
        THEN its coordinates are the WGS 84 ones."""
        row = normalize_bdnb_frame(_raw(_row())).to_dicts()[0]

        assert round(row["lon"], 4) == 2.3522
        assert round(row["lat"], 4) == 48.8566

    def test_an_empty_postal_code_falls_back_on_the_commune_code(self):
        """GIVEN a row without a postal code
        WHEN it is normalized
        THEN the commune code stands in for it."""
        row = normalize_bdnb_frame(_raw(_row(code_postal=""))).to_dicts()[0]

        assert row["code_postal"] == "75056"

    def test_an_overseas_commune_keeps_its_commune_code(self):
        """GIVEN an overseas row without a postal code
        WHEN it is normalized
        THEN it keeps the commune code the INSEE numbering gives it."""
        row = normalize_bdnb_frame(
            _raw(_row(code_postal="", code_commune_insee="97801"))
        ).to_dicts()[0]

        assert row["code_postal"] == "97801"

    def test_a_missing_type_voie_leaves_the_way_name_alone(self):
        """GIVEN a row whose way has no type
        WHEN it is normalized
        THEN the way name is carried without a prefix."""
        row = normalize_bdnb_frame(
            _raw(_row(type_voie="", nom_voie="Lieu-dit"))
        ).to_dicts()[0]

        assert row["nom_voie"] == "Lieu-dit"

    def test_a_year_number_keeps_its_integer_part(self):
        """GIVEN a street number written as a decimal
        WHEN it is normalized
        THEN its integer part is kept."""
        row = normalize_bdnb_frame(_raw(_row(numero="12.5"))).to_dicts()[0]

        assert row["numero"] == 12

    def test_a_number_that_is_not_one_gives_null(self):
        """GIVEN a street number that is not a number
        WHEN it is normalized
        THEN the number is NULL and the row is kept."""
        row = normalize_bdnb_frame(_raw(_row(numero="12bis"))).to_dicts()[0]

        assert row["numero"] is None

    @pytest.mark.parametrize(
        "geom",
        [
            "",
            "POINT (652469.02)",
            "POINT (652469.02 6862035.26 12)",
            "LINESTRING (0 0, 1 1)",
        ],
        ids=["empty", "one-coordinate", "three-dimensions", "not-a-point"],
    )
    def test_a_point_that_cannot_be_read_gives_null_coordinates(self, geom):
        """GIVEN a geometry that is not a two-coordinate WKT point
        WHEN it is normalized
        THEN both coordinates are NULL."""
        row = normalize_bdnb_frame(_raw(_row(geom_adresse=geom))).to_dicts()[0]

        assert row["lon"] is None
        assert row["lat"] is None

    def test_a_point_that_cannot_be_projected_loses_both_coordinates(self):
        """GIVEN a pair whose projection is not a finite WGS 84 coordinate
        WHEN the points are projected
        THEN neither coordinate is kept — keeping one would invent a point in the
        ocean."""
        lon, lat = _project_points(pl.Series([float("nan")]), pl.Series([6862035.26]))

        assert lon.to_list() == [None]
        assert lat.to_list() == [None]

    @pytest.mark.parametrize("key", ["", None], ids=["empty", "missing"])
    def test_rows_without_a_key_are_dropped(self, key):
        """GIVEN a row without an interoperability key
        WHEN it is normalized
        THEN the row is dropped: the key is the primary key."""
        assert normalize_bdnb_frame(_raw(_row(cle_interop_adr=key))).is_empty()

    def test_a_key_over_thirty_characters_is_dropped(self):
        """GIVEN a key of 31 characters and one of 30
        WHEN they are normalized
        THEN only the 30-character one is kept: ``cle_interop_ban`` is a
        ``varchar(30)``."""
        too_long = normalize_bdnb_frame(_raw(_row(cle_interop_adr="x" * 31)))
        longest = normalize_bdnb_frame(_raw(_row(cle_interop_adr="x" * 30)))

        assert too_long.is_empty()
        assert longest.height == 1

    def test_rows_without_postal_code_nor_commune_code_are_dropped(self):
        """GIVEN a row without a postal code nor a commune code
        WHEN it is normalized
        THEN the row is dropped: the commune code is a NOT NULL column."""
        frame = normalize_bdnb_frame(_raw(_row(code_postal="", code_commune_insee="")))

        assert frame.is_empty()

    def test_a_row_without_a_commune_code_is_dropped_even_with_a_postal_code(self):
        """GIVEN a row carrying a postal code but no commune code
        WHEN it is normalized
        THEN the row is dropped: the commune code feeds ``code_insee``."""
        frame = normalize_bdnb_frame(_raw(_row(code_commune_insee="")))

        assert frame.is_empty()

    def test_rows_without_a_commune_name_are_dropped(self):
        """GIVEN a row without a commune name
        WHEN it is normalized
        THEN the row is dropped: ``nom_commune`` is NOT NULL."""
        frame = normalize_bdnb_frame(_raw(_row(libelle_commune="")))

        assert frame.is_empty()

    def test_the_source_order_is_carried_from_chunk_to_chunk(self):
        """GIVEN three rows of a chunk that starts at position 7
        WHEN they are normalized
        THEN their source order continues from where the previous chunk stopped."""
        frame = normalize_bdnb_frame(
            _raw(
                _row(),
                _row(cle_interop_adr="75056_0002"),
                _row(cle_interop_adr="75056_0003"),
            ),
            order_start=7,
        )

        assert frame["bdnb_order"].to_list() == [7, 8, 9]

    def test_rejected_rows_do_not_shift_the_source_order(self):
        """GIVEN a chunk whose first row is rejected
        WHEN it is normalized
        THEN the kept row takes the position of the chunk start."""
        frame = normalize_bdnb_frame(
            _raw(_row(cle_interop_adr="x" * 31), _row()), order_start=4
        )

        assert frame["bdnb_order"].to_list() == [4]


class TestDeduplicateBdnbFrame:
    def test_one_row_is_kept_per_key(self):
        """GIVEN two rows of the same key
        WHEN the bucket is deduplicated
        THEN one row is kept per key."""
        frame = _part_frame(
            _part(bdnb_order=0),
            _part(bdnb_order=1),
            _part(cle_interop_ban="75056_0002"),
        )

        deduplicated = deduplicate_bdnb_frame(frame)

        assert deduplicated.height == 2
        assert set(deduplicated["cle_interop_ban"]) == {"75056_0001", "75056_0002"}

    def test_a_row_with_a_position_wins_over_one_without(self):
        """GIVEN two rows of one key, only one with a position
        WHEN the bucket is deduplicated
        THEN the located row is kept."""
        frame = _part_frame(
            _part(lon=None, lat=None, bdnb_order=0), _part(bdnb_order=1)
        )

        deduplicated = deduplicate_bdnb_frame(frame)

        assert deduplicated["lon"].to_list() == [pytest.approx(2.3522)]

    def test_the_easternmost_row_wins(self):
        """GIVEN two rows of one key at different longitudes
        WHEN the bucket is deduplicated
        THEN the easternmost is kept."""
        frame = _part_frame(
            _part(lon=2.0, lat=48.0, bdnb_order=0),
            _part(lon=2.5, lat=48.0, bdnb_order=1),
        )

        assert deduplicate_bdnb_frame(frame)["lon"].to_list() == [2.5]

    def test_the_northernmost_row_wins_at_equal_longitude(self):
        """GIVEN two rows of one key at the same longitude
        WHEN the bucket is deduplicated
        THEN the northernmost is kept."""
        frame = _part_frame(
            _part(lon=2.0, lat=48.0, bdnb_order=0),
            _part(lon=2.0, lat=49.0, bdnb_order=1),
        )

        assert deduplicate_bdnb_frame(frame)["lat"].to_list() == [49.0]

    def test_the_smallest_street_number_wins(self):
        """GIVEN two rows of one key with different numbers
        WHEN the bucket is deduplicated
        THEN the smallest number is kept."""
        frame = _part_frame(
            _part(numero=12, bdnb_order=0), _part(numero=2, bdnb_order=1)
        )

        assert deduplicate_bdnb_frame(frame)["numero"].to_list() == [2]

    def test_a_numbered_row_wins_over_one_without_a_number(self):
        """GIVEN two rows of one key, only one numbered
        WHEN the bucket is deduplicated
        THEN the numbered row is kept: NULL sorts last."""
        frame = _part_frame(
            _part(numero=None, bdnb_order=0), _part(numero=2, bdnb_order=1)
        )

        assert deduplicate_bdnb_frame(frame)["numero"].to_list() == [2]

    def test_the_first_row_of_the_source_wins_the_last_ties(self):
        """GIVEN two rows the whole comparison cannot tell apart — the lieu-dit is
        the one field it does not look at
        WHEN the bucket is deduplicated
        THEN the archive order decides, so two runs keep the same row."""
        frame = _part_frame(
            _part(nom_ld="premier", bdnb_order=5), _part(nom_ld="second", bdnb_order=2)
        )

        assert deduplicate_bdnb_frame(frame)["nom_ld"].to_list() == ["second"]

    def test_the_internal_columns_are_dropped(self):
        """GIVEN a normalized row
        WHEN the bucket is deduplicated
        THEN the internal columns — the source order — are gone."""
        deduplicated = deduplicate_bdnb_frame(_part_frame(_part()))

        assert list(deduplicated.columns) == list(BUCKET_SCHEMA)

    def test_an_empty_bucket_keeps_its_schema(self):
        """GIVEN an empty bucket
        WHEN it is deduplicated
        THEN it comes back empty with the schema the table columns expect."""
        deduplicated = deduplicate_bdnb_frame(_part_frame())

        assert deduplicated.height == 0
        assert dict(deduplicated.schema) == BUCKET_SCHEMA


class TestLoadBdnbAdresse:
    def test_a_floor_below_one_is_refused(self):
        """GIVEN a floor of zero rows
        WHEN the load is called
        THEN it is refused before anything is read: an empty address file
        would pass it and replace the table."""
        with pytest.raises(ValueError, match="at least 1"):
            load_bdnb_adresse(
                url=ARCHIVE_URL,
                database_url="postgresql://unreachable.invalid:1/none",
                min_rows=0,
                transport=_serving(_tar_gz(("./csv/adresse.csv", _csv(VALID_ROW)))),
            )

    def test_a_source_under_the_floor_is_refused_before_any_write(self):
        """GIVEN an archive of one address and a floor of ten
        WHEN the load runs against a database that cannot be reached
        THEN the circuit breaker opens first: no connection was even tried."""
        transport = _serving(_tar_gz(("./csv/adresse.csv", _csv(VALID_ROW))))

        with pytest.raises(ReferentielSyncCircuitBreakerError, match="1 distinct"):
            load_bdnb_adresse(
                url=ARCHIVE_URL,
                database_url="postgresql://unreachable.invalid:1/none",
                min_rows=10,
                transport=transport,
            )

    def test_a_file_without_the_expected_columns_is_refused(self):
        """GIVEN an address file whose header lacks the columns the loader reads
        WHEN the load runs
        THEN it is refused before anything is written."""
        payload = _csv("75056_0001;12").replace(HEADER.encode(), b"id;numero;autre")

        with pytest.raises(ReferentielSyncSourceError, match="cle_interop_adr"):
            load_bdnb_adresse(
                url=ARCHIVE_URL,
                database_url="postgresql://unreachable.invalid:1/none",
                min_rows=1,
                transport=_serving(_tar_gz(("./csv/adresse.csv", payload))),
            )

    def test_an_empty_address_file_is_refused(self):
        """GIVEN an empty address file
        WHEN the load runs
        THEN it is refused: an empty file holds no header to read."""
        with pytest.raises(ReferentielSyncSourceError, match="empty"):
            load_bdnb_adresse(
                url=ARCHIVE_URL,
                database_url="postgresql://unreachable.invalid:1/none",
                min_rows=1,
                transport=_serving(_tar_gz(("./csv/adresse.csv", b""))),
            )


class TestWriteBuckets:
    def test_a_comma_separated_file_is_read(self, tmp_path):
        """GIVEN an address file whose separator is a comma
        WHEN it is cut into buckets
        THEN its rows are read like the semicolon-separated ones."""
        archive = _tar_gz(("./csv/adresse.csv", _csv(VALID_ROW).replace(b";", b",")))
        counts = BdnbCounts()

        write_buckets(ARCHIVE_URL, tmp_path, counts, transport=_serving(archive))

        assert counts.rows_read == 1
        assert counts.rows_rejected == 0
        assert _bucket_rows(tmp_path) == 1

    def test_a_chunk_that_refuses_to_parse_is_read_line_by_line(self, tmp_path):
        """GIVEN a file holding one undecodable line among readable ones
        WHEN it is cut into buckets
        THEN the readable lines are kept and the other one is counted."""
        rows = [
            VALID_ROW.replace("75056_0001", f"75056_{index:04d}")
            for index in range(2000)
        ]
        archive = _tar_gz(("./csv/adresse.csv", _csv(*rows) + _undecodable_line()))
        counts = BdnbCounts()

        write_buckets(ARCHIVE_URL, tmp_path, counts, transport=_serving(archive))

        assert counts.rows_read == 2001
        assert counts.rows_rejected == 1
        assert _bucket_rows(tmp_path) == 2000

    def test_a_source_whose_lines_cannot_be_read_is_refused(self, tmp_path):
        """GIVEN a file where too many lines cannot be decoded
        WHEN it is cut into buckets
        THEN the source is refused instead of loaded in part."""
        archive = _tar_gz(
            ("./csv/adresse.csv", _csv(VALID_ROW, VALID_ROW) + _undecodable_line())
        )
        counts = BdnbCounts()

        with pytest.raises(ReferentielSyncSourceError, match="could not be parsed"):
            write_buckets(ARCHIVE_URL, tmp_path, counts, transport=_serving(archive))

        assert counts.rows_rejected == 1

    def test_the_progress_messages_do_not_carry_the_signature(self, tmp_path):
        """GIVEN a pre-signed archive URL
        WHEN the buckets are written
        THEN the message names the archive without its signature."""
        archive = _tar_gz(("./csv/adresse.csv", _csv(VALID_ROW)))
        counts = BdnbCounts()
        messages: list[str] = []

        write_buckets(
            ARCHIVE_URL + "?X-Amz-Signature=abc",
            tmp_path,
            counts,
            transport=_serving(archive),
            on_progress=messages.append,
        )

        assert any(ARCHIVE_URL in message for message in messages)
        assert not any("X-Amz-Signature" in message for message in messages)


def _undecodable_line() -> bytes:
    """A line with a byte that is not UTF-8, as a mangled export carries."""
    return (
        b"75056_9999;12;;RUE;de \xff;75001;75056;Paris;POINT (652469.02 6862035.26)\n"
    )


def _bucket_rows(workdir) -> int:
    """How many rows the bucket parts of ``workdir`` hold."""
    files = sorted(workdir.glob("bdnb_raw_*.parquet"))
    return sum(pl.read_parquet(path).height for path in files)


class TestDiscoverArchiveUrl:
    @staticmethod
    def _client(resources: object) -> httpx.Client:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"resources": resources})

        return httpx.Client(transport=httpx.MockTransport(handler))

    def test_the_newest_france_archive_is_chosen(self):
        """GIVEN the dataset listing two millésimes and other files
        WHEN the archive is discovered
        THEN the France CSV archive of the newest millésime comes back."""
        resources = [
            {
                "url": "https://files.test/open_data_millesime_2025-07-b_france_csv.tar.gz"
            },
            {
                "url": "https://files.test/open_data_millesime_2026-02-b_france_csv.tar.gz"
            },
            {"url": "https://files.test/open_data_millesime_2026-02-b_france_csv.zip"},
            {"url": "https://files.test/autre.csv"},
        ]

        with self._client(resources) as client:
            archive = discover_archive_url(client, DATASET_URL)

        assert archive == (
            "https://files.test/open_data_millesime_2026-02-b_france_csv.tar.gz"
        )

    def test_a_dataset_without_a_france_archive_is_refused(self):
        """GIVEN a dataset listing no France CSV archive
        WHEN the archive is discovered
        THEN the source is refused."""
        with self._client([{"url": "https://files.test/autre.csv"}]) as client:
            with pytest.raises(ReferentielSyncSourceError, match="no .* resource"):
                discover_archive_url(client, DATASET_URL)

    def test_an_answer_that_is_not_a_dataset_is_refused(self):
        """GIVEN a dataset API answering a list instead of a dataset
        WHEN the archive is discovered
        THEN the source is refused."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["pas", "un", "objet"])

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ReferentielSyncSourceError):
                discover_archive_url(client, DATASET_URL)

    def test_the_refusal_names_the_dataset_api_without_its_secrets(self):
        """GIVEN a dataset API URL carrying a query string that answers a list
        WHEN the archive is discovered
        THEN the refusal names the API without its query string."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=["pas", "un", "objet"])

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ReferentielSyncSourceError) as caught:
                discover_archive_url(client, DATASET_URL + "?token=secret")

        assert DATASET_URL in str(caught.value)
        assert "token" not in str(caught.value)


class TestProbeBdnbSource:
    def test_the_identity_of_the_archive_comes_from_the_head(self):
        """GIVEN an archive answering the HEAD with its ETag, date and length
        WHEN the source is probed
        THEN its identity is what the headers said."""

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "HEAD"
            return httpx.Response(
                200,
                headers={
                    "etag": '"v1"',
                    "last-modified": "Tue, 15 Dec 2026 10:00:00 GMT",
                    "content-length": "1234",
                },
                stream=httpx.ByteStream(b""),
            )

        source = probe_bdnb_source(
            url=ARCHIVE_URL, transport=httpx.MockTransport(handler)
        )

        assert source == BdnbSource(
            url=ARCHIVE_URL,
            etag='"v1"',
            last_modified="Tue, 15 Dec 2026 10:00:00 GMT",
            content_length=1234,
        )

    def test_an_archive_without_an_etag_has_no_identity(self):
        """GIVEN a server whose answer carries no ETag nor length
        WHEN the source is probed
        THEN the identity is empty, and the file will be read every time."""

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, stream=httpx.ByteStream(b""))

        source = probe_bdnb_source(
            url=ARCHIVE_URL, transport=httpx.MockTransport(handler)
        )

        assert source.etag is None
        assert source.content_length is None

    @pytest.mark.parametrize("status", [403, 405, 501])
    def test_a_mirror_refusing_the_head_is_still_readable(self, status):
        """GIVEN a mirror answering the HEAD with a refusal
        WHEN the source is probed
        THEN the archive keeps its URL with an empty identity: the load goes on
        without comparing it to the previous run."""

        def handler(request: httpx.Request) -> httpx.Response:
            assert request.method == "HEAD"
            return httpx.Response(status, stream=httpx.ByteStream(b""))

        source = probe_bdnb_source(
            url=ARCHIVE_URL, transport=httpx.MockTransport(handler)
        )

        assert source == BdnbSource(
            url=ARCHIVE_URL, etag=None, last_modified=None, content_length=None
        )

    def test_a_status_error_names_the_masked_url(self):
        """GIVEN a pre-signed source answering 404
        WHEN the probe fails
        THEN the error message holds the masked URL: no signature is logged nor
        stored."""
        signed = ARCHIVE_URL + "?X-Amz-Credential=secret&X-Amz-Signature=abc"

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, stream=httpx.ByteStream(b""))

        with pytest.raises(httpx.HTTPStatusError) as caught:
            probe_bdnb_source(url=signed, transport=httpx.MockTransport(handler))

        assert ARCHIVE_URL in str(caught.value)
        assert "X-Amz-Signature" not in str(caught.value)
        assert "secret" not in str(caught.value)


class TestMaskedUrl:
    def test_the_credentials_and_the_query_string_are_removed(self):
        """GIVEN a URL carrying credentials, a signature and a fragment
        WHEN it is masked
        THEN the scheme, the host and the path are kept, the rest is gone."""
        signed = (
            "https://reader:secret@files.test:8443/bdnb/archive.tar.gz"
            "?X-Amz-Signature=abc#part"
        )

        assert masked_url(signed) == "https://files.test:8443/bdnb/archive.tar.gz"

    def test_an_ipv6_host_keeps_its_brackets(self):
        """GIVEN a URL whose host is an IPv6 literal
        WHEN it is masked
        THEN the literal is still bracketed, port included: it stays an URL."""
        signed = "https://reader:secret@[2001:db8::1]:8443/archive.tar.gz?sig=abc"

        assert masked_url(signed) == "https://[2001:db8::1]:8443/archive.tar.gz"

    def test_an_archive_url_without_secret_is_unchanged(self):
        """GIVEN an archive URL with no query string
        WHEN it is masked
        THEN it comes back as it was."""
        assert masked_url(ARCHIVE_URL) == ARCHIVE_URL


class TestSameSource:
    SOURCE = BdnbSource(
        url=ARCHIVE_URL, etag='"v1"', last_modified=None, content_length=None
    )

    def test_the_same_url_and_etag_is_the_same_file(self):
        """GIVEN a run that loaded this URL and ETag
        WHEN the source is compared to it
        THEN it is the same file."""
        assert same_source({"source_url": ARCHIVE_URL, "etag": '"v1"'}, self.SOURCE)

    def test_a_republished_millesime_is_a_new_file(self):
        """GIVEN a run that loaded another ETag
        WHEN the source is compared to it
        THEN the archive is a new file."""
        assert not same_source({"source_url": ARCHIVE_URL, "etag": '"v0"'}, self.SOURCE)

    def test_an_archive_that_moved_is_a_new_file(self):
        """GIVEN a run that loaded another URL
        WHEN the source is compared to it
        THEN the archive is a new file."""
        previous = {"source_url": "https://files.test/autre.tar.gz", "etag": '"v1"'}

        assert not same_source(previous, self.SOURCE)

    def test_a_first_run_always_reads_the_archive(self):
        """GIVEN no previous run
        WHEN the source is compared
        THEN it is never the same file."""
        assert not same_source(None, self.SOURCE)

    def test_a_source_without_an_etag_is_read_every_time(self):
        """GIVEN a source without an ETag
        WHEN it is compared to a previous run
        THEN it is not the same file: there is nothing to compare."""
        anonymous = BdnbSource(
            url=ARCHIVE_URL, etag=None, last_modified=None, content_length=None
        )

        assert not same_source({"source_url": ARCHIVE_URL, "etag": '"v1"'}, anonymous)

    def test_a_signed_url_is_the_archive_of_the_previous_run(self):
        """GIVEN a run that loaded the archive through one signature
        WHEN the source comes back with another signature
        THEN it is the same file: the signature is masked out of both."""
        previous = {
            "source_url": ARCHIVE_URL + "?X-Amz-Signature=first",
            "etag": '"v1"',
        }
        resigned = BdnbSource(
            url=ARCHIVE_URL + "?X-Amz-Signature=second",
            etag='"v1"',
            last_modified=None,
            content_length=None,
        )

        assert same_source(previous, resigned)
