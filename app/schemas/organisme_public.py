from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.core.constants import ORGANISME_PUBLIC_VERIFY_MAX_SIRENS
from app.enums.api_entreprise_statut import ApiEntrepriseStatutEnum
from app.enums.siren_verification import (
    SirenVerificationErrorCodeEnum,
    SirenVerificationStatusEnum,
)
from app.enums.type_op import TypeOpEnum
from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.organisme_public import InvalidSirenError
from app.exceptions.validation import error_type
from app.ressources.string import SIREN_NON_VALIDE
from app.schemas.base import APIModel
from app.schemas.pagination import ListResponse
from app.utils.csv_injection import validate_no_formula


def validate_siren_format(siren: str) -> str:
    """
    Valide le format d'un SIREN et retourne la version nettoyée.

    Formats acceptés (TEMPORAIRE - fix pour débloquer les utilisateurs):
    1. Format standard: exactement 9 chiffres (ex: "123456789")
    2. Format temporaire: "U" suivi de 8 chiffres (ex: "U12345678")

    Args:
        siren: Numéro SIREN à valider

    Returns:
        str: SIREN nettoyé (espaces supprimés)

    Raises:
        InvalidSirenError: Si le format n'est pas valide

    Note:
        Le format "U" + 8 chiffres est un fix temporaire pour gérer des données
        existantes incorrectes en base. Ce format devrait être corrigé à terme.
    """
    # Supprimer les espaces éventuels
    siren_clean = siren.strip().replace(" ", "")

    # Format standard: 9 chiffres
    if siren_clean.isdigit() and len(siren_clean) == 9:
        return siren_clean

    # Format temporaire: U suivi de 8 chiffres
    # TODO: Nettoyer les données en base et supprimer ce cas à terme
    if (
        len(siren_clean) == 9
        and siren_clean[0].upper() == "U"
        and siren_clean[1:].isdigit()
        and len(siren_clean[1:]) == 8
    ):
        return siren_clean

    # Format invalide
    raise InvalidSirenError()


def validate_siren_format_or_none(siren: str | None) -> str | None:
    """Validate SIREN format, normalizing missing values to ``None``.

    Designed for use with ``Annotated[Optional[str], AfterValidator(...)]`` on
    optional payload fields. Empty strings are treated as missing and
    normalized to ``None`` so the absence of a SIREN has a single
    representation in the model.

    A malformed SIREN is reported as a Pydantic error, not as the service-level
    :class:`~app.exceptions.organisme_public.InvalidSirenError`: raising a
    ``BaseError`` from a validator would escape Pydantic's error collection and
    lose the ``loc`` of the field it belongs to.

    Raises:
        PydanticCustomError: with the ``value_error.siren_format`` type when the
            value is not 9 digits or ``U`` + 8 digits.
    """
    if siren is None or siren == "":
        return None
    try:
        return validate_siren_format(siren)
    except InvalidSirenError as exc:
        raise PydanticCustomError(
            error_type(ValidationErrorCodeEnum.siren_format), SIREN_NON_VALIDE
        ) from exc


# Reusable optional-SIREN type for Pydantic schemas. Combines CSV-injection
# rejection (BeforeValidator) with SIREN-format enforcement (AfterValidator).
# Non-empty values must be 9 digits or `U` + 8 digits; empty/None passes
# through unchanged.
OptionalSiren = Annotated[
    str | None,
    BeforeValidator(validate_no_formula),
    AfterValidator(validate_siren_format_or_none),
]


class OrganismePublicBase(APIModel):
    # OptionalSiren applies CSV-injection rejection + SIREN-format validation
    # and normalizes empty values (None or "") to None.
    siren: OptionalSiren = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Fédération Nationale des Collectivités Concédantes et Régies",
                    "typeOp": "syndicat_mixte",
                    "siren": "784383304",
                }
            ]
        }
    )

    @model_validator(mode="before")
    @classmethod
    def strip_spaces_from_all_fields(cls, values):
        """Supprime les espaces en début et fin de tous les champs de type str"""
        if isinstance(values, dict):  # Vérifier si values est un dictionnaire
            return {
                field: value.strip() if isinstance(value, str) else value
                for field, value in values.items()
            }
        return values


