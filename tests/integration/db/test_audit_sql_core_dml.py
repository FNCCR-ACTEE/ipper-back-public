"""The SQL audit against the database: Core DML is journaled like ORM writes.

A session bound to the integration engine, not the savepoint-wrapped test
session: the audit persists its rows from the commit hook, which only runs on
a real commit.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import Text, delete, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import audit as audit_module
from app.db.database import db
from app.models.audit.sql import AuditSqlLog
from app.models.feature_flag import FeatureFlag


@pytest.fixture
def audit_enabled(monkeypatch):
    """Turn the SQL audit on (the test environment disables it) and give the
    commit hook the session factory it checks for."""
    monkeypatch.setattr(
        audit_module,
        "get_audit_settings",
        lambda: SimpleNamespace(sql_http_logs=True),
    )
    monkeypatch.setattr(db, "session_factory", object())


@pytest.fixture
async def sessions(integration_engine, audit_enabled):
    factory = async_sessionmaker(
        integration_engine, class_=AsyncSession, expire_on_commit=False
    )
    yield factory
    async with factory() as session:
        await session.execute(
            text("DELETE FROM feature_flag WHERE name LIKE 'auditProbe%'")
        )
        await session.execute(
            delete(AuditSqlLog).where(AuditSqlLog.table_name == "feature_flag")
        )
        await session.commit()


async def _audit_rows(session: AsyncSession, marker: str) -> list[AuditSqlLog]:
    result = await session.execute(
        select(AuditSqlLog)
        .where(AuditSqlLog.table_name == "feature_flag")
        .where(AuditSqlLog.parameters.cast(Text).contains(marker))
    )
    return list(result.scalars())


def _upsert(name: str):
    stmt = pg_insert(FeatureFlag).values(name=name, is_enabled=False)
    return stmt.on_conflict_do_update(
        index_elements=[FeatureFlag.name], set_={"is_enabled": False}
    )


@pytest.mark.asyncio
async def test_core_upsert_is_journaled_at_commit(sessions):
    # GIVEN an upsert built with Core (no ORM flush), as the OAuth store does
    name = f"auditProbe{uuid4().hex[:8]}"

    # WHEN it is executed and committed
    async with sessions() as session:
        await session.execute(_upsert(name))
        await session.commit()

    # THEN one audit row records it
    async with sessions() as session:
        rows = await _audit_rows(session, name)
    assert [row.operation for row in rows] == ["INSERT"]
    assert rows[0].table_name == "feature_flag"


@pytest.mark.asyncio
async def test_rolled_back_core_dml_is_not_journaled_later(sessions):
    # GIVEN a Core upsert rolled back, then an ORM insert on another session
    rolled_back = f"auditProbe{uuid4().hex[:8]}"
    committed = f"auditProbe{uuid4().hex[:8]}"
    async with sessions() as session:
        await session.execute(_upsert(rolled_back))
        await session.rollback()

    # WHEN the next session commits an ORM write
    async with sessions() as session:
        session.add(FeatureFlag(name=committed, is_enabled=False))
        await session.commit()

    # THEN only the committed write is journaled: the rolled back statement
    # was discarded, not carried over to the next commit on the connection
    async with sessions() as session:
        assert await _audit_rows(session, rolled_back) == []
        assert [row.operation for row in await _audit_rows(session, committed)] == [
            "INSERT"
        ]
