from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BeforeValidator,
    ConfigDict,
    EmailStr,
    Field,
    StrictBool,
    StringConstraints,
)

from app.constants.pattern import USER_PREFERENCE_KEY_PATTERN
from app.constants.user import USER_PREFERENCES_MAX_KEYS
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.enums.role import RoleEnum
from app.schemas.base import APIModel, CountInt, SafeTextOptional
from app.schemas.user_role import UserRoleDetailResponse


UserPreferenceKey = Annotated[
    str, StringConstraints(pattern=USER_PREFERENCE_KEY_PATTERN)
]
"""Key of a display preference: lowerCamelCase identifier, 64 characters max."""

UserPreferencesInput = Annotated[
    dict[UserPreferenceKey, StrictBool], Field(max_length=USER_PREFERENCES_MAX_KEYS)
]
"""Preferences as accepted in input: validated keys, real booleans, bounded size."""

UserPreferencesOutput = Annotated[
    dict[str, bool], BeforeValidator(lambda value: value if value is not None else {})
]
"""Preferences as exposed: a ``User`` row not yet flushed carries ``None``, the
column default only applies at INSERT time, so ``None`` reads as an empty bag."""


class UserBase(APIModel):
    """Base User schema with common fields."""

    nom: SafeTextOptional = Field(default=None, description="Nom de l'utilisateur")
    prenom: SafeTextOptional = Field(
        default=None, description="Prénom de l'utilisateur"
    )
    email: EmailStr = Field(..., description="Email de l'utilisateur")
    proconnect_siret: str | None = Field(
        default=None, description="SIRET ProConnect de l'utilisateur"
    )
    is_active: bool | None = Field(default=None, description="Statut actif/inactif")
    is_pending: bool = Field(
        default=True, description="Utilisateur en attente de validation"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Michel",
                    "prenom": "Paul",
                    "email": "user@example.com",
                    "proconnectSiret": "12345678900011",
                    "isActive": True,
                    "isPending": False,
                }
            ]
        }
    )


class UserUpdate(APIModel):
    """Schema for updating user fields (all optional). Roles can be included for role updates."""

    nom: SafeTextOptional = None
    prenom: SafeTextOptional = None
    email: EmailStr | None = None
    proconnect_siret: str | None = None
    is_active: bool | None = None
    is_pending: bool | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Michel",
                    "prenom": "Paul",
                    "email": "user@example.com",
                    "proconnectSiret": "12345678900011",
                    "isActive": True,
                    "isPending": False,
                }
            ]
        }
    )


class UserListParams(APIModel):
    """Query parameters for the user listing endpoint (includes pagination)."""

    activated: bool | None = Field(
        default=None, description="Filter by activation status"
    )
    is_pending: bool | None = Field(
        default=None, description="Filter by pending status"
    )
    op_id: str | None = Field(default=None, description="Filter by OP SIREN")
    role: RoleEnum | None = Field(default=None, description="Filter by role")
    search: str | None = Field(
        default=None,
        description="Text filter on last name, first name or email (case-insensitive)",
    )
    api_entreprise_statut: ApiEntrepriseStatutEnum | None = Field(
        default=None,
        description=(
            "Filter by SIREN resolution status: known_op (organisme IPPER), "
            "public_op_external (administration publique hors IPPER), "
            "private_entity (entité privée), not_found"
        ),
    )
    order_by: Literal["name", "lastLogin"] = Field(
        default="name", description="Sort field: 'name' or 'lastLogin'"
    )
    parents_only: bool = Field(
        default=True,
        description="Only load direct roles per user (exclude inherited)",
    )
    page: int = Field(1, ge=1, description="Numéro de la page")
    page_size: int = Field(10, ge=1, le=100, description="Nombre d'éléments par page")
    order_direction: Literal["asc", "desc"] = Field(
        "asc", description="Direction du tri"
    )


class UserResponse(UserBase):
    """Schema for user response with ID and timestamps."""

    id: UUID = Field(..., description="ID de l'utilisateur")
    created_at: datetime | None = Field(default=None, description="Date de création")
    updated_at: datetime | None = Field(
        default=None, description="Date de dernière modification"
    )
    last_login_at: datetime | None = Field(
        default=None, description="Date de dernière connexion (dernière session créée)"
    )
    nombre_connexions: CountInt = Field(
        default=0, description="Nombre total de connexions réussies"
    )
    cgu_accepted_at: datetime | None = Field(
        default=None, description="Date d'acceptation des CGU"
    )
    preferences: UserPreferencesOutput = Field(
        default_factory=dict,
        description="Préférences d'affichage (clé lowerCamelCase → booléen), "
        "propriété du front : le back les stocke sans les interpréter",
    )
    api_entreprise_nom: str | None = Field(
        default=None,
        description="Nom de l'organisme retourné par l'API Recherche Entreprises",
    )
    api_entreprise_statut: ApiEntrepriseStatutEnum | None = Field(
        default=None, description="Statut de résolution du SIREN"
    )
    roles: dict[str, UserRoleDetailResponse] = Field(
        default_factory=dict,
        description="Rôles de l'utilisateur (clé = opId ou 'global')",
    )

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "c84fd94b-d08f-4c7f-bf9e-874d76ea4501",
                    "nom": "Michel",
                    "prenom": "Paul",
                    "email": "user@example.com",
                    "proconnectSiret": "12345678900011",
                    "isActive": True,
                    "isPending": False,
                    "createdAt": "2025-04-14T12:00:00+00:00",
                    "updatedAt": "2025-04-15T10:30:00+00:00",
                    "lastLoginAt": "2025-04-15T14:30:00+00:00",
                    "nombreConnexions": 12,
                    "cguAcceptedAt": "2025-04-14T12:00:00+00:00",
                    "apiEntrepriseNom": "CAPGEMINI TECHNOLOGY SERVICES",
                    "apiEntrepriseStatut": "private_entity",
                    "roles": {
                        "219400801": {
                            "role": "admin",
                            "isInherited": False,
                            "opDetail": {
                                "nom": "Vincennes",
                                "typeOp": "commune",
                            },
                        },
                        "global": {
                            "role": "ipper_admin",
                            "isInherited": False,
                            "opDetail": None,
                        },
                    },
                }
            ]
        },
    )


class UserPreferencesUpdate(APIModel):
    """Preferences to merge into the current user's bag; absent keys are kept."""

    preferences: UserPreferencesInput = Field(
        ...,
        description="Clés à écrire (lowerCamelCase → booléen). Les clés absentes "
        "du corps sont conservées.",
    )

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"preferences": {"tutoBienvenueVu": True}}]}
    )


class UserPreferencesResponse(APIModel):
    """The whole preferences bag of the current user after a patch."""

    preferences: dict[str, bool] = Field(
        ..., description="Préférences d'affichage de l'utilisateur après fusion"
    )


class UserOrganisationResponse(APIModel):
    """Organisation info of a user, for the user fiche (IS-1491).

    - public-org user: resolved from the organisme_public matching the SIREN
      (first 9 chars of proconnect_siret) — nom and type come from the OP;
    - non-OP user: from the SIREN-resolution snapshot taken at account
      creation (api_entreprise_nom / api_entreprise_statut), else nulls.
    """

    nom: str | None = Field(default=None, description="Nom de l'organisation")
    siret: str | None = Field(
        default=None, description="SIRET ProConnect de l'organisation"
    )
    siren: str | None = Field(
        default=None, description="SIREN (9 premiers caractères du SIRET)"
    )
    type: str | None = Field(
        default=None,
        description="Type d'organisation (type_op pour un organisme public)",
    )
