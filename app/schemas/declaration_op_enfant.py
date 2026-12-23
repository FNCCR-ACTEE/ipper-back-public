from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.enums.declaration_op_enfant_motif import DeclarationOpEnfantMotifEnum
from app.enums.declaration_op_enfant_source import DeclarationOpEnfantSourceEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.declaration_op_enfant_verification_status import (
    DeclarationOpEnfantVerificationStatusEnum,
)
from app.schemas.base import APIModel, Siren9
from app.schemas.organisme_public import OrganismePublicSimple
from app.schemas.pagination import PaginatedResponse


class DeclarationOpEnfantCreate(APIModel):
    """Schema for creating a child-OP perimeter change declaration.

    The client only provides the target children list (``enfants_cibles``); the
    current children (``enfants_actuels``) are computed server-side from the
    database at declaration time.

    Validation performed here (no DB access): ``op_id`` and every entry of
    ``enfants_cibles`` must be a well-formed SIREN, the target list must not be
    empty, and ``op_id`` must not appear in its own target list. The ancestors
    of ``op_id`` are refused by the service (422, IS-2159), which needs the
    hierarchy stored in the database.

    ``source`` tells where the list comes from: ``banatic`` (default) is the
    proposed list confirmed as is, ``import_utilisateur`` the SIRENs retained
    by the file check (IS-1922). In both cases the list replaces the whole
    perimeter of the OP at declaration time and the declaration is recorded
    ``accepted`` (IS-1923, IS-1625): only the SIRENs known in the database are
    kept, and an empty result is refused. ``import_ipper_hors_plateforme`` is
    reserved to the back-office import
    (``POST /admin/declarations-op-enfants/import-hors-plateforme``, IS-2005)
    and refused here.
    """

    op_id: Siren9 = Field(..., description="SIREN de l'OP concerné par la déclaration")
    enfants_cibles: list[Siren9] = Field(
        ...,
        min_length=1,
        description="Liste cible des SIREN d'OP enfants souhaitée par le déclarant",
    )
    source: DeclarationOpEnfantSourceEnum = Field(
        DeclarationOpEnfantSourceEnum.banatic,
        description=(
            "Origine de la liste : `banatic` (liste proposée confirmée telle quelle) "
            "ou `import_utilisateur` (SIREN retenus par le contrôle de fichier). "
            "Dans les deux cas la liste remplace entièrement le périmètre de l'OP "
            "à la validation et la déclaration est acceptée immédiatement. "
            "`import_ipper_hors_plateforme` est réservé à l'import back-office et "
            "refusé ici."
        ),
    )

    @field_validator("source")
    @classmethod
    def reject_back_office_source(
        cls, v: DeclarationOpEnfantSourceEnum
    ) -> DeclarationOpEnfantSourceEnum:
        # Only the back-office import (IS-2005) records this source.
        if v == DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme:
            raise ValueError(
                "source import_ipper_hors_plateforme réservée à l'import back-office"
            )
        return v

    @field_validator("enfants_cibles")
    @classmethod
    def validate_enfants_cibles(cls, v: list[str]) -> list[str]:
        # Deduplicate non-empty SIREN while preserving order.
        seen: set[str] = set()
        unique: list[str] = []
        for siren in v:
            cleaned = siren.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                unique.append(cleaned)
        return unique

    @model_validator(mode="after")
    def reject_self_reference(self) -> DeclarationOpEnfantCreate:
        # An OP cannot declare itself as one of its own children.
        if self.op_id in self.enfants_cibles:
            raise ValueError(
                "op_id ne peut pas figurer dans sa propre liste d'enfants cibles"
            )
        return self


