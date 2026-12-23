from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import ConfigDict, EmailStr, Field, field_validator, model_validator

from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.role import RoleEnum
from app.schemas.base import APIModel, NonBlankSafeText, SafeText
from app.schemas.pagination import PaginatedResponse
from app.utils.csv_injection import validate_no_formula


OrganisationType = Literal["private", "public"]
"""Type of the requesting user's organisation (IS-1490).

- "private": the user's SIREN (first 9 chars of proconnect_siret) does not
  match any organisme_public (or the SIRET is missing) — same semantics as
  ``app.services.organisme_public.is_user_from_private_org``.
- "public": the user's SIREN matches an existing organisme_public.
"""

DemandeAccesOrderBy = Literal[
    "dateDemande",
    "nom",
    "prenom",
    "statut",
    "roles",
    "collectivite",
    "siren",
    "email",
]
"""Sortable columns of the admin demandes table (one entry per table column)."""


def split_full_contact_name(full_name: str) -> tuple[str, str]:
    """Split a referent contact's full name into (first name, last name).

    Same split rule as the backfill of the legacy single ``contact_nom``
    column: two words are a first name and a last name, a single word is a last
    name with no known first name, and three words or more keep the first one
    as the first name and the rest as the last name.
    """
    words = full_name.split()
    if len(words) <= 1:
        return "", " ".join(words)
    return words[0], " ".join(words[1:])


class DemandeAccesItemSchema(APIModel):
    """One OP access request with contact info."""

    op_id: str
    contact_prenom: NonBlankSafeText | None = Field(
        default=None,
        max_length=255,
        description=(
            "Prénom du contact référent. Facultatif : omis ou `null`, il est "
            "scindé du nom complet envoyé dans `contactNom` (« Marie Dupont » → "
            "« Marie » et « Dupont »), un nom complet d'un seul mot laissant le "
            "prénom vide. Envoyé vide, il est refusé."
        ),
    )
    contact_nom: NonBlankSafeText = Field(
        max_length=255,
        description=(
            "Nom du contact référent (obligatoire). Porte le nom complet quand "
            "`contactPrenom` est omis ou `null`, et le seul nom de famille sinon."
        ),
    )
    contact_email: EmailStr
    justification: SafeText

    @field_validator("justification")
    @classmethod
    def validate_justification(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("La justification ne peut pas être vide")
        return v

    @model_validator(mode="after")
    def split_contact_name_when_prenom_missing(self) -> Self:
        """Derive the first name of a client that sends only the full name.

        The first name and the last name are stored in their own columns; a
        client that sends the whole referent name in ``contact_nom`` ("Marie
        Dupont") gets it split here rather than rejected. A client that sends
        ``contactPrenom`` keeps full control of the split.

        After validation ``contact_prenom`` is never ``None``; a one-word full
        name leaves it empty, which is what the column backfill stores too. The
        two halves are fresh strings, so the formula guard runs on them again:
        the field validators only saw the unsplit name.
        """
        if self.contact_prenom is None:
            prenom, nom = split_full_contact_name(self.contact_nom)
            validate_no_formula(prenom)
            validate_no_formula(nom)
            self.contact_prenom, self.contact_nom = prenom, nom
        return self


class DemandeAccesCreate(APIModel):
    """Schema for creating access request(s). User provides a list of demandes with contact info."""

    demandes: list[DemandeAccesItemSchema]
    cgu_accepted: bool = Field(
        default=False, description="L'utilisateur a accepté les CGU"
    )

    @field_validator("demandes")
    @classmethod
    def validate_demandes(
        cls, v: list[DemandeAccesItemSchema]
    ) -> list[DemandeAccesItemSchema]:
        if not v:
            raise ValueError("Au moins une demande d'accès doit être fournie")
        # Deduplicate by op_id while preserving order
        seen = set()
        unique = []
        for item in v:
            if item.op_id not in seen:
                seen.add(item.op_id)
                unique.append(item)
        return unique

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "demandes": [
                        {
                            "opId": "219400801",
                            "contactPrenom": "Marie",
                            "contactNom": "Martin",
                            "contactEmail": "marie.martin@mairie.fr",
                            "justification": "Responsable énergie de la collectivité",
                        }
                    ],
                    "cguAccepted": True,
                },
            ]
        }
    )


class DemandeAccesBase(APIModel):
    """Base schema with common access request fields."""

    op_id: str
    status: DemandeAccesStatusEnum


class DemandeAccesResponse(DemandeAccesBase):
    """Schema for access request response with joined user/OP info."""

    id: UUID
    user_id: UUID
    processed_by_id: UUID | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    # Contact info (responsable de la demande côté demandeur)
    contact_prenom: str | None = None
    contact_nom: str | None = None
    contact_email: str | None = None
    justification: str | None = None

    # Processing info
    assigned_role: RoleEnum | None = Field(
        default=None,
        description="Rôle attribué à l'acceptation de la demande (null tant que la demande est en attente ou refusée)",
    )
    refusal_reason: str | None = Field(
        default=None,
        description="Motif du refus (renseigné uniquement pour les demandes refusées)",
    )
    processed_at: datetime | None = Field(
        default=None,
        description="Date de traitement de la demande (acceptation ou refus)",
    )

    # Joined info
    user_email: str | None = None
    user_nom: str | None = None
    user_prenom: str | None = None
    op_nom: str | None = None
    processed_by_email: str | None = None

    model_config = ConfigDict(from_attributes=True)


