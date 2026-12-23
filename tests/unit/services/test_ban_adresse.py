"""Unit tests for the BAN reader, the BAN × BDNB merge and the diff.

No database and no network: the BAN file is built in memory as the gzipped CSV
``adresses-france.csv.gz``, and the frames are handed to the Polars steps as
``pl.read_csv`` would produce them.
"""

import gzip
import zlib

import httpx
import polars as pl
import pytest
import shapely

from app.exceptions.referentiel import ReferentielSyncSourceError
from app.services.adresse_bucket import BUCKET_SCHEMA, bucket_expr
from app.services.ban_adresse import (
    READ_COLUMNS,
    READ_SCHEMA,
    dedup_and_merge_bucket,
    deduplicate_ban_frame,
    diff_merged_bucket,
    merge_ban_bdnb,
    normalize_ban_frame,
    partition_ban_gzip_stream,
    point_ewkb_hex,
)


HEADER = "id;numero;rep;nom_voie;nom_ld;code_postal;code_insee;nom_commune;lon;lat"
# One valid row: 12 rue de Rivoli, Paris.
VALID_ROW = "75056_0001;12;;Rue de Rivoli;;75001;75056;Paris;2.3522;48.8566"
# Another one: 3 bis avenue des Amis, Paris.
OTHER_ROW = "75056_0002;3;bis;Avenue des Amis;;75001;75056;Paris;2.36;48.86"


def _csv(*rows: str) -> bytes:
    return ("\n".join([HEADER, *rows]) + "\n").encode("utf-8")


def _gz(*rows: str) -> bytes:
    """The file as adresse.data.gouv.fr serves it: gzipped."""
    return gzip.compress(_csv(*rows))


def _gz_members(payload: bytes, parts: int = 2) -> tuple[bytes, int]:
    """The file compressed as ``parts`` chained gzip members, and the size of
    the first one: what bgzip and pigz emit."""
    size = len(payload) // parts
    members = [
        gzip.compress(payload[start : start + size])
        for start in range(0, len(payload), size)
    ]
    return b"".join(members), len(members[0])


def _raw(*rows: dict[str, str | None]) -> pl.DataFrame:
    """A chunk of the BAN file as the CSV reader hands it: text, "" empty."""
    return pl.DataFrame(
        {name: [row.get(name) for row in rows] for name in READ_COLUMNS},
        schema=READ_SCHEMA,
    )


def _row(**overrides: str | None) -> dict[str, str | None]:
    """A BAN row, before normalization."""
    row: dict[str, str | None] = {
        "id": "75056_0001",
        "numero": "12",
        "rep": "",
        "nom_voie": "Rue de Rivoli",
        "nom_ld": "",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "lon": "2.3522",
        "lat": "48.8566",
    }
    row.update(overrides)
    return row


