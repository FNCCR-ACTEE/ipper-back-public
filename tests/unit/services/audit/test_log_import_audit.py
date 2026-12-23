"""Unit tests for log_import_audit.

An IMPORT entry is carried by the request that uploaded the file, attached to
the OP processed, and says in its description whether the OP failed.
"""

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from app.constants.audit import (
    ACTION_IMPORT,
    AUDIT_ERROR_MAX_LENGTH,
    AUDIT_ERROR_TRUNCATION_SUFFIX,
    ENTITY_SITE_IMPORT,
)
from app.services.audit.helper import log_import_audit


_LOG_ACTIVITY = "app.services.audit.helper._log_activity"
VOLUMES = {"sites_crees": 3, "batiments_crees": 5}


@pytest.mark.asyncio
class TestLogImportAudit:
    async def test_successful_op_is_described_as_an_import(self):
        """GIVEN the volumes written for an OP
        WHEN log_import_audit is called without an error
        THEN the IMPORT entry carries the request id, the OP and the volumes,
        and its description names the OP
        """
        import_id = uuid4()

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_import_audit(
                import_id=import_id,
                op_id="123456789",
                op_name="Mairie de Test",
                new_values=VOLUMES,
            )

        kwargs = mock_log.await_args.kwargs
        assert kwargs["action"] == ACTION_IMPORT
        assert kwargs["entity_type"] == ENTITY_SITE_IMPORT
        assert kwargs["entity_id"] == import_id
        assert kwargs["entity_name"] == "Mairie de Test"
        assert kwargs["op_id"] == "123456789"
        assert kwargs["op_name"] == "Mairie de Test"
        assert kwargs["new_values"] == VOLUMES
        assert (
            kwargs["description"] == "Import de sites de l'organisme 'Mairie de Test'"
        )

    async def test_failed_op_carries_the_error(self):
        """GIVEN an OP whose import failed and whose name is unknown
        WHEN log_import_audit is called with the error
        THEN the description says the import failed, names the SIREN, and the
        error is added to new_values without altering the caller's dict
        """
        volumes = {}

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_import_audit(
                import_id=uuid4(),
                op_id="987654321",
                op_name=None,
                new_values=volumes,
                erreur="boom",
            )

        kwargs = mock_log.await_args.kwargs
        assert kwargs["entity_name"] == "987654321"
        assert kwargs["description"] == (
            "Échec de l'import de sites de l'organisme '987654321'"
        )
        assert kwargs["new_values"] == {"erreur": "boom"}
        assert volumes == {}

    async def test_long_error_is_truncated(self):
        """GIVEN a driver error embedding the failing statement and parameters
        WHEN log_import_audit is called with it
        THEN only the first AUDIT_ERROR_MAX_LENGTH characters are stored,
        followed by the truncation marker
        """
        erreur = "IntegrityError: " + "x" * (AUDIT_ERROR_MAX_LENGTH * 2)

        with patch(_LOG_ACTIVITY, new_callable=AsyncMock) as mock_log:
            await log_import_audit(
                import_id=uuid4(),
                op_id="987654321",
                op_name=None,
                new_values={},
                erreur=erreur,
            )

        stored = mock_log.await_args.kwargs["new_values"]["erreur"]
        assert stored == erreur[:AUDIT_ERROR_MAX_LENGTH] + AUDIT_ERROR_TRUNCATION_SUFFIX
