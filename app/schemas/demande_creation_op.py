"""Schemas for organisme public creation requests (IS-1786, IS-1810, IS-1811).

There is no ``DemandeCreationOpCreate`` payload: since IS-1810 the SIREN and
the organisme name come from the authenticated user's ProConnect context and
``source`` / ``status`` are always server-set, so the create endpoint takes
no body at all.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field

from app.enums.demande_creation_op_state import DemandeCreationOpStateEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.type_op import TypeOpEnum
from app.schemas.base import APIModel, NonBlankSafeText, SafeTextOptional
from app.schemas.pagination import PaginatedResponse


class DemandeCreationOpResponse(APIModel):
    """One organisme public creation request with joined requester/admin info."""

    id: UUID
    siren: str
    nom: str | None = None
    source: str
    status: DemandeCreationOpStatusEnum
    requested_by_id: UUID | None = None
    requested_by_email: str | None = None
    requested_by_prenom: str | None = None
    requested_by_nom: str | None = None
    requested_at: datetime = Field(..., description="Date de la demande")
    processed_by_id: UUID | None = None
    processed_by_email: str | None = None
    processed_at: datetime | None = Field(
        default=None,
        description="Date de traitement de la demande (acceptation ou refus)",
    )
    refusal_reason: str | None = Field(
        default=None,
        description="Motif du refus (renseigné uniquement pour les demandes refusées)",
    )
    created_op_id: str | None = Field(
        default=None,
        description="SIREN de l'organisme public créé à l'acceptation",
    )

    model_config = ConfigDict(from_attributes=True)


class DemandeCreationOpStateResponse(APIModel):
    """Referencing state of the current user's organisme public (IS-1811).

    Deliberately carries no requester identity: when the most recent request
    was submitted by a colleague of the same SIREN, only ``requested_by_me``
    tells the two apart (IS-1814).
    """

    state: DemandeCreationOpStateEnum = Field(
        ...,
        description="État du référencement de l'organisme public de l'utilisateur "
        "(op_referenced, no_request, pending, refused)",
    )
    siren: str = Field(
        ..., description="SIREN issu du SIRET ProConnect de l'utilisateur"
    )
    nom: str | None = Field(
        default=None,
        description="Nom de l'organisme : celui de l'OP s'il est référencé, sinon "
        "celui enregistré sur la demande, sinon celui connu du compte utilisateur",
    )
    requested_at: datetime | None = Field(
        default=None,
        description="Date de la demande la plus récente (états pending et refused)",
    )
    requested_by_me: bool | None = Field(
        default=None,
        description="Vrai si la demande la plus récente a été envoyée par l'utilisateur "
        "connecté, faux si elle vient d'un autre utilisateur du même SIREN "
        "(états pending et refused uniquement)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "state": "pending",
                    "siren": "479766842",
                    "nom": "MINISTERE DE LA DEFENSE",
                    "requestedAt": "2026-09-23T10:15:00+00:00",
                    "requestedByMe": True,
                },
            ]
        }
    )


class DemandeCreationOpListParams(APIModel):
    """Query parameters for the back-office creation requests queue."""

    status: DemandeCreationOpStatusEnum | None = Field(
        default=None,
        description="Filtre par statut de la demande (pending, accepted, refused)",
    )
    search: str | None = Field(
        default=None,
        max_length=100,
        description="Recherche par numéro SIREN ou nom d'organisme (insensible à la casse)",
    )
    order_direction: Literal["asc", "desc"] = Field(
        default="desc",
        description="Direction du tri sur la date de demande",
    )
    page: int = Field(1, ge=1, description="Numéro de la page")
    page_size: int = Field(10, ge=1, le=100, description="Nombre d'éléments par page")


class DemandeCreationOpCountsResponse(APIModel):
    """Counts of creation requests by status, used for back-office badges."""

    pending: int = Field(..., description="Nombre de demandes en attente")
    accepted: int = Field(..., description="Nombre de demandes acceptées")
    refused: int = Field(..., description="Nombre de demandes refusées")


class DemandeCreationOpListResponse(PaginatedResponse[DemandeCreationOpResponse]):
    """Paginated creation requests queue with global per-status counts.

    ``counts`` is computed over the whole filtered set (all pages) and ignores
    the ``status`` filter, so the badge counters stay comparable even when the
    table is filtered by status.
    """

    counts: DemandeCreationOpCountsResponse = Field(
        ...,
        description="Nombre de demandes par statut, tous états de pagination et de filtrage par statut confondus",
    )


class DemandeCreationOpAcceptRequest(APIModel):
    """Payload to accept a creation request: the admin chooses the OP type."""

    type_op: TypeOpEnum = Field(
        ...,
        description="Type de l'organisme public à créer",
    )
    nom: SafeTextOptional = Field(
        default=None,
        max_length=255,
        description="Nom de l'organisme (facultatif, prime sur le nom enregistré "
        "sur la demande)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"typeOp": "commune", "nom": "Ville de Vincennes"},
            ]
        }
    )


class DemandeCreationOpRefuseRequest(APIModel):
    """Payload to refuse a creation request. The refusal reason is mandatory."""

    refusal_reason: NonBlankSafeText = Field(
        description="Motif du refus communiqué à l'utilisateur (obligatoire)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "refusalReason": "Le SIREN indiqué ne correspond pas à un organisme public"
                },
            ]
        }
    )
