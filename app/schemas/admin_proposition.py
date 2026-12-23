"""Schemas of the « Proposer un administrateur » flow.

A proposition is an email plus a history row (who proposed which address and
when): no role is ever granted from it.
"""

from datetime import datetime

from pydantic import ConfigDict, EmailStr, Field

from app.constants.email import ADMIN_PROPOSITION_MAX_EMAILS
from app.schemas.base import APIModel, Siren9


class AdminPropositionBatchCreate(APIModel):
    """Body of ``POST /users/propose-admin``: the OP and the proposed addresses."""

    op_id: Siren9 = Field(
        ...,
        description="SIREN de l'organisme public pour lequel un administrateur est proposé.",
    )
    emails: list[EmailStr] = Field(
        ...,
        min_length=1,
        max_length=ADMIN_PROPOSITION_MAX_EMAILS,
        description=(
            "Adresses des personnes proposées (la sienne est acceptée), "
            f"{ADMIN_PROPOSITION_MAX_EMAILS} au plus."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219400012",
                    "emails": ["maire@commune.fr", "dgs@commune.fr"],
                }
            ]
        }
    )


class AdminPropositionBatchResponse(APIModel):
    """Result of ``POST /users/propose-admin``.

    The emails leave through the Procrastinate worker: ``queued`` counts the
    jobs accepted by the queue, NOT the emails sent or delivered by Brevo.
    ``queued < total`` means the connector refused some jobs; ``failed_emails``
    lists those addresses so the caller can retry them alone.
    """

    total: int = Field(description="Adresses distinctes reçues")
    queued: int = Field(
        description="Propositions mises en file pour le worker (pas un statut d'envoi)"
    )
    failed_emails: list[str] = Field(
        default_factory=list,
        description="Adresses dont la mise en file a échoué, à réessayer",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "total": 2,
                    "queued": 1,
                    "failedEmails": ["dgs@commune.fr"],
                }
            ]
        }
    )


class AdminPropositionListParams(APIModel):
    """Query parameters of ``GET /users/admin-propositions``."""

    op_id: Siren9 = Field(
        ..., description="SIREN de l'organisme public dont on liste les propositions."
    )


class AdminPropositionPersonneResponse(APIModel):
    """Name of the person who sent a proposition."""

    nom: str | None = None
    prenom: str | None = None


class AdminPropositionResponse(APIModel):
    """One proposition sent for an OP: « Invitation envoyée par X à Y le Z »."""

    email: str = Field(description="Adresse proposée comme administrateur")
    created_at: datetime = Field(description="Date d'envoi de la proposition")
    proposed_by: AdminPropositionPersonneResponse | None = Field(
        default=None,
        description="Auteur de la proposition, null si son compte n'existe plus",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "email": "maire@commune.fr",
                    "createdAt": "2026-11-16T09:30:00Z",
                    "proposedBy": {"nom": "Durand", "prenom": "Alice"},
                }
            ]
        }
    )
