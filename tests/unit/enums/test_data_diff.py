"""Unit tests for the data-diff vocabulary (app/enums/data_diff.py)."""

import pytest

from app.enums.data_diff import (
    TERMINAL_STATUSES,
    DataDiffSkipReasonEnum,
    DataDiffStatusEnum,
    DataDiffTypeEnum,
)


class TestDataDiffTypeEnum:
    def test_values_are_the_canonical_write_vocabulary(self):
        """GIVEN the inbox vocabulary WHEN listed THEN it is the explicit
        insert/update/delete set the writer contract pins."""
        assert [member.value for member in DataDiffTypeEnum] == [
            "insert",
            "update",
            "delete",
        ]

    @pytest.mark.parametrize("value", ["insert", "update", "delete"])
    def test_canonical_values_round_trip(self, value):
        member = DataDiffTypeEnum(value)
        assert member.value == value
        assert member.name == value

    @pytest.mark.parametrize(
        "value", ["create", "change", "u", "INSERT", "insert ", "", "X"]
    )
    def test_only_the_canonical_spelling_is_accepted(self, value):
        """The contract pins the full words: any other spelling is a malformed
        payload, never a synonym the consumer may guess."""
        with pytest.raises(ValueError):
            DataDiffTypeEnum(value)


class TestDataDiffStatusEnum:
    def test_values(self):
        assert [member.value for member in DataDiffStatusEnum] == [
            "pending",
            "processing",
            "processed",
            "skipped",
        ]

    def test_no_retry_status_is_part_of_the_vocabulary(self):
        """Retries are out of the table's scope: a row is pending, claimed,
        then either applied or intentionally skipped."""
        values = {member.value for member in DataDiffStatusEnum}
        assert values.isdisjoint({"failed", "dead"})

    def test_terminal_statuses_are_the_outcomes(self):
        assert TERMINAL_STATUSES == (
            DataDiffStatusEnum.processed,
            DataDiffStatusEnum.skipped,
        )

    def test_pending_and_processing_are_not_terminal(self):
        assert set(TERMINAL_STATUSES).isdisjoint(
            (DataDiffStatusEnum.pending, DataDiffStatusEnum.processing)
        )


class TestDataDiffSkipReasonEnum:
    def test_values_are_snake_case_and_unique(self):
        values = [member.value for member in DataDiffSkipReasonEnum]
        assert len(values) == len(set(values))
        assert all(value == value.lower() for value in values)

    def test_external_tables_have_their_own_reason(self):
        """``adresse``/``rnb``/``parcelle`` are allowed diffs the applier must
        not touch: they need a reason finer than ``unknown_table``."""
        assert DataDiffSkipReasonEnum.external_table.value == "external_table"

    def test_no_stale_execution_reason(self):
        """Without attempts there is no stale-attempt outcome to record."""
        assert "stale_execution" not in {
            member.value for member in DataDiffSkipReasonEnum
        }
