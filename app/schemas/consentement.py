from datetime import date, datetime
from uuid import UUID

from pydantic import ConfigDict, EmailStr, Field, field_validator

from app.enums.bandeau_consentement_variante import BandeauConsentementVarianteEnum
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.type_op import TypeOpEnum
from app.schemas.base import APIModel, SafeText, Siren9
from app.schemas.grdf_droit_acces import GrdfDroitAccesSummary


#: Holder email format accepted by GRDF ADICT (``courriel_titulaire``): the
#: regular expression published by GRDF, kept as is ("Définition et structure
#: des données échangées B2B" v1.9). A TLD longer than 4 letters is refused by
#: GRDF ("Le format du courriel du titulaire est incorrect."), so it is
#: refused here first.
TITULAIRE_COURRIEL_PATTERN = r"^[A-Za-z0-9._%-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,4}$"
#: Mobile phone format accepted by GRDF ADICT (``numero_telephone_mobile_titulaire``).
TITULAIRE_TELEPHONE_PATTERN = r"^0[6-7]\d{8}$"


class ConsentementTitulaireCreate(APIModel):
    """Contract holder block of a consent, required for GRDF.

    The distributor informs ``courriel`` of every access right declared on
    the holder's meters. The holder picks ``date_fin``: GRDF sets no maximum
    duration, and every access right declared under the consent ends with it.
    The consent starts the day it is granted, so no start date is accepted.
    """

    raison_sociale: SafeText = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Raison sociale du titulaire du contrat (l'organisme public).",
    )
    courriel: str = Field(
        ...,
        max_length=255,
        pattern=TITULAIRE_COURRIEL_PATTERN,
        description="Courriel du titulaire, informé par GRDF de chaque droit d'accès.",
    )
    telephone: str | None = Field(
        default=None,
        pattern=TITULAIRE_TELEPHONE_PATTERN,
        description="Téléphone mobile du titulaire (06 ou 07, 10 chiffres).",
    )
    date_fin: date = Field(
        ...,
        description=(
            "Fin de validité du consentement, choisie par le titulaire "
            "(postérieure à aujourd'hui). Les droits d'accès déclarés prennent "
            "fin à cette date."
        ),
    )
    texte_consentement_version: str = Field(
        ...,
        min_length=1,
        max_length=16,
        description="Version du texte de consentement affiché et accepté.",
    )

    @field_validator(
        "raison_sociale",
        "courriel",
        "texte_consentement_version",
        mode="before",
    )
    @classmethod
    def _strip(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("telephone", mode="before")
    @classmethod
    def _blank_telephone_is_none(cls, value: object) -> object:
        """An empty optional field sent by a form means "not provided"."""
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("date_fin")
    @classmethod
    def _date_fin_in_the_future(cls, value: date) -> date:
        if value <= date.today():
            raise ValueError("'dateFin' doit être postérieure à aujourd'hui.")
        return value


class ConsentementCollecteCreate(APIModel):
    """Body for granting a data collection consent (Enedis or GRDF).

    Mirrors the two checkboxes displayed in the footer of the consent page.
    Both flags must be `true` for the request to be accepted. The
    ``titulaire`` block is required for GRDF; the provider travels in the
    query string, so that rule is enforced by the service (422).
    """

    op_id: str = Field(
        ...,
        description="SIREN of the organisme public granting consent.",
    )
    data_collection_accepted: bool = Field(
        ...,
        description="The user authorizes the collection of Enedis electric consumption data.",
    )
    privacy_notice_acknowledged: bool = Field(
        ...,
        description="The user acknowledges having read the privacy notice.",
    )
    titulaire: ConsentementTitulaireCreate | None = Field(
        default=None,
        description=(
            "Contract holder and validity period. Required when "
            "`provider=grdf`, optional otherwise."
        ),
    )

    @field_validator("data_collection_accepted", "privacy_notice_acknowledged")
    @classmethod
    def _must_be_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError(
                "Les deux cases doivent être cochées pour valider l'autorisation de collecte."
            )
        return value

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219200466",
                    "dataCollectionAccepted": True,
                    "privacyNoticeAcknowledged": True,
                },
                {
                    "opId": "219200466",
                    "dataCollectionAccepted": True,
                    "privacyNoticeAcknowledged": True,
                    "titulaire": {
                        "raisonSociale": "Commune de Vincennes",
                        "courriel": "energie@vincennes.fr",
                        "telephone": "0612345678",
                        "dateFin": "2029-11-12",
                        "texteConsentementVersion": "grdf-v1",
                    },
                },
            ]
        }
    )


