"""Schemas for the dev-data helper endpoints."""

from app.schemas.base import APIModel


class DevConsoFillRequest(APIModel):
    """Optional filter for the mock conso fill (mirrors the CLI's --op-id)."""

    op_ids: list[str] | None = None


class DevConsoFillResponse(APIModel):
    """OP ids split by defer outcome for a mock conso fill request."""

    deferred_op_ids: list[str]
    already_queued_op_ids: list[str]
