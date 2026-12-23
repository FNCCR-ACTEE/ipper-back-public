"""Unit tests for system-actor attribution in the audit helpers (IS-1581).

An ingestion job has no authenticated user: the entry carries user_id NULL
and the actor label in user_name, regardless of the request context.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import ENTITY_CONSOMMATION_PDL, SYSTEM_ACTOR_ENEDIS
from app.core.context import user_id_ctx, user_name_ctx
from app.schemas.audit.activity import ActivityResponse
from app.services.audit.helper import _log_activity, log_create_audit


def _mock_session_factory():
    """Async-context-manager session factory mirroring db.session_factory."""
    session = AsyncMock()
    factory = MagicMock()
    factory.return_value.__aenter__ = AsyncMock(return_value=session)
    factory.return_value.__aexit__ = AsyncMock(return_value=False)
    return factory, session


@pytest.mark.asyncio
class TestSystemActor:
    async def test_log_activity_system_actor_overrides_context(self):
        """GIVEN a request context with an authenticated user
        WHEN _log_activity is called with a system_actor
        THEN the entry is attributed to the system actor, not the user
        """
        factory, session = _mock_session_factory()
        user_token = user_id_ctx.set(uuid4())
        name_token = user_name_ctx.set("Jane Doe")
        try:
            with (
                patch("app.services.audit.helper.db") as mock_db,
                patch(
                    "app.services.audit.helper.get_audit_settings",
                    return_value=MagicMock(activity_logs=True),
                ),
            ):
                mock_db.session_factory = factory
                await _log_activity(
                    action="CREATE",
                    entity_type=ENTITY_CONSOMMATION_PDL,
                    entity_id=uuid4(),
                    description="Création de la consommation",
                    system_actor=SYSTEM_ACTOR_ENEDIS,
                )
        finally:
            user_id_ctx.reset(user_token)
            user_name_ctx.reset(name_token)

        entry = session.add.call_args.args[0]
        assert entry.user_id is None
        assert entry.user_name == SYSTEM_ACTOR_ENEDIS

    async def test_log_create_audit_threads_system_actor(self):
        """log_create_audit forwards system_actor down to _log_activity."""
        with patch(
            "app.services.audit.helper._log_activity", new_callable=AsyncMock
        ) as mock_log:
            await log_create_audit(
                entity_type=ENTITY_CONSOMMATION_PDL,
                entity_id=uuid4(),
                entity_name="mars 2025",
                system_actor=SYSTEM_ACTOR_ENEDIS,
            )

        assert mock_log.call_args.kwargs["system_actor"] == SYSTEM_ACTOR_ENEDIS


def test_activity_response_accepts_null_user_id():
    """ActivityResponse serializes system entries (user_id None)."""
    response = ActivityResponse(
        id=uuid4(),
        user_id=None,
        user_name=SYSTEM_ACTOR_ENEDIS,
        action="CREATE",
        entity_type=ENTITY_CONSOMMATION_PDL,
        entity_id=uuid4(),
        description="Création de la consommation du point de livraison 'mars 2025'",
        created_at="2026-07-29T10:00:00+00:00",
    )
    assert response.user_id is None
    assert response.user_name == SYSTEM_ACTOR_ENEDIS