class DemandeAccesRefuseRequest(APIModel):
    """Schema for refusing an access request. The refusal reason is mandatory."""

    refusal_reason: NonBlankSafeText = Field(
        description="Motif du refus communiqué à l'utilisateur (obligatoire)",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "refusalReason": "La collectivité ciblée ne correspond pas à votre organisation",
                },
            ]
        }
    )


class DemandeAccesAcceptRequest(APIModel):
    """Schema for accepting an access request. Admin chooses the role to assign."""

    role: RoleEnum = RoleEnum.editor


class DemandeAccesListParams(APIModel):
    """Query parameters for the admin demandes listing (paginated table, IS-1490).

    One row per demande (a single user may have several distinct demandes).
    Default sort: most recent demande first.
    """

    status: DemandeAccesStatusEnum | None = Field(
        default=None,
        description="Filtre par statut de la demande (pending, accepted, refused)",
    )
    search: str | None = Field(
        default=None,
        max_length=100,
        description="Recherche par numéro SIREN ou nom de collectivité (insensible à la casse)",
    )
    type_organisation: OrganisationType | None = Field(
        default=None,
        description="Filtre par type d'organisation du demandeur (private / public)",
    )
    op_id: str | None = Field(
        default=None,
        description="Filtre par OP SIREN (obligatoire pour les OP admins)",
    )
    user_id: UUID | None = Field(
        default=None,
        description="Filtre par demandeur (fiche utilisateur : toutes les demandes d'un user)",
    )
    order_by: DemandeAccesOrderBy = Field(
        default="dateDemande",
        description="Champ de tri (une valeur par colonne du tableau)",
    )
    order_direction: Literal["asc", "desc"] = Field(
        default="desc",
        description="Direction du tri",
    )
    page: int = Field(1, ge=1, description="Numéro de la page")
    page_size: int = Field(10, ge=1, le=100, description="Nombre d'éléments par page")


class DemandeAccesListItemResponse(APIModel):
    """One row of the admin demandes table, also used by the user fiche.

    One row per demande (IS-1490). Carries the fiche fields (IS-1491/1494) so
    the fiche view can be served by the same filtered listing:
    - pending demandes: responsable_* / contexte_mission describe the request,
      role stays null;
    - accepted demandes: role carries the assigned role, date_traitement the
      decision date;
    - refused demandes: motif_refus carries the refusal reason.
    """

    id: UUID = Field(..., description="ID de la demande")
    user_id: UUID = Field(..., description="ID du demandeur")
    date_demande: datetime = Field(..., description="Date de la demande")
    nom: str | None = Field(default=None, description="Nom du demandeur")
    prenom: str | None = Field(default=None, description="Prénom du demandeur")
    statut: DemandeAccesStatusEnum = Field(..., description="Statut de la demande")
    role: RoleEnum | None = Field(
        default=None,
        description="Rôle attribué (renseigné uniquement une fois la demande acceptée)",
    )
    collectivite: str | None = Field(
        default=None,
        description="Nom de la collectivité de rattachement",
    )
    siren: str = Field(..., description="SIREN de la collectivité de rattachement")
    email: str | None = Field(default=None, description="Adresse mail du demandeur")
    # Fiche fields (IS-1491 / IS-1494)
    responsable_prenom: str | None = Field(
        default=None,
        description="Prénom du responsable (contact déclaré sur la demande)",
    )
    responsable_nom: str | None = Field(
        default=None,
        description="Nom de famille du responsable (contact déclaré sur la demande)",
    )
    responsable_email: str | None = Field(
        default=None,
        description="Email pro du responsable",
    )
    contexte_mission: str | None = Field(
        default=None,
        description="Contexte de la mission (justification déclarée sur la demande)",
    )
    motif_refus: str | None = Field(
        default=None,
        description="Motif du refus (demandes refusées)",
    )
    date_traitement: datetime | None = Field(
        default=None,
        description="Date de traitement (acceptation ou refus)",
    )


class DemandeAccesCountsResponse(APIModel):
    """Counts of access requests by status, used for badges (IS-1490).

    - badge menu "Demandes d'ajouts": sum of pending counts (all types)
    - badge onglet "Organisme privé": pending count with typeOrganisation=private
    """

    pending: int = Field(..., description="Nombre de demandes en attente")
    accepted: int = Field(..., description="Nombre de demandes acceptées")
    refused: int = Field(..., description="Nombre de demandes refusées")


class DemandeAccesListResponse(PaginatedResponse[DemandeAccesListItemResponse]):
    """Paginated demandes listing with global per-status counts (IS-1490 badges).

    ``counts`` is computed over the whole filtered + permission-scoped set (all
    pages) and ignores the ``status`` filter, so the three badge counters stay
    comparable even when the table is filtered by status.
    """

    counts: DemandeAccesCountsResponse = Field(
        ...,
        description="Nombre de demandes par statut, tous états de pagination et de filtrage par statut confondus",
    )
