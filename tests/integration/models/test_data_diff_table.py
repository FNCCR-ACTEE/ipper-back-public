"""Integration tests for the ``data_diff`` table created by the migration.

The table is written by an external pipeline and consumed by the app: these
tests pin the behaviour both sides rely on (database defaults, CHECK and unique
constraints, partial claim index, storage parameters).
"""

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.data_diff import DataDiffStatusEnum

from tests.factory.data_diff import PDL_ID, POINT_HEX, DataDiffFactory


class TestDataDiffRow:
    async def test_database_defaults(self, integration_db_session: AsyncSession):
        """GIVEN a row created through the ORM WHEN it is read back THEN status
        carries its default and the completion timestamps stay NULL."""
        row = await DataDiffFactory.create(session=integration_db_session)

        assert row.id is not None
        assert row.status == DataDiffStatusEnum.pending.value
        assert row.created_at is not None
        assert row.updated_at is not None
        assert row.processed_at is None

    async def test_raw_insert_gets_the_pending_default(
        self, integration_db_session: AsyncSession
    ):
        """The loader inserts with plain SQL, outside the ORM: the server
        default — not the Python one — must be the one that applies."""
        await integration_db_session.execute(
            text(
                "INSERT INTO data_diff (batch_id, diff_id, table_name, diff_type,"
                " diff_payload) VALUES (now(), :diff_id, 'pdl', 'update',"
                " CAST(:diff_payload AS jsonb))"
            ),
            {
                "diff_id": "00000000-0000-0000-0000-0000000000ff",
                "diff_payload": json.dumps({"key": {"id": PDL_ID}}),
            },
        )

        row = (
            await integration_db_session.execute(
                text(
                    "SELECT status FROM data_diff WHERE diff_id ="
                    " '00000000-0000-0000-0000-0000000000ff'"
                )
            )
        ).one()
        assert row.status == DataDiffStatusEnum.pending.value

    async def test_changed_columns_round_trip(
        self, integration_db_session: AsyncSession
    ):
        row = await DataDiffFactory.create(
            session=integration_db_session,
            changed_columns=["position", "fournisseur"],
        )

        await integration_db_session.refresh(row)

        assert row.changed_columns == ["position", "fournisseur"]

    async def test_json_payload_round_trip(self, integration_db_session: AsyncSession):
        row = await DataDiffFactory.create(session=integration_db_session)

        await integration_db_session.refresh(row)

        assert row.diff_payload["key"] == {"id": PDL_ID}
        assert row.diff_payload["new"]["position"] == POINT_HEX


class TestDataDiffConstraints:
    async def test_unknown_diff_type_is_rejected(self, integration_db_session):
        with pytest.raises(IntegrityError):
            await DataDiffFactory.create(session=integration_db_session, diff_type="X")
        await integration_db_session.rollback()

    async def test_unknown_status_is_rejected(self, integration_db_session):
        with pytest.raises(IntegrityError):
            await DataDiffFactory.create(session=integration_db_session, status="bogus")
        await integration_db_session.rollback()

    @pytest.mark.parametrize("status", ["failed", "dead"])
    async def test_retry_status_is_rejected(self, integration_db_session, status):
        """Retries are out of the table's scope: the vocabulary is enforced by
        the database, not only by the enum."""
        with pytest.raises(IntegrityError):
            await DataDiffFactory.create(session=integration_db_session, status=status)
        await integration_db_session.rollback()

    async def test_payload_must_be_a_json_object(self, integration_db_session):
        """The writer contract requires {'key': ..., 'new': ...}: a bare array
        (or scalar) is rejected at the database level too."""
        with pytest.raises(IntegrityError):
            await DataDiffFactory.create(
                session=integration_db_session, diff_payload=["not", "an", "object"]
            )
        await integration_db_session.rollback()

    async def test_diff_id_is_unique(self, integration_db_session):
        """A re-sent batch carries the same ``diff_id``: the unique constraint
        is the guarantee the app never processes one event twice."""
        first = await DataDiffFactory.create(session=integration_db_session)

        with pytest.raises(IntegrityError):
            await DataDiffFactory.create(
                session=integration_db_session, diff_id=first.diff_id
            )
        await integration_db_session.rollback()


class TestDataDiffPhysicalShape:
    async def test_claim_index_is_partial_on_pending_rows(self, integration_db_session):
        """The claim index only covers rows the drain can pick up, so it stays
        small even after tens of millions of processed rows."""
        result = await integration_db_session.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE tablename = 'data_diff' AND indexname = 'ix_data_diff_claim'"
            )
        )

        definition = result.scalar_one()
        assert "table_name, id" in definition
        assert "WHERE" in definition
        assert "pending" in definition
        assert "failed" not in definition

    async def test_indexes_are_only_the_claim_and_admin_ones(
        self, integration_db_session
    ):
        """No stale-recovery index: the model carries no claim timestamp."""
        result = await integration_db_session.execute(
            text("SELECT indexname FROM pg_indexes WHERE tablename = 'data_diff'")
        )

        assert {row[0] for row in result} == {
            "data_diff_pkey",
            "data_diff_diff_id_key",
            "ix_data_diff_claim",
            "ix_data_diff_status_created_at",
            "ix_data_diff_batch_id",
        }

    async def test_retry_and_processing_columns_are_gone(self, integration_db_session):
        result = await integration_db_session.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'data_diff'"
            )
        )

        columns = {row[0] for row in result}
        assert {"status", "last_error", "skip_reason", "processed_at"} <= columns
        assert columns.isdisjoint({"attempts", "next_attempt_at", "processing_at"})

    async def test_status_check_has_no_retry_value(self, integration_db_session):
        result = await integration_db_session.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conname = 'ck_data_diff_status_valide'"
            )
        )

        definition = result.scalar_one()
        assert "pending" in definition
        assert "skipped" in definition
        assert "failed" not in definition
        assert "dead" not in definition

    async def test_storage_parameters_are_applied(self, integration_db_session):
        result = await integration_db_session.execute(
            text("SELECT reloptions FROM pg_class WHERE relname = 'data_diff'")
        )

        options = result.scalar_one()
        assert "fillfactor=80" in options
        assert any(
            option.startswith("autovacuum_vacuum_scale_factor=") for option in options
        )
