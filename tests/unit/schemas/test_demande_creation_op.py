"""Unit tests for the organisme public creation request schemas (IS-1786, IS-1811)."""

from pydantic import ValidationError
import pytest

from app.enums.demande_creation_op_state import DemandeCreationOpStateEnum
from app.schemas.demande_creation_op import (
    DemandeCreationOpAcceptRequest,
    DemandeCreationOpRefuseRequest,
    DemandeCreationOpStateResponse,
)


def test_state_response_exposes_no_requester_identity():
    """
    GIVEN a state response built for a request sent by a colleague
    WHEN serialised
    THEN it carries only state / siren / nom / requestedAt / requestedByMe (IS-1814).
    """
    body = DemandeCreationOpStateResponse(
        state=DemandeCreationOpStateEnum.pending,
        siren="219400801",
        nom="Ville de Vincennes",
        requested_by_me=False,
    ).model_dump(by_alias=True)

    assert set(body) == {"state", "siren", "nom", "requestedAt", "requestedByMe"}
    assert body["requestedByMe"] is False


def test_accept_schema_requires_type_op():
    """
    GIVEN an accept payload without typeOp
    WHEN building DemandeCreationOpAcceptRequest
    THEN a ValidationError is raised.
    """
    with pytest.raises(ValidationError):
        DemandeCreationOpAcceptRequest.model_validate({})


def test_refuse_schema_rejects_blank_reason():
    """
    GIVEN a blank refusal reason
    WHEN building DemandeCreationOpRefuseRequest
    THEN a ValidationError is raised.
    """
    with pytest.raises(ValidationError):
        DemandeCreationOpRefuseRequest.model_validate({"refusalReason": "   "})