class DeclarationOpEnfantResponse(APIModel):
    """Schema for a declaration returned to the client."""

    id: UUID
    op_id: str
    enfants_actuels: list[str]
    enfants_cibles: list[str]
    status: DeclarationOpEnfantStatusEnum
    source: DeclarationOpEnfantSourceEnum
    declared_by_id: UUID | None = None
    declared_at: datetime
    processed_by_id: UUID | None = None
    processed_at: datetime | None = None
    created_at: datetime | None = None
    verification_status: DeclarationOpEnfantVerificationStatusEnum | None = Field(
        None,
        description=(
            "`a_verifier` pour toute déclaration faite par un membre de l'OP "
            "(demande de vérification pour le CSM), `verifie` une fois marquée "
            "par un CSM, ou d'emblée pour un import back-office (vérifié par "
            "l'admin importateur). Null uniquement pour les déclarations "
            "antérieures à la file de vérification"
        ),
    )
    expediteur: str | None = Field(
        None,
        description=(
            "IS-2005 : expéditeur du fichier reçu hors plateforme (texte libre), "
            "null pour les autres sources"
        ),
    )
    commentaire: str | None = Field(
        None, description="IS-2005 : commentaire libre de l'équipe IPPER, null sinon"
    )
    fichier_nom: str | None = Field(
        None, description="IS-2005 : nom du fichier importé, null sinon"
    )


class DeclarationOpEnfantPersonneResponse(APIModel):
    """Name of a person shown next to a declaration (author, administrator)."""

    nom: str | None = None
    prenom: str | None = None


class DeclarationOpEnfantStatusResponse(APIModel):
    """Per-OP declaration status used to drive front display.

    ``declaration_validee`` is True only when the latest declaration for the OP
    is ``accepted``; the front hides the declaration step in that case.

    ``declaree`` tells whether a user of the organisme declared its member
    collectivities (a back-office import does not count), and the
    administrators of the organisme are listed for every member.

    ``collectivites`` lists the current children of the organisme, while
    ``maj_le`` and ``maj_par`` describe the latest user declaration: after a
    back-office import the list may differ from what that user declared.
    """

    op_id: str
    declaration_validee: bool
    status: DeclarationOpEnfantStatusEnum | None = None
    declaree: bool | None = Field(
        None,
        description="Collectivités adhérentes déclarées par un utilisateur ; "
        "null si l'organisme n'a pas de collectivités membres",
    )
    collectivites: list[OrganismePublicSimple] | None = Field(
        None,
        description="Collectivités adhérentes actuelles (peuvent différer de la "
        "dernière déclaration utilisateur après un import back-office), "
        "null si non déclaré",
    )
    maj_le: datetime | None = Field(
        None,
        description="Date de la dernière déclaration faite par un utilisateur "
        "(les imports back-office ne comptent pas), null si non déclaré",
    )
    maj_par: DeclarationOpEnfantPersonneResponse | None = Field(
        None,
        description="Auteur de la dernière déclaration faite par un utilisateur "
        "(les imports back-office ne comptent pas), null si non déclaré",
    )
    is_admin: bool = Field(
        description=(
            "L'utilisateur connecté est administrateur de l'organisme "
            "(direct ou hérité d'un organisme parent)"
        )
    )
    administrateurs: list[DeclarationOpEnfantPersonneResponse] = Field(
        description=(
            "Administrateurs directs actifs de l'organisme (ceux hérités d'un "
            "organisme parent sont exclus)"
        )
    )


class DeclarationOpEnfantVerificationListParams(APIModel):
    """Query params of the back-office verification queue (IS-2016)."""

    verification_status: DeclarationOpEnfantVerificationStatusEnum | None = Field(
        None, description="Filtre sur le statut de vérification"
    )
    order_direction: Literal["asc", "desc"] = Field(
        "desc", description="Tri sur la date de confirmation (declaredAt)"
    )
    page: int = Field(1, ge=1, description="Numéro de la page")
    page_size: int = Field(10, ge=1, le=100, description="Nombre d'éléments par page")