def _part(**overrides: object) -> dict[str, object]:
    """A normalized row, ready for the merge."""
    row: dict[str, object] = {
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
    row.update(overrides)
    return row


def _frame(*rows: dict[str, object]) -> pl.DataFrame:
    return pl.DataFrame(list(rows), schema=BUCKET_SCHEMA)


def _bucket_rows(workdir) -> int:
    """How many rows the bucket parts of ``workdir`` hold."""
    files = sorted(workdir.glob("ban_raw_*.parquet"))
    return sum(pl.read_parquet(path).height for path in files)


def _undecodable_line() -> bytes:
    """A line with a byte that is not UTF-8, as a mangled export carries."""
    return b"75056_9999;12;;Rue de \xff;;75001;75056;Paris;2.3522;48.8566\n"


class TestPartitionBanGzipStream:
    def test_the_file_is_cut_into_bucket_parts(self, tmp_path):
        """GIVEN the gzipped BAN file of adresse.data.gouv.fr
        WHEN it is partitioned
        THEN its valid rows are written as bucket parts and counted."""
        counts = partition_ban_gzip_stream([_gz(VALID_ROW)], tmp_path)

        assert counts.rows_read == 1
        assert counts.rows_valid == 1
        assert counts.rows_rejected == 0
        assert _bucket_rows(tmp_path) == 1
        stored = pl.read_parquet(next(tmp_path.glob("ban_raw_*.parquet")))
        assert dict(stored.schema) == BUCKET_SCHEMA

    def test_a_row_the_table_cannot_hold_is_rejected(self, tmp_path):
        """GIVEN a row without a commune name, which a NOT NULL column cannot hold
        WHEN it is partitioned
        THEN the row is rejected and counted, not written."""
        header = HEADER
        row = "75056_0001;12;;Rue de Rivoli;;75001;75056;;2.3522;48.8566"

        counts = partition_ban_gzip_stream(
            [gzip.compress((header + "\n" + row + "\n").encode())], tmp_path
        )

        assert counts.rows_read == 1
        assert counts.rows_valid == 0
        assert counts.rows_rejected == 1
        assert _bucket_rows(tmp_path) == 0

    def test_a_file_with_other_columns_and_another_order_is_read(self, tmp_path):
        """GIVEN a file shaped like the published one — 23 columns, the
        address columns in another order, others the loader ignores
        WHEN it is partitioned
        THEN the loader reads its columns by name, not by position."""
        header = (
            "id;id_fantoir;numero;rep;nom_voie;code_postal;code_insee;nom_commune;"
            "code_insee_ancienne_commune;nom_ancienne_commune;x;y;lon;lat;"
            "type_position;alias;nom_ld;libelle_acheminement;nom_afnor;"
            "source_position;source_nom_voie;certification_commune;cad_parcelles"
        )
        row = (
            "75056_0001;;12;;Rue de Rivoli;75001;75056;Paris;;;652469.02;"
            "6862035.26;2.3522;48.8566;entrée;;;Paris;RUE DE RIVOLI;commune;;1;"
        )
        payload = gzip.compress(f"{header}\n{row}\n".encode())

        counts = partition_ban_gzip_stream([payload], tmp_path)

        assert counts.rows_valid == 1
        stored = pl.read_parquet(next(tmp_path.glob("ban_raw_*.parquet")))
        assert stored.to_dicts()[0] == _part(
            nom_voie="Rue de Rivoli", rep=None, nom_ld=None
        )

    def test_a_short_line_that_has_every_read_column_is_kept(self, tmp_path):
        """GIVEN a file whose header carries columns the loader ignores, and a
        line that stops before them
        WHEN the chunk has to be read line by line
        THEN the line is read: it holds every column the loader needs."""

        def row(index: int, *, suffix: str = ";1;2") -> str:
            return (
                f"75056_{index:04d};12;;Rue de Rivoli;;75001;75056;Paris;"
                f"2.3522;48.8566{suffix}"
            )

        header = f"{HEADER};x;y"
        lines = [header, *(row(index) for index in range(1999))]
        lines.append(row(1999, suffix=""))
        undecodable = (
            b"75056_9999;12;;Rue de \xff;;75001;75056;Paris;2.3522;48.8566;1;2\n"
        )
        payload = gzip.compress("\n".join(lines).encode() + b"\n" + undecodable)

        counts = partition_ban_gzip_stream([payload], tmp_path)

        assert counts.rows_read == 2001
        assert counts.rows_rejected == 1
        assert counts.rows_valid == 2000

    def test_a_comma_separated_file_is_read(self, tmp_path):
        """GIVEN a BAN export whose separator is a comma
        WHEN it is partitioned
        THEN its rows are read like the semicolon-separated ones."""
        payload = gzip.compress(_csv(VALID_ROW).replace(b";", b","))

        counts = partition_ban_gzip_stream([payload], tmp_path)

        assert counts.rows_valid == 1
        assert _bucket_rows(tmp_path) == 1

    def test_a_chunk_that_refuses_to_parse_is_read_line_by_line(self, tmp_path):
        """GIVEN a file holding one undecodable line among readable ones
        WHEN it is partitioned
        THEN the readable lines are kept and the other one is counted."""
        rows = [
            VALID_ROW.replace("75056_0001", f"75056_{index:04d}")
            for index in range(2000)
        ]
        payload = gzip.compress(_csv(*rows) + _undecodable_line())

        counts = partition_ban_gzip_stream([payload], tmp_path)

        assert counts.rows_read == 2001
        assert counts.rows_rejected == 1
        assert counts.rows_valid == 2000

    def test_a_source_whose_lines_cannot_be_read_is_refused(self, tmp_path):
        """GIVEN a file where too many lines cannot be decoded
        WHEN it is partitioned
        THEN the source is refused instead of merged in part."""
        payload = gzip.compress(_csv(VALID_ROW, VALID_ROW) + _undecodable_line())

        with pytest.raises(ReferentielSyncSourceError, match="could not be parsed"):
            partition_ban_gzip_stream([payload], tmp_path)

    def test_a_file_without_the_expected_columns_is_refused(self, tmp_path):
        """GIVEN a BAN file whose header lacks the expected columns
        WHEN it is partitioned
        THEN the source is refused."""
        payload = gzip.compress(f"id;numero;autre\n{VALID_ROW}\n".encode())

        with pytest.raises(ReferentielSyncSourceError, match="nom_voie"):
            partition_ban_gzip_stream([payload], tmp_path)

    def test_an_empty_file_is_refused(self, tmp_path):
        """GIVEN an empty BAN file
        WHEN it is partitioned
        THEN the source is refused as empty."""
        with pytest.raises(ReferentielSyncSourceError, match="empty"):
            partition_ban_gzip_stream([gzip.compress(b"")], tmp_path)

    def test_a_truncated_gzip_stream_is_a_transient_failure(self, tmp_path):
        """GIVEN a download the server cut before the gzip trailer
        WHEN it is partitioned
        THEN it fails as a transport error the task retries, not as a partial
        file silently merged."""
        cut = _gz(VALID_ROW)[:-10]

        with pytest.raises(httpx.RemoteProtocolError, match="before its trailer"):
            partition_ban_gzip_stream([cut], tmp_path)

    def test_a_file_of_several_gzip_members_is_read_whole(self, tmp_path):
        """GIVEN a file compressed as two chained members (bgzip, pigz)
        WHEN it is partitioned
        THEN the rows of the second member are read too — stopping at the first
        member would lose every address past it."""
        payload, _ = _gz_members(_csv(VALID_ROW, OTHER_ROW))

        counts = partition_ban_gzip_stream([payload], tmp_path)

        assert counts.rows_valid == 2
        assert _bucket_rows(tmp_path) == 2

    def test_a_file_of_several_gzip_members_cut_short_is_still_refused(self, tmp_path):
        """GIVEN a file of several gzip members whose stream stops before the trailer
        WHEN it is partitioned
        THEN it fails as a transport error the task retries."""
        payload, _ = _gz_members(_csv(VALID_ROW, OTHER_ROW))

        with pytest.raises(httpx.RemoteProtocolError, match="before its trailer"):
            partition_ban_gzip_stream([payload[:-10]], tmp_path)

    def test_a_member_boundary_at_a_chunk_boundary_is_not_a_cut(self, tmp_path):
        """GIVEN a file of two gzip members whose first member ends exactly at the end
        of a chunk
        WHEN the chunks are partitioned
        THEN the stream is complete and the rows of both members are kept."""
        payload, boundary = _gz_members(_csv(VALID_ROW, OTHER_ROW))
        chunks = [payload[:boundary], payload[boundary:]]

        counts = partition_ban_gzip_stream(chunks, tmp_path)

        assert counts.rows_valid == 2

    def test_a_body_that_is_not_gzip_is_a_corrupt_transfer(self, tmp_path):
        """GIVEN an HTML maintenance page served in place of the file
        WHEN it is partitioned
        THEN the gzip layer refuses it."""
        with pytest.raises(zlib.error):
            partition_ban_gzip_stream([b"<html>maintenance</html>"], tmp_path)


class TestNormalizeBanFrame:
    def test_the_columns_are_the_canonical_ones(self):
        """GIVEN a raw BAN chunk
        WHEN it is normalized
        THEN its columns are the canonical bucket columns, in order."""
        frame = normalize_ban_frame(_raw(_row()))

        assert list(frame.columns) == list(BUCKET_SCHEMA)

    def test_the_fields_are_mapped_to_the_table(self):
        """GIVEN a valid raw BAN row
        WHEN it is normalized
        THEN its fields become the values the bucket table holds."""
        row = normalize_ban_frame(_raw(_row())).to_dicts()[0]

        assert row == _part()

    def test_an_empty_cell_becomes_null(self):
        """GIVEN a raw BAN row whose rep and nom_ld cells are empty
        WHEN it is normalized
        THEN those cells become NULL."""
        row = normalize_ban_frame(_raw(_row(rep="", nom_ld=""))).to_dicts()[0]

        assert row["rep"] is None
        assert row["nom_ld"] is None

    def test_an_empty_postal_code_stays_null(self):
        """GIVEN a row of an overseas commune, which the BAN gives no postal
        code to
        WHEN it is normalized
        THEN its postal code is NULL: the merge is what fills it, from the
        BDNB first and from the INSEE code as a last resort."""
        row = normalize_ban_frame(
            _raw(_row(code_postal="", code_insee="97801"))
        ).to_dicts()[0]

        assert row["code_postal"] is None
        assert row["code_insee"] == "97801"

    def test_a_year_number_keeps_its_integer_part(self):
        """GIVEN a raw BAN row whose street number is written with a decimal part
        WHEN it is normalized
        THEN the number keeps its integer part."""
        assert (
            normalize_ban_frame(_raw(_row(numero="12.5"))).to_dicts()[0]["numero"] == 12
        )

    def test_a_number_that_is_not_one_gives_null(self):
        """GIVEN a raw BAN row whose street number is not a number
        WHEN it is normalized
        THEN its number is NULL."""
        assert (
            normalize_ban_frame(_raw(_row(numero="12bis"))).to_dicts()[0]["numero"]
            is None
        )

    def test_a_long_key_is_rejected(self):
        """GIVEN a raw BAN row whose key is longer than the column
        WHEN it is normalized
        THEN the row is dropped."""
        row = _row(id="9" * 31)

        assert normalize_ban_frame(_raw(row)).height == 0

    def test_an_empty_key_is_rejected(self):
        """GIVEN a raw BAN row with an empty key
        WHEN it is normalized
        THEN the row is dropped."""
        assert normalize_ban_frame(_raw(_row(id=""))).height == 0

    def test_a_row_without_a_commune_code_is_rejected(self):
        """GIVEN a raw BAN row with no commune code
        WHEN it is normalized
        THEN the row is dropped."""
        assert normalize_ban_frame(_raw(_row(code_insee=""))).height == 0

    def test_a_row_without_a_commune_name_is_rejected(self):
        """GIVEN a raw BAN row with no commune name
        WHEN it is normalized
        THEN the row is dropped."""
        assert normalize_ban_frame(_raw(_row(nom_commune=""))).height == 0

    @pytest.mark.parametrize(
        ("lon", "lat"),
        [
            ("", "48.8566"),
            ("2.3522", ""),
            ("abc", "48.8566"),
            ("nan", "48.8566"),
            ("2.3522", "inf"),
            ("181", "48.8566"),
            ("2.3522", "91"),
        ],
        ids=[
            "no-longitude",
            "no-latitude",
            "unparsable",
            "nan",
            "infinite",
            "lon-out-of-bounds",
            "lat-out-of-bounds",
        ],
    )
    def test_an_unusable_coordinate_loses_both(self, lon, lat):
        """GIVEN a raw BAN row whose longitude or latitude is missing, unparsable, not
        finite or out of bounds
        WHEN it is normalized
        THEN both coordinates are NULL: a position is only kept whole."""
        row = normalize_ban_frame(_raw(_row(lon=lon, lat=lat))).to_dicts()[0]

        assert row["lon"] is None
        assert row["lat"] is None

    def test_a_row_without_any_position_is_kept(self):
        """GIVEN a raw BAN row with neither longitude nor latitude
        WHEN it is normalized
        THEN the row is kept with both coordinates NULL."""
        row = normalize_ban_frame(_raw(_row(lon="", lat=""))).to_dicts()[0]

        assert row["cle_interop_ban"] == "75056_0001"
        assert (row["lon"], row["lat"]) == (None, None)


class TestDeduplicateBanFrame:
    def test_a_repeated_key_is_settled_the_same_way_in_any_order(self):
        """GIVEN two rows sharing a key, in any order
        WHEN they are deduplicated
        THEN the same row is kept both times."""
        rows = [
            _part(lon=3.0, lat=48.0),
            _part(lon=2.0, lat=48.0),
        ]

        first = deduplicate_ban_frame(_frame(*rows))
        second = deduplicate_ban_frame(_frame(*rows[::-1]))

        assert first.equals(second)
        assert first["lon"].to_list() == [2.0]

    def test_the_smallest_street_number_wins(self):
        """GIVEN two rows sharing a key with different street numbers
        WHEN they are deduplicated
        THEN the row with the smallest number is kept."""
        frame = _frame(_part(numero=12), _part(numero=2))

        assert deduplicate_ban_frame(frame)["numero"].to_list() == [2]

    def test_a_numbered_row_wins_over_one_without_a_number(self):
        """GIVEN two rows sharing a key, one numbered and one without a number
        WHEN they are deduplicated
        THEN the numbered row is kept: NULL sorts last."""
        frame = _frame(_part(numero=None), _part(numero=2))

        assert deduplicate_ban_frame(frame)["numero"].to_list() == [2]

    def test_two_identical_rows_are_one(self):
        """GIVEN two identical rows
        WHEN they are deduplicated
        THEN one row is kept."""
        frame = _frame(_part(), _part())

        assert deduplicate_ban_frame(frame).height == 1

    def test_an_empty_bucket_keeps_its_schema(self):
        """GIVEN an empty bucket
        WHEN it is deduplicated
        THEN it is still empty and keeps the bucket schema."""
        deduplicated = deduplicate_ban_frame(pl.DataFrame(schema=BUCKET_SCHEMA))

        assert deduplicated.height == 0
        assert dict(deduplicated.schema) == BUCKET_SCHEMA


class TestMergeBanBdnb:
    def test_the_ban_wins_and_the_bdnb_fills_its_nulls(self):
        """GIVEN a BAN row and the BDNB row of the same key
        WHEN they are merged
        THEN every column is ``coalesce(ban, bdnb)``: the BAN wins where it has a
        value, the BDNB fills its nulls."""
        ban = _frame(
            _part(
                numero=1,
                rep=None,
                nom_voie="Rue BAN",
                nom_ld=None,
                code_postal=None,
                code_insee="48001",
                nom_commune="Ville",
                lon=2.0,
                lat=48.0,
            )
        )
        bdnb = _frame(
            _part(
                numero=9,
                rep="bis",
                nom_voie="RUE BDNB",
                nom_ld="",
                code_postal="48000",
                code_insee="48001",
                nom_commune="VILLE",
                lon=-61.5,
                lat=16.2,
            )
        )

        row = merge_ban_bdnb(ban, bdnb).to_dicts()[0]

        assert row == {
            "cle_interop_ban": "75056_0001",
            "numero": 1,
            "rep": "bis",
            "nom_voie": "Rue BAN",
            "nom_ld": "",
            "code_postal": "48000",
            "code_insee": "48001",
            "nom_commune": "Ville",
            "lon": 2.0,
            "lat": 48.0,
        }

    def test_the_rows_of_either_source_are_kept(self):
        """GIVEN a BAN row and a BDNB row of different keys
        WHEN they are merged
        THEN both rows are kept."""
        ban = _frame(_part(cle_interop_ban="A"))
        bdnb = _frame(_part(cle_interop_ban="B", nom_ld=""))

        merged = merge_ban_bdnb(ban, bdnb)

        assert sorted(merged["cle_interop_ban"].to_list()) == ["A", "B"]
        bdnb_row = merged.filter(pl.col("cle_interop_ban") == "B").to_dicts()[0]
        assert bdnb_row["nom_ld"] == ""

    def test_a_missing_postal_code_prefers_the_bdnb_one(self):
        """GIVEN a BAN row of an overseas commune without a postal code, and
        the BDNB row of the same key carrying one
        WHEN they are merged
        THEN the BDNB postal code wins, the INSEE code only coming after it."""
        ban = _frame(_part(code_postal=None, code_insee="97801"))
        bdnb = _frame(_part(code_postal="97800", code_insee="97801"))

        row = merge_ban_bdnb(ban, bdnb).to_dicts()[0]

        assert row["code_postal"] == "97800"
        assert row["code_insee"] == "97801"

    def test_a_missing_postal_code_falls_back_on_the_insee_code(self):
        """GIVEN a commune neither source gives a postal code to
        WHEN the rows are merged
        THEN the merged row carries the INSEE code, the value the NOT NULL
        column of the table holds in its place."""
        ban = _frame(_part(code_postal=None, code_insee="97801"))
        bdnb = _frame(_part(code_postal=None, code_insee="97802"))

        merged = merge_ban_bdnb(ban, bdnb).to_dicts()[0]

        assert merged["code_postal"] == "97801"

    def test_a_position_is_taken_as_a_pair(self):
        """GIVEN a BAN row carrying a longitude without its latitude, and a BDNB row
        WHEN they are merged
        THEN the BDNB position is taken whole: the two sources are never mixed."""
        ban = _frame(_part(lon=2.3522, lat=None))
        bdnb = _frame(_part(lon=-61.5, lat=16.2))

        row = merge_ban_bdnb(ban, bdnb).to_dicts()[0]

        assert (row["lon"], row["lat"]) == (-61.5, 16.2)

    def test_a_bucket_without_ban_rows_keeps_the_bdnb_rows(self):
        """GIVEN a bucket with no BAN rows and a BDNB row
        WHEN they are merged
        THEN the BDNB row is kept."""
        merged = merge_ban_bdnb(
            pl.DataFrame(schema=BUCKET_SCHEMA), _frame(_part(nom_ld=""))
        )

        assert merged.height == 1
        assert merged.to_dicts()[0]["nom_ld"] == ""

    def test_a_bucket_without_bdnb_rows_keeps_the_ban_rows(self):
        """GIVEN a bucket with a BAN row and no BDNB rows
        WHEN they are merged
        THEN the BAN row is kept."""
        merged = merge_ban_bdnb(_frame(_part()), pl.DataFrame(schema=BUCKET_SCHEMA))

        assert merged.height == 1
        assert merged.to_dicts()[0]["cle_interop_ban"] == "75056_0001"

    def test_an_empty_bucket_keeps_the_canonical_schema(self):
        """GIVEN a bucket empty on both sides
        WHEN they are merged
        THEN the result is empty and keeps the canonical schema."""
        merged = merge_ban_bdnb(
            pl.DataFrame(schema=BUCKET_SCHEMA), pl.DataFrame(schema=BUCKET_SCHEMA)
        )

        assert merged.height == 0
        assert dict(merged.schema) == BUCKET_SCHEMA


class TestDedupAndMergeBucket:
    def test_the_repeated_keys_are_dropped_and_counted(self):
        """GIVEN two BAN frames holding the same key
        WHEN the bucket is deduplicated and merged
        THEN one row is kept and the other is counted as dropped."""
        frames = [_frame(_part(numero=2)), _frame(_part(numero=12))]

        merged, dropped = dedup_and_merge_bucket(frames, _frame())

        assert dropped == 1
        assert merged["numero"].to_list() == [2]

    def test_a_bucket_without_ban_frames_keeps_its_bdnb_rows(self):
        """GIVEN a bucket with no BAN frames and a BDNB row
        WHEN the bucket is deduplicated and merged
        THEN the BDNB row is kept and nothing is dropped."""
        merged, dropped = dedup_and_merge_bucket([], _frame(_part()))

        assert dropped == 0
        assert merged.height == 1

    def test_an_empty_bucket_keeps_the_canonical_schema(self):
        """GIVEN a bucket empty on both sides
        WHEN it is deduplicated and merged
        THEN the result is empty and keeps the canonical schema."""
        merged, _ = dedup_and_merge_bucket([], _frame())

        assert merged.height == 0
        assert dict(merged.schema) == BUCKET_SCHEMA


class TestDiffMergedBucket:
    def test_a_key_absent_from_the_current_table_is_inserted(self):
        """GIVEN a merged row whose key is absent from the current table
        WHEN the two are diffed
        THEN the key is counted as inserted and carried by the upserts."""
        diff = diff_merged_bucket(_frame(_part()), _frame(), tolerance_m=1.0)

        assert diff.inserted == 1
        assert diff.updated == 0
        assert diff.unchanged == 0
        assert diff.upserts["cle_interop_ban"].to_list() == ["75056_0001"]

    def test_a_key_the_merge_no_longer_holds_is_deleted(self):
        """GIVEN a table row whose key the merge no longer holds
        WHEN the two are diffed
        THEN the key is counted as deleted and carried by the deletes."""
        merged = _frame()
        current = _frame(_part())

        diff = diff_merged_bucket(merged, current, tolerance_m=1.0)

        assert diff.deleted == 1
        assert diff.deletes["cle_interop_ban"].to_list() == ["75056_0001"]
        assert diff.upserts.height == 0

    def test_an_unchanged_row_is_not_written(self):
        """GIVEN a merged row identical to the table row
        WHEN the two are diffed
        THEN the row is counted as unchanged and nothing is written."""
        diff = diff_merged_bucket(_frame(_part()), _frame(_part()), tolerance_m=1.0)

        assert (diff.inserted, diff.updated, diff.unchanged, diff.deleted) == (
            0,
            0,
            1,
            0,
        )
        assert diff.upserts.height == 0
        assert diff.deletes.height == 0

    @pytest.mark.parametrize(
        ("column", "value"),
        [
            ("numero", 14),
            ("rep", "bis"),
            ("nom_voie", "Rue de la Paix"),
            ("code_postal", "75002"),
            ("code_insee", "75057"),
            ("nom_commune", "PARIS"),
            ("nom_ld", "Les Halles"),
        ],
    )
    def test_a_changed_value_is_updated(self, column, value):
        """GIVEN a merged row whose column value differs from the table row
        WHEN the two are diffed
        THEN the row is counted as updated."""
        diff = diff_merged_bucket(
            _frame(_part(**{column: value})), _frame(_part()), tolerance_m=1.0
        )

        assert diff.updated == 1
        assert diff.unchanged == 0

    def test_an_empty_string_is_not_null(self):
        """GIVEN a merged row carrying an empty string where the table row holds NULL,
        as the BDNB rows do for a missing lieu-dit
        WHEN the two are diffed
        THEN the empty string is a different value and the row is updated."""
        diff = diff_merged_bucket(
            _frame(_part(nom_ld="")), _frame(_part(nom_ld=None)), tolerance_m=1.0
        )

        assert diff.updated == 1

    def test_a_move_under_the_tolerance_is_not_written(self):
        """GIVEN a position fifteen centimetres away from the table's
        WHEN the two are diffed within the tolerance
        THEN the row is counted as unchanged and not written."""
        moved = _part(lon=2.3522, lat=48.8566 + 0.0000015)

        diff = diff_merged_bucket(_frame(moved), _frame(_part()), tolerance_m=1.0)

        assert diff.updated == 0
        assert diff.unchanged == 1

    def test_a_longitude_move_is_measured_in_metres_at_its_latitude(self):
        """GIVEN two longitude moves at the latitude of Paris, where a degree is 73 km
        WHEN the moves are diffed within a one-metre tolerance
        THEN ten millionths of a degree is under a metre and twenty is over."""
        close = _part(lon=2.3522 + 0.00001, lat=48.8566)
        far = _part(lon=2.3522 + 0.00002, lat=48.8566)

        under = diff_merged_bucket(_frame(close), _frame(_part()), tolerance_m=1.0)
        over = diff_merged_bucket(_frame(far), _frame(_part()), tolerance_m=1.0)

        assert under.updated == 0
        assert over.updated == 1

    def test_a_move_over_the_tolerance_is_updated(self):
        """GIVEN a position more than the tolerance away from the table's
        WHEN the two are diffed
        THEN the row is counted as updated."""
        moved = _part(lon=2.3522, lat=48.8566 + 0.0001)

        diff = diff_merged_bucket(_frame(moved), _frame(_part()), tolerance_m=1.0)

        assert diff.updated == 1

    def test_a_zero_tolerance_compares_the_coordinates_exactly(self):
        """GIVEN a position a hair away from the table's
        WHEN the two are diffed with a zero tolerance
        THEN the coordinates are compared exactly and the row is updated."""
        moved = _part(lon=2.3522, lat=48.8566 + 0.0000001)

        diff = diff_merged_bucket(_frame(moved), _frame(_part()), tolerance_m=0.0)

        assert diff.updated == 1

    def test_a_zero_tolerance_leaves_the_identical_point_alone(self):
        """GIVEN an identical position
        WHEN the two are diffed with a zero tolerance
        THEN the row is counted as unchanged."""
        diff = diff_merged_bucket(_frame(_part()), _frame(_part()), tolerance_m=0.0)

        assert diff.updated == 0

    def test_a_position_that_appears_is_an_update(self):
        """GIVEN a merged row carrying a position where the table row has none
        WHEN the two are diffed
        THEN the row is counted as updated."""
        diff = diff_merged_bucket(
            _frame(_part()), _frame(_part(lon=None, lat=None)), tolerance_m=1.0
        )

        assert diff.updated == 1

    def test_a_position_that_disappears_is_an_update(self):
        """GIVEN a merged row with no position where the table row has one
        WHEN the two are diffed
        THEN the row is counted as updated."""
        diff = diff_merged_bucket(
            _frame(_part(lon=None, lat=None)), _frame(_part()), tolerance_m=1.0
        )

        assert diff.updated == 1

    def test_the_upsert_carries_the_merged_values(self):
        """GIVEN a merged row whose street name changed
        WHEN the two are diffed
        THEN the upsert carries the merged value."""
        diff = diff_merged_bucket(
            _frame(_part(nom_voie="Rue Neuve")), _frame(_part()), tolerance_m=1.0
        )

        assert diff.upserts.to_dicts()[0]["nom_voie"] == "Rue Neuve"

    def test_a_single_bucket_mixes_inserts_updates_and_deletes(self):
        """GIVEN a bucket holding an unchanged row, a changed one, a new one and one the
        merge dropped
        WHEN the two are diffed
        THEN each one is counted as unchanged, updated, inserted or deleted."""
        merged = _frame(
            _part(cle_interop_ban="A"),
            _part(cle_interop_ban="B", nom_voie="Rue Neuve"),
            _part(cle_interop_ban="C"),
        )
        current = _frame(
            _part(cle_interop_ban="A"),
            _part(cle_interop_ban="B"),
            _part(cle_interop_ban="D"),
        )

        diff = diff_merged_bucket(merged, current, tolerance_m=1.0)

        assert (diff.inserted, diff.updated, diff.unchanged, diff.deleted) == (
            1,
            1,
            1,
            1,
        )
        assert sorted(diff.upserts["cle_interop_ban"].to_list()) == ["B", "C"]
        assert diff.deletes["cle_interop_ban"].to_list() == ["D"]


class TestTheBdnbPostalCodeReachesTheMerge:
    def test_a_dom_postal_code_comes_from_the_bdnb_and_is_written(self):
        """GIVEN a BAN row of an overseas commune, which the BAN file gives no
        postal code to, the BDNB row of the same key carrying one, and a table
        row holding the INSEE code in the postal code's place
        WHEN the row is normalized, merged and diffed
        THEN the merged row carries the BDNB postal code and the diff updates
        the table row with it."""
        ban = normalize_ban_frame(_raw(_row(code_postal="", code_insee="97801")))
        bdnb = _frame(
            _part(
                cle_interop_ban="75056_0001",
                code_postal="97800",
                code_insee="97801",
            )
        )
        current = _frame(
            _part(
                cle_interop_ban="75056_0001",
                code_postal="97801",
                code_insee="97801",
            )
        )

        merged = merge_ban_bdnb(ban, bdnb)
        diff = diff_merged_bucket(merged, current, tolerance_m=1.0)

        assert merged.to_dicts()[0]["code_postal"] == "97800"
        assert diff.updated == 1
        assert diff.upserts.to_dicts()[0]["code_postal"] == "97800"

    def test_a_dom_row_without_any_bdnb_postal_code_keeps_the_insee_code(self):
        """GIVEN a BAN row of an overseas commune and no BDNB row at all
        WHEN the row is normalized, merged and diffed
        THEN the merged row falls back on its INSEE code, which is what the
        NOT NULL column of the table holds in its place."""
        ban = normalize_ban_frame(_raw(_row(code_postal="", code_insee="97801")))

        merged = merge_ban_bdnb(ban, pl.DataFrame(schema=BUCKET_SCHEMA))
        diff = diff_merged_bucket(merged, _frame(), tolerance_m=1.0)

        assert merged.to_dicts()[0]["code_postal"] == "97801"
        assert diff.upserts.to_dicts()[0]["code_postal"] == "97801"


class TestBucketRouting:
    def test_a_key_lands_in_the_bucket_the_three_streams_agree_on(self):
        """GIVEN the keys of several communes
        WHEN they are routed to a bucket
        THEN the bucket comes from a seeded hash: the BAN rows, the BDNB rows and the
        current table meet in the same bucket in every process, and a Polars upgrade
        that changed it would split the three streams apart."""
        frame = pl.DataFrame(
            {"cle_interop_ban": ["75056_0001", "2A004_0001", "97801_0001"]}
        )

        buckets = frame.select(bucket_expr().alias("bucket"))["bucket"].to_list()

        assert buckets == [29, 21, 29]


class TestPointEwkbHex:
    def test_the_point_is_the_shapely_ewkb_one(self):
        """GIVEN a longitude and a latitude
        WHEN they are encoded as a point
        THEN the encoding is the one shapely writes, the one the database reads with
        ``ST_GeomFromEWKB``: SRID 4326 embedded, longitude first."""
        expected = shapely.to_wkb(
            shapely.set_srid(shapely.points(2.3522, 48.8566), 4326),
            include_srid=True,
        ).hex()

        assert point_ewkb_hex(2.3522, 48.8566) == expected