class OrganismePublicSimple(APIModel):
    """Simplified schema for nested relationships to avoid circular dependencies."""

    id: str
    nom: str
    type_op: TypeOpEnum
    siren: str | None = None

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicDetailResponse(APIModel):
    """Slim OP detail for dict-based roles response.

    No id/siren — the dict key IS the opId.
    """

    nom: str
    type_op: TypeOpEnum

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicResponse(OrganismePublicBase):
    id: str
    nom: str
    type_op: TypeOpEnum
    source: str | None = Field(
        default=None,
        description="Origine de la création de l'organisme (ex: demande_utilisateur), "
        "null pour les organismes référencés par l'équipe data",
    )

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicWithChildrenResponse(OrganismePublicResponse):
    """Response schema for OrganismePublic with optional children list (direct children only)."""

    children: list[OrganismePublicSimple] | None = None

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicRecursiveChildrenResponse(OrganismePublicResponse):
    """Recursive schema for OrganismePublic with all descendants in tree structure."""

    children: list[OrganismePublicRecursiveChildrenResponse] | None = None

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicExternalVerificationSchema(APIModel):
    """Information OP from external API (API Recherche Entreprises)."""

    siren: str
    nom_complet: str
    type: Literal["public", "private", "unknown"]
    nature_juridique: str | None = None
    est_administration: bool = False
    etat_administratif: str | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "siren": "110068012",
                    "nomComplet": "MINISTERE DE LA TRANSITION ECOLOGIQUE",
                    "type": "public",
                    "natureJuridique": "7113",
                    "estAdministration": True,
                    "etatAdministratif": "A",
                }
            ]
        }
    )


class OrganismePublicExternalVerificationResponse(APIModel):
    """Response for SIREN external verification endpoint (enriched format)."""

    status: ApiEntrepriseStatutEnum
    op_name: str
    type: Literal["public", "private"] | None = None
    source: Literal["database", "external_api"]
    siren: str

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "known_op",
                    "opName": "Fédération Nationale des Collectivités",
                    "type": "public",
                    "source": "database",
                    "siren": "784383304",
                },
                {
                    "status": "public_op_external",
                    "opName": "MINISTERE DE LA TRANSITION ECOLOGIQUE",
                    "type": "public",
                    "source": "external_api",
                    "siren": "110068012",
                },
                {
                    "status": "private_entity",
                    "opName": "CAPGEMINI TECHNOLOGY SERVICES",
                    "type": "private",
                    "source": "external_api",
                    "siren": "479766842",
                },
            ]
        }
    )


class OrganismePublicSirenVerificationRequest(APIModel):
    """Body of ``POST /organismes-publics/verify``."""

    sirens: list[str] = Field(
        min_length=1,
        max_length=ORGANISME_PUBLIC_VERIFY_MAX_SIRENS,
        description="SIRENs to verify, as typed by the user (spaces, dashes "
        "and dots are tolerated). Results come back in the same order.",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"sirens": ["200054781", "200 054 781", "12345", "999999999"]}]
        }
    )


class OrganismePublicSirenVerificationOpSimple(APIModel):
    """Summary of an OP matched by ``POST /organismes-publics/verify``."""

    siren: str
    nom: str
    type_op: TypeOpEnum


class OrganismePublicSirenVerificationErrorSchema(APIModel):
    """Error attached to a SIREN that could not be resolved."""

    code: SirenVerificationErrorCodeEnum
    message: str


class OrganismePublicSirenVerificationResultResponse(APIModel):
    """Outcome for one submitted SIREN.

    ``input`` echoes the submitted value; ``siren`` is its normalized form, or
    None when the format is invalid. Exactly one of ``op`` / ``error`` is set.
    """

    input: str
    siren: str | None = None
    status: SirenVerificationStatusEnum
    op: OrganismePublicSirenVerificationOpSimple | None = None
    error: OrganismePublicSirenVerificationErrorSchema | None = None


class OrganismePublicSirenVerificationSummary(APIModel):
    """Counters over the results of ``POST /organismes-publics/verify``."""

    total: int
    found: int
    errors: int


class OrganismePublicSirenVerificationBatchResponse(APIModel):
    """Response of ``POST /organismes-publics/verify``: one result per input."""

    results: list[OrganismePublicSirenVerificationResultResponse]
    summary: OrganismePublicSirenVerificationSummary


class OrganismePublicSearchParams(APIModel):
    """Query parameters of ``GET /organismes-publics/search``."""

    q: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2)] = Field(
        description="Fragment of the name (e.g. « Colombes ») or start of the SIREN.",
    )
    limit: int = Field(default=20, ge=1, le=100, description="Maximum results.")


class OrganismePublicEquipeMembreResponse(APIModel):
    """One member of the team of an OP, as every member may see it."""

    prenom: str | None = Field(default=None, description="Prénom de l'utilisateur")
    nom: str | None = Field(default=None, description="Nom de l'utilisateur")
    is_admin: bool = Field(
        description="Vrai si l'utilisateur est administrateur direct de l'organisme"
    )


class OrganismePublicEquipeResponse(ListResponse[OrganismePublicEquipeMembreResponse]):
    """Response of ``GET /organismes-publics/{op_id}/equipe``.

    ``total`` is the number of active users holding a direct role on the OP;
    inherited roles are ignored, for the members and for ``admin_count``.
    """

    admin_count: int = Field(
        description="Nombre d'administrateurs directs actifs de l'organisme"
    )