class DeclarationOpEnfantVerificationResponse(APIModel):
    """One verification request as listed in the back-office (IS-2016).

    The request is the declaration itself: the confirmer and the date are
    ``declared_by`` / ``declared_at``, the children are ``enfants_cibles``.
    A back-office import is listed ``verifie`` from the start: its
    verifier is the importing admin and ``verified_at`` is the import date.
    """

    id: UUID
    op_id: str = Field(..., description="SIREN de l'OP parent")
    op_nom: str | None = None
    source: DeclarationOpEnfantSourceEnum
    declared_by_id: UUID | None = None
    declared_by_email: str | None = None
    declared_by_prenom: str | None = None
    declared_by_nom: str | None = None
    declared_at: datetime = Field(..., description="Date de la confirmation")
    nb_enfants: int = Field(..., description="Nombre d'OP enfants confirmés")
    verification_status: DeclarationOpEnfantVerificationStatusEnum
    verified_by_id: UUID | None = Field(
        None,
        description=(
            "CSM qui a marqué la demande « vérifié » ; pour un import "
            "back-office, l'admin qui a fait l'import"
        ),
    )
    verified_by_email: str | None = None
    verified_at: datetime | None = Field(
        None,
        description=(
            "Date du marquage « vérifié » par le CSM ; pour un import "
            "back-office, date de l'import"
        ),
    )


class DeclarationOpEnfantVerificationCountsResponse(APIModel):
    """Global per-status counts of the verification queue (badge counters).

    ``verifie`` also counts the back-office imports, recorded ``verifie`` by
    the importing admin; ``source`` tells them apart.
    """

    a_verifier: int = Field(..., description="Nombre de demandes à vérifier")
    verifie: int = Field(
        ...,
        description=(
            "Nombre de demandes vérifiées, imports back-office "
            "(`source=import_ipper_hors_plateforme`) inclus : ils sont "
            "enregistrés vérifiés par l'admin importateur"
        ),
    )


class DeclarationOpEnfantVerificationListResponse(
    PaginatedResponse[DeclarationOpEnfantVerificationResponse]
):
    """Paginated verification queue with global per-status counts.

    ``counts`` covers the whole queue (all pages) and ignores the
    ``verification_status`` filter.
    """

    counts: DeclarationOpEnfantVerificationCountsResponse = Field(
        ..., description="Compteurs par statut sur toute la file"
    )


class DeclarationOpEnfantVerificationEnfantResponse(APIModel):
    """A child OP of a verification request, resolved to its name."""

    siren: str
    nom: str | None = Field(
        None,
        description="Nom de la collectivité, null si le SIREN n'est plus référencé",
    )


class DeclarationOpEnfantVerificationDetailResponse(
    DeclarationOpEnfantVerificationResponse
):
    """Detail of one verification request: the children lists with names.

    The back-office import fields (``expediteur``, ``commentaire``,
    ``fichier_nom``) are filled for that import only, null for the other
    sources.
    """

    enfants: list[DeclarationOpEnfantVerificationEnfantResponse] = Field(
        ..., description="OP enfants confirmés (périmètre après l'import)"
    )
    enfants_actuels: list[DeclarationOpEnfantVerificationEnfantResponse] = Field(
        ..., description="Périmètre avant l'import (liste de référence)"
    )
    expediteur: str | None = Field(
        None,
        description=(
            "Import back-office : qui a envoyé le fichier hors plateforme (texte "
            "libre), null pour les autres sources"
        ),
    )
    commentaire: str | None = Field(
        None,
        description=(
            "Import back-office : commentaire libre de l'équipe IPPER, null sinon"
        ),
    )
    fichier_nom: str | None = Field(
        None, description="Import back-office : nom du fichier importé, null sinon"
    )


class DeclarationOpEnfantLigneRetenueResponse(APIModel):
    """A SIREN of the uploaded file that matches a known collectivité."""

    siren: str = Field(..., description="SIREN normalisé (9 chiffres)")
    raison_sociale: str = Field(
        ..., description="Nom de la collectivité (organisme_public.nom)"
    )


