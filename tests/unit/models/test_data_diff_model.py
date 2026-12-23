"""Unit tests for the ``data_diff`` model (schema introspection, no database)."""

import re

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.enums.data_diff import DataDiffStatusEnum, DataDiffTypeEnum
from app.enums.diagram_group import DiagramGroup
from app.models.data_diff import DataDiff


def _checks() -> dict[str, str]:
    return {
        constraint.name: str(constraint.sqltext)
        for constraint in DataDiff.__table__.constraints
        if isinstance(constraint, CheckConstraint)
    }


def _index(name: str) -> Index:
    index = next(index for index in DataDiff.__table__.indexes if index.name == name)
    return index


class TestDataDiffModelShape:
    def test_table_name_and_group(self):
        assert DataDiff.__tablename__ == "data_diff"
        assert DataDiff.__table_group__ is DiagramGroup.audit

    def test_id_is_the_ordered_insertion_key(self):
        """The batch_id is a generation timestamp, never an ordering key."""
        id_column = DataDiff.__table__.c.id
        assert isinstance(id_column.type, BigInteger)
        assert id_column.primary_key
        assert id_column.autoincrement is True

    def test_diff_id_is_unique(self):
        uniques = [
            constraint
            for constraint in DataDiff.__table__.constraints
            if isinstance(constraint, UniqueConstraint)
        ]
        assert [tuple(constraint.columns.keys()) for constraint in uniques] == [
            ("diff_id",)
        ]
        assert isinstance(DataDiff.__table__.c.diff_id.type, UUID)

    def test_changed_columns_is_a_text_array(self):
        column_type = DataDiff.__table__.c.changed_columns.type
        assert isinstance(column_type, ARRAY)
        assert isinstance(column_type.item_type, Text)

    def test_payload_is_nullable_jsonb(self):
        """Nullable for the bare events the pipeline may write; a payload is
        otherwise kept once a row is terminal."""
        column = DataDiff.__table__.c.diff_payload
        assert isinstance(column.type, JSONB)
        assert column.nullable is True

    def test_bookkeeping_columns(self):
        table = DataDiff.__table__
        for name in ("source_updated_at", "processed_at"):
            assert isinstance(table.c[name].type, DateTime)
            assert table.c[name].nullable is True
        assert isinstance(table.c.skip_reason.type, String)
        assert isinstance(table.c.last_error.type, Text)
        assert table.c.status.nullable is False

    def test_no_retry_bookkeeping_columns(self):
        """No attempt counter, no retry scheduling, no claim timestamp: the
        table only carries the outcome of a processing pass."""
        table = DataDiff.__table__
        for name in ("attempts", "next_attempt_at", "processing_at"):
            assert name not in table.c

    def test_defaults(self):
        assert DataDiff.__table__.c.status.server_default.arg == "pending"

    def test_instance_can_be_built_without_a_database(self):
        row = DataDiff(
            table_name="site",
            diff_type=DataDiffTypeEnum.insert.value,
            diff_payload={"key": {"id": "0" * 36}},
        )
        assert row.table_name == "site"
        assert row.diff_payload == {"key": {"id": "0" * 36}}


class TestDataDiffConstraints:
    def test_diff_type_check_matches_the_enum(self):
        sql = _checks()["ck_data_diff_diff_type_valide"]
        assert "diff_type IN" in sql
        assert set(re.findall(r"'(\w+)'", sql)) == {
            member.value for member in DataDiffTypeEnum
        }

    def test_status_check_matches_the_enum(self):
        """The CHECK lists exactly the enum values: no retry status may linger
        in the database vocabulary after the enum dropped it."""
        sql = _checks()["ck_data_diff_status_valide"]
        assert "status IN" in sql
        assert set(re.findall(r"'(\w+)'", sql)) == {
            member.value for member in DataDiffStatusEnum
        }

    def test_payload_check_rejects_non_objects(self):
        assert (
            "jsonb_typeof(diff_payload) = 'object'"
            in _checks()["ck_data_diff_payload_objet"]
        )


class TestDataDiffIndexes:
    def test_claim_index_is_partial_on_pending_rows(self):
        claim = _index("ix_data_diff_claim")
        assert tuple(column.name for column in claim.columns) == ("table_name", "id")
        where = str(claim.dialect_options["postgresql"]["where"])
        assert "pending" in where
        assert "failed" not in where

    def test_indexes_are_only_the_claim_and_admin_ones(self):
        assert {index.name for index in DataDiff.__table__.indexes} == {
            "ix_data_diff_claim",
            "ix_data_diff_status_created_at",
            "ix_data_diff_batch_id",
        }

    def test_stats_and_grouping_indexes(self):
        assert tuple(
            column.name for column in _index("ix_data_diff_status_created_at").columns
        ) == ("status", "created_at")
        assert tuple(
            column.name for column in _index("ix_data_diff_batch_id").columns
        ) == ("batch_id",)