class ConsentementRevocationRequest(APIModel):
    """Body for revoking an existing consent (admin action).

    The admin must provide the id of the user who requested the revocation
    (typically retrieved from the support mailbox). That user must belong to
    the consent's organisme public.
    """

    revoke_requested_by_id: UUID = Field(
        ...,
        description=(
            "User id of the person who requested the revocation (support "
            "email). Must belong to the consent's organisme public."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "revokeRequestedById": "c84fd94b-d08f-4c7f-bf9e-874d76ea4501",
                },
            ]
        }
    )


class ConsentementCollecteResponse(APIModel):
    """Read schema for a consent row."""

    id: UUID
    op_id: str
    provider: ConsentementProviderEnum
    status: ConsentementCollecteStatutEnum
    granted_by_id: UUID | None = None
    granted_at: datetime
    revoked_at: datetime | None = None
    revoked_by_id: UUID | None = None
    revoke_requested_by_id: UUID | None = None
    titulaire_raison_sociale: str | None = None
    titulaire_courriel: str | None = None
    titulaire_telephone: str | None = None
    date_debut: date | None = None
    date_fin: date | None = None
    texte_consentement_version: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicConsentementSummary(APIModel):
    """Minimal OP info embedded in admin consent list items."""

    id: str
    nom: str
    type_op: TypeOpEnum

    model_config = ConfigDict(from_attributes=True)


class UserConsentementSummary(APIModel):
    """Minimal user info embedded in admin consent list items."""

    id: UUID
    email: EmailStr

    model_config = ConfigDict(from_attributes=True)


class ConsentementCollecteAdminResponse(APIModel):
    """Enriched consent row for the admin listing endpoint.

    Includes a minimal view of the target OP and of the users involved in the
    consent lifecycle (granted_by, revoked_by, revoke_requested_by), and the
    contract holder with the validity period when the consent carries one
    (GRDF).
    """

    id: UUID
    provider: ConsentementProviderEnum
    status: ConsentementCollecteStatutEnum
    granted_at: datetime
    revoked_at: datetime | None = None
    titulaire_raison_sociale: str | None = None
    titulaire_courriel: str | None = None
    titulaire_telephone: str | None = None
    date_debut: date | None = None
    date_fin: date | None = None
    texte_consentement_version: str | None = None
    created_at: datetime
    updated_at: datetime

    organisme_public: OrganismePublicConsentementSummary
    granted_by: UserConsentementSummary | None = None
    revoked_by: UserConsentementSummary | None = None
    revoke_requested_by: UserConsentementSummary | None = None
    grdf_droits_resume: GrdfDroitAccesSummary | None = Field(
        default=None,
        description=(
            "GRDF access rights of the consent counted by state (GRDF only, "
            "null for Enedis)."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class ConsentementCollecteCreateParams(APIModel):
    """Query params for the consent creation endpoint."""

    provider: ConsentementProviderEnum = Field(
        ...,
        description="Data-collection provider (enedis or grdf).",
    )


class ConsentementCollecteListParams(APIModel):
    """Query params for the admin consent listing endpoint."""

    op_id: str | None = Field(
        default=None,
        description="Optional filter: only return consents of this OP (SIREN).",
    )
    provider: ConsentementProviderEnum | None = Field(
        default=None,
        description="Optional filter: only return consents for this provider.",
    )


class ConsentementCollecteListResponse(APIModel):
    """Wrapper for the admin consent listing endpoint."""

    items: list[ConsentementCollecteAdminResponse]
    total: int


class ConsentementBandeauParams(APIModel):
    """Query params of the consent banner endpoint."""

    op_id: Siren9 = Field(
        ...,
        description="SIREN of the organisme public the banner is displayed for.",
    )


class ConsentementBandeauResponse(APIModel):
    """What the front needs to pick the electricity-consent banner variant.

    Built for the current user and one OP. ``variante`` already applies the
    business rule (consent given > caller can grant > an admin exists > none),
    the other fields let the front build its mailto links.
    """

    consentement_enedis_actif: bool = Field(
        description="Vrai si l'organisme a un consentement Enedis actif : aucun bandeau."
    )
    is_admin: bool = Field(
        description=(
            "Vrai si l'utilisateur courant peut donner le consentement sur cet "
            "organisme (admin direct ou hérité, ou rôle IPPER global)."
        )
    )
    has_admin: bool = Field(
        description="Vrai si au moins un compte actif est administrateur de l'organisme."
    )
    admin_emails: list[str] = Field(
        default_factory=list,
        description=(
            "Emails des administrateurs actifs de l'organisme (hérités inclus), "
            "pour le mailto « Relancer votre administrateur »."
        ),
    )
    variante: BandeauConsentementVarianteEnum = Field(
        description="Variante du bandeau à afficher."
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "consentementEnedisActif": False,
                    "isAdmin": False,
                    "hasAdmin": True,
                    "adminEmails": ["maire@commune.fr"],
                    "variante": "relancer_admin",
                }
            ]
        }
    )