class DeclarationOpEnfantLigneIgnoreeResponse(APIModel):
    """A line of the uploaded file that will not be imported, with its reason."""

    valeur: str = Field(
        ...,
        description=(
            "Valeur lue dans le fichier pour `format_incorrect` (espaces internes "
            "conservés), SIREN normalisé pour `introuvable` et `op_parent` (l'OP "
            "lui-même ou l'un de ses organismes parents)"
        ),
    )
    motif: DeclarationOpEnfantMotifEnum


class DeclarationOpEnfantControleFichierResponse(APIModel):
    """Result of the SIREN file check. Nothing is persisted at this step.

    ``lignes_retenues`` keeps the file order of first occurrence; a SIREN present
    several times is retained once and listed in ``doublons``. Ignored lines are
    deduplicated by read value and sorted by their first position in the file.
    """

    nb_lignes_retenues: int
    lignes_retenues: list[DeclarationOpEnfantLigneRetenueResponse]
    nb_lignes_ignorees: int
    lignes_ignorees: list[DeclarationOpEnfantLigneIgnoreeResponse]
    doublons: list[str] = Field(
        ...,
        description="SIREN au format valide présents plusieurs fois dans le fichier",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "nbLignesRetenues": 2,
                "lignesRetenues": [
                    {"siren": "200000158", "raisonSociale": "CA Saumur Val de Loire"},
                    {"siren": "214900015", "raisonSociale": "Commune d'Allonnes"},
                ],
                "nbLignesIgnorees": 2,
                "lignesIgnorees": [
                    {"valeur": "278 375 8", "motif": "format_incorrect"},
                    {"valeur": "576385284", "motif": "introuvable"},
                ],
                "doublons": ["200000158"],
            }
        }
    )


class DeclarationOpEnfantImportHorsPlateformeRequest(APIModel):
    """Form fields of the back-office import of a SIREN file (IS-2005).

    Sent as ``multipart/form-data`` next to the ``file`` part. ``expediteur``
    is free text (the file arrives by email on the support / CSM mailbox, the
    sender does not need an IPPER account) and the optional ``commentaire``
    records the context of the reception, e.g. « reçu sur support@ipper.fr le
    14/10 »; a blank comment is stored as null.
    """

    op_id: Siren9 = Field(
        ...,
        description="SIREN de l'OP parent pour le compte duquel le fichier est importé",
    )
    expediteur: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Expéditeur du fichier (nom et/ou email), texte libre",
    )
    commentaire: str | None = Field(
        None,
        max_length=2000,
        description="Commentaire libre, ex. « envoyé par J. Dupont par email le 14/10 »",
    )

    @field_validator("expediteur")
    @classmethod
    def strip_and_require_text(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("ne peut pas être vide")
        return cleaned

    @field_validator("commentaire")
    @classmethod
    def strip_or_null_comment(cls, v: str | None) -> str | None:
        cleaned = v.strip() if v is not None else ""
        return cleaned or None


class DeclarationOpEnfantImportHorsPlateformeResponse(APIModel):
    """Result of a back-office import: the recorded declaration and the file check.

    ``declaration.enfants_cibles`` holds the retained SIRENs that now form the
    perimeter of the OP; ``controle`` details the ignored lines and duplicates
    so the IPPER team can answer the sender.
    """

    declaration: DeclarationOpEnfantResponse
    controle: DeclarationOpEnfantControleFichierResponse


class DeclarationOpEnfantNotificationAdminsResponse(APIModel):
    """Result of ``POST /declarations-op-enfants/{op_id}/notify-admins``.

    The emails leave through the Procrastinate worker: ``queued`` counts the
    jobs accepted by the queue, NOT the emails sent or delivered by Brevo.
    """

    total: int = Field(description="Administrateurs directs de l'organisme à notifier")
    queued: int = Field(
        description="Notifications mises en file pour le worker (pas un statut d'envoi)"
    )

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"total": 3, "queued": 3}]}
    )
