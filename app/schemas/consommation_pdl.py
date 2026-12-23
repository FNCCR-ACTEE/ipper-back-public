"""Pydantic schemas for ConsommationPDL API.

Provides schemas for creating, updating, and returning monthly consumption
data for network PDLs (electricity, natural gas, RCU/RFU).

A consumption row can hold a manually entered value, an API-retrieved value
(Enedis, GRDF...), or both. Manual input schemas (Create/Replace/Update)
never expose the API fields; those are written by dedicated retrieval jobs.
"""

from datetime import datetime
from uuid import UUID

from pydantic import (
    ConfigDict,
    Field,
    computed_field,
    model_validator,
)

from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.consommation_motif import ConsommationMotifEnum
from app.enums.consommation_source import ConsommationSourceEnum
from app.enums.consommation_statut import ConsommationStatutEnum
from app.enums.periodicite_consommation import PeriodiciteConsommationEnum
from app.enums.saisie_masse import ConsommationCorrectionActionEnum
from app.schemas.ajustement_climatique import AjustementSchema
from app.schemas.base import (
    APIModel,
    SafeTextOptional,
    TwoDecimalsFloat,
    TwoDecimalsFloatOptional,
)
from app.schemas.pdl_agregation import ConsommationAgregationAnnuelleSchema
from app.schemas.pdl_kpi import KPIAnneeCouranteSchema, KPIDernierReleveSchema
from app.schemas.pdl_site import PDLAffecteSiteBase
from app.schemas.saisie_masse import SAISIE_MASSE_MAX_ITEMS


def _validate_motif_precision(
    motif: ConsommationMotifEnum | None,
    motif_precision: str | None,
) -> None:
    """Shared motif/motifPrecision coherence rules (PATCH and arbitrage).

    Raises:
        ValueError: If motif 'autre' lacks a precision, or a precision is
            provided with another motif
    """
    if motif == ConsommationMotifEnum.autre and not (
        motif_precision and motif_precision.strip()
    ):
        raise ValueError("Le motif 'autre' nécessite une précision (motifPrecision)")
    if motif_precision is not None and motif != ConsommationMotifEnum.autre:
        raise ValueError(
            "La précision du motif n'est autorisée que pour le motif 'autre'"
        )


class ConsommationPDLBase(APIModel):
    """Base fields shared between create and response schemas."""

    annee: int = Field(ge=2020, description="Année de la consommation (≥ 2020)")
    mois: int = Field(ge=1, le=12, description="Mois de la consommation (1-12)")


class ConsommationPDLManualInput(ConsommationPDLBase):
    """Manual entry fields (POST/PUT): consumption is required, cost optional."""

    consommation: TwoDecimalsFloat = Field(
        ge=0, description="Consommation (positive ou nulle)"
    )
    cout: TwoDecimalsFloatOptional = Field(
        default=None,
        ge=0,
        description="Coût en euros (optionnel, positif ou nul si renseigné)",
    )


class ConsommationPDLCreate(ConsommationPDLManualInput):
    """Schema for creating a new consumption record (POST).

    API fields (consommationApi, apiProvider...) are not accepted here:
    manual entry never writes them.
    """

    pdl_id: UUID = Field(description="ID du PDL réseau associé")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 1,
                    "consommation": 1234.56,
                    "cout": 185.50,
                }
            ]
        }
    )


class ConsommationPDLReplace(ConsommationPDLManualInput):
    """Schema for full replacement of a consumption record (PUT).

    Full replacement of the manual fields: an omitted cout is cleared to
    NULL. API fields and sourceRetenue are never modified by a PUT.
    """

    pdl_id: UUID = Field(description="ID du PDL réseau associé")

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 1,
                    "consommation": 1500.00,
                    "cout": 225.00,
                }
            ]
        }
    )


class ConsommationPDLUpdate(APIModel):
    """Schema for partial update of a consumption record (PATCH).

    All fields are optional. sourceRetenue lets the user arbitrate a
    manual/API conflict; the API value fields themselves are not writable.
    """

    annee: int | None = Field(
        default=None, ge=2020, description="Année de la consommation (≥ 2020)"
    )
    mois: int | None = Field(
        default=None, ge=1, le=12, description="Mois de la consommation (1-12)"
    )
    consommation: TwoDecimalsFloatOptional = Field(
        default=None, ge=0, description="Consommation (positive ou nulle)"
    )
    cout: TwoDecimalsFloatOptional = Field(
        default=None, ge=0, description="Coût en euros (positif ou nul)"
    )
    source_retenue: ConsommationSourceEnum | None = Field(
        default=None,
        description=(
            "Source retenue en cas de conflit manuel/API "
            "('manuelle' ou 'api'). La source choisie doit avoir une valeur."
        ),
    )
    motif: ConsommationMotifEnum | None = Field(
        default=None,
        description=(
            "Motif de remplacement justifiant la source retenue. "
            "Requis avec sourceRetenue ; 'autre' nécessite motifPrecision."
        ),
    )
    motif_precision: SafeTextOptional = Field(
        default=None,
        description="Précision libre du motif, uniquement quand motif = 'autre'",
    )

    @model_validator(mode="after")
    def validate_motif(self):
        """Validate the motif/motifPrecision/sourceRetenue payload shape.

        The state-dependent rule (a source selection requires a motif) is
        enforced in the service layer, alongside the source coherence check.
        """
        if self.motif is not None and self.source_retenue is None:
            raise ValueError(
                "Le motif accompagne uniquement la sélection d'une source "
                "(sourceRetenue)"
            )
        _validate_motif_precision(self.motif, self.motif_precision)
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "consommation": 1600.50,
                    "cout": 240.75,
                    "sourceRetenue": "manuelle",
                    "motif": "erreur_compteur",
                }
            ]
        }
    )


class ConsommationPDLArbitrageRequest(APIModel):
    """Schema for arbitrating a manual/API conflict (POST .../arbitrage).

    The selected source must hold a value on the record; a motif is always
    required and 'autre' needs a free-text precision. An optional manual
    value can be provided alongside sourceRetenue = 'manuelle' to correct
    the manual entry (or create it on an API-only row) in the same call.
    """

    source_retenue: ConsommationSourceEnum = Field(
        description=(
            "Source retenue pour résoudre le conflit manuel/API "
            "('manuelle' ou 'api'). La source choisie doit avoir une valeur."
        ),
    )
    motif: ConsommationMotifEnum = Field(
        description=(
            "Motif justifiant la source retenue ; 'autre' nécessite motifPrecision."
        ),
    )
    motif_precision: SafeTextOptional = Field(
        default=None,
        description="Précision libre du motif, uniquement quand motif = 'autre'",
    )
    consommation: TwoDecimalsFloatOptional = Field(
        default=None,
        ge=0,
        description=(
            "Nouvelle valeur manuelle, positive ou nulle "
            "(uniquement avec sourceRetenue = 'manuelle')"
        ),
    )

    @model_validator(mode="after")
    def validate_motif(self):
        """Validate the motif/motifPrecision/consommation payload shape."""
        _validate_motif_precision(self.motif, self.motif_precision)
        if (
            self.consommation is not None
            and self.source_retenue != ConsommationSourceEnum.manuelle
        ):
            raise ValueError(
                "La consommation ne peut être fournie qu'avec "
                "sourceRetenue = 'manuelle'"
            )
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sourceRetenue": "api",
                    "motif": "telereleve_selectionne",
                }
            ]
        }
    )


class ConsommationConflitSchema(APIModel):
    """Explicit description of an unresolved manual/API conflict.

    Emitted on ConsommationPDLResponse only while the conflict is
    unresolved, so front-ends need no comparison logic of their own.
    """

    valeur_manuelle: float = Field(description="Valeur saisie manuellement (kWh)")
    valeur_api: float = Field(description="Valeur récupérée via API (kWh)")
    ecart: float = Field(
        description="Écart absolu entre les deux valeurs, arrondi à 2 décimales"
    )


class ConsommationPDLResponse(ConsommationPDLBase):
    """Schema for returning a consumption record in API responses.

    Exposes both the manual value (consommation/cout) and the API-retrieved
    value (consommationApi + traceability fields), the user-selected source
    (sourceRetenue) and a computed statut, with an explicit conflit block
    while an unresolved conflict remains.
    """

    id: UUID = Field(description="Identifiant unique de la consommation")
    pdl_id: UUID = Field(description="ID du PDL réseau associé")
    consommation: float | None = Field(
        default=None, description="Consommation saisie manuellement (kWh)"
    )
    cout: float | None = Field(
        default=None, description="Coût en euros saisi manuellement"
    )
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "Consommation effective de la ligne convertie en kWh d'énergie "
            "finale (annexe I de l'arrêté du 10 avril 2020), arrondie à 2 "
            "décimales ; null sans facteur de conversion"
        ),
    )
    facteur_kwh: float | None = Field(
        default=None,
        description=(
            "Facteur de conversion appliqué pour l'énergie et l'unité du PDL "
            "(1 pour l'électricité, 0,90 pour le gaz réseau facturé en PCS…) ; "
            "null sans facteur"
        ),
    )
    consommation_api: float | None = Field(
        default=None, description="Consommation récupérée via API (kWh)"
    )
    api_provider: ConsentementProviderEnum | None = Field(
        default=None, description="Provider source de la valeur API (enedis, grdf)"
    )
    api_updated_at: datetime | None = Field(
        default=None,
        description=(
            "Date de dernière récupération API — date affichée en détail "
            "d'une valeur télérelevée ('Télérelevé · [date]')"
        ),
    )
    api_nature: str | None = Field(
        default=None, description="Nature de la mesure API (B = réel, E = estimé)"
    )
    source_retenue: ConsommationSourceEnum | None = Field(
        default=None,
        description="Source retenue par l'utilisateur (null = pas de choix)",
    )
    motif: ConsommationMotifEnum | None = Field(
        default=None,
        description="Motif de remplacement justifiant la source retenue",
    )
    motif_precision: str | None = Field(
        default=None,
        description="Précision libre du motif (motif = 'autre')",
    )
    saisie_user_id: UUID | None = Field(
        default=None,
        description="Utilisateur ayant saisi/corrigé la valeur manuelle",
    )
    saisie_user_name: str | None = Field(
        default=None,
        description="Nom dénormalisé de l'utilisateur de la saisie manuelle",
    )
    saisie_at: datetime | None = Field(
        default=None,
        description="Date de la dernière saisie/correction manuelle",
    )
    selection_user_id: UUID | None = Field(
        default=None,
        description="Utilisateur ayant sélectionné la source retenue",
    )
    selection_user_name: str | None = Field(
        default=None,
        description="Nom dénormalisé de l'utilisateur de la sélection",
    )
    selection_at: datetime | None = Field(
        default=None,
        description="Date de la sélection de la source",
    )
    periodicite: PeriodiciteConsommationEnum = Field(
        default=PeriodiciteConsommationEnum.mensuelle,
        description=(
            "Période couverte par la ligne : 'mensuelle', ou 'annuelle' pour un "
            "total importé d'OPERAT stocké sur mois = 1"
        ),
    )
    consommation_ajustee: float | None = Field(
        default=None,
        description=(
            "Consommation finale × facteur d'ajustement climatique du site du "
            "PDL (null sans facteur)"
        ),
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "quantiteKwh × facteur d'ajustement climatique : conversion puis "
            "ajustement, null sans l'un des deux facteurs"
        ),
    )
    ajustement: AjustementSchema | None = Field(
        default=None,
        description="Facteur appliqué et flags de la station, ou raison de l'absence",
    )
    created_at: datetime = Field(description="Date de création")
    updated_at: datetime = Field(description="Date de dernière modification")

    @property
    def has_conflict(self) -> bool:
        """A row is in conflict when both values exist, differ (rounded to
        2 decimals) and the user has not selected a source yet."""
        return (
            self.consommation is not None
            and self.consommation_api is not None
            and round(self.consommation, 2) != round(self.consommation_api, 2)
            and self.source_retenue is None
        )

    # Mirrored in app.services.consommation_pdl.compute_consommation_statut:
    # keep both in sync (a unit test locks the parity).
    @computed_field(
        description=(
            "Statut calculé de la ligne, pilotant le tag Source affiché : "
            "'conflit' (conflit non arbitré ; "
            "détail via le bloc conflit et saisieUserName), "
            "'correction_manuelle' (source manuelle retenue face à une "
            "valeur API ; détail via selectionUserName/selectionAt/motif), "
            "'manuelle' (valeur saisie ; détail via saisieUserName/saisieAt/"
            "motif) ou 'api' (valeur télérelevée ; détail via apiUpdatedAt)"
        )
    )
    @property
    def statut(self) -> ConsommationStatutEnum:
        """Derived row status: unresolved conflict, or the effective
        source (selected one, manual-first fallback otherwise). A manual
        value selected over an existing API value is a
        'correction_manuelle'. A manual value equal to the API value with
        no arbitration stays a plain 'manuelle' row. A row always holds at
        least one value (DB constraint), so there is no "pending" status."""
        if self.has_conflict:
            return ConsommationStatutEnum.conflit
        if self.source_retenue == ConsommationSourceEnum.api or (
            self.source_retenue is None and self.consommation is None
        ):
            return ConsommationStatutEnum.api
        if (
            self.source_retenue == ConsommationSourceEnum.manuelle
            and self.consommation_api is not None
        ):
            return ConsommationStatutEnum.correction_manuelle
        return ConsommationStatutEnum.manuelle

    @computed_field(
        description=(
            "Bloc conflit explicite (valeurs en présence et écart), non nul "
            "uniquement quand statut = 'conflit' ; à résoudre via "
            "POST /consommations-pdl/{id}/arbitrage"
        )
    )
    @property
    def conflit(self) -> ConsommationConflitSchema | None:
        """Explicit conflict block sparing front-ends any comparison logic."""
        if not self.has_conflict:
            return None
        return ConsommationConflitSchema(
            valeur_manuelle=self.consommation,
            valeur_api=self.consommation_api,
            ecart=round(abs(self.consommation - self.consommation_api), 2),
        )

    @computed_field(
        description=(
            "Valeur finale retenue pour le mois, après résolution du "
            "conflit manuel/API : la source sélectionnée si le conflit est "
            "arbitré, sinon la valeur manuelle si elle existe, puis la "
            "valeur API. Null si aucune valeur n'est renseignée."
        )
    )
    @property
    def consommation_finale(self) -> float | None:
        """Resolved monthly value used by KPIs and annual aggregations.

        Priority rule: the user-selected source wins; without a selection,
        the manually entered value takes precedence over the API value.
        """
        if self.source_retenue == ConsommationSourceEnum.api:
            return self.consommation_api
        if self.source_retenue == ConsommationSourceEnum.manuelle:
            return self.consommation
        if self.consommation is not None:
            return self.consommation
        return self.consommation_api

    model_config = ConfigDict(
        from_attributes=True,
        json_schema_extra={
            "examples": [
                {
                    "id": "123e4567-e89b-12d3-a456-426614174000",
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "annee": 2025,
                    "mois": 1,
                    "consommation": 1234.56,
                    "cout": 185.50,
                    "consommationApi": 1240.0,
                    "apiProvider": "enedis",
                    "apiUpdatedAt": "2025-02-01T04:00:00Z",
                    "apiNature": "B",
                    "sourceRetenue": None,
                    "motif": None,
                    "motifPrecision": None,
                    "saisieUserId": "9f8e4567-e89b-12d3-a456-426614174111",
                    "saisieUserName": "A. Kostanov",
                    "saisieAt": "2025-01-15T10:30:00Z",
                    "selectionUserId": None,
                    "selectionUserName": None,
                    "selectionAt": None,
                    "statut": "conflit",
                    "consommationFinale": 1234.56,
                    "conflit": {
                        "valeurManuelle": 1234.56,
                        "valeurApi": 1240.0,
                        "ecart": 5.44,
                    },
                    "createdAt": "2025-01-15T10:30:00Z",
                    "updatedAt": "2025-01-15T10:30:00Z",
                }
            ]
        },
    )


class ConsommationPDLCorrectionRequest(ConsommationPDLManualInput):
    """Correction of one month of a network PDL, whatever the state of the row.

    The service picks the action (creation, update or arbitration). The motif
    is only required when the month holds a telemetered value with no retained
    source, the one case where the manual value must be retained explicitly.
    """

    pdl_id: UUID = Field(description="ID du PDL réseau")
    motif: ConsommationMotifEnum | None = Field(
        default=None,
        description=(
            "Motif de remplacement, requis seulement si le mois porte une valeur "
            "télérelevée non arbitrée ; 'autre' nécessite motifPrecision"
        ),
    )
    motif_precision: SafeTextOptional = Field(
        default=None,
        description="Précision libre du motif, uniquement quand motif = 'autre'",
    )

    @model_validator(mode="after")
    def validate_motif(self):
        """Validate the motif/motifPrecision pair."""
        _validate_motif_precision(self.motif, self.motif_precision)
        return self


class ConsommationPDLCorrectionResponse(ConsommationPDLResponse):
    """The corrected row, with what the correction did to it."""

    action: ConsommationCorrectionActionEnum = Field(
        description=(
            "'creee' (aucune ligne n'existait), 'corrigee' (valeur manuelle mise "
            "à jour) ou 'arbitree' (valeur manuelle retenue face au télérelevé)"
        )
    )


class ConsommationsPDLSaisieMasseRequest(APIModel):
    """Bulk entry of the monthly consumptions of one network PDL."""

    pdl_id: UUID = Field(description="ID du PDL réseau")
    items: list[ConsommationPDLManualInput] = Field(
        min_length=1,
        max_length=SAISIE_MASSE_MAX_ITEMS,
        description="Mois à saisir (annee, mois, consommation, cout optionnel)",
    )
    confirmer: bool = Field(
        default=False,
        description=(
            "Faux : simulation, rien n'est écrit. Vrai : crée les mois 'a_creer' "
            "en une transaction, refusé si un mois est invalide"
        ),
    )


class ConsommationPDLListParams(APIModel):
    """Query parameters for listing consumption records."""

    pdl_id: UUID = Field(description="ID du PDL pour filtrer les consommations")
    annee: int | None = Field(
        default=None,
        ge=2020,
        description="Filtre sur l'année de consommation",
    )
    mois: int | None = Field(
        default=None,
        ge=1,
        le=12,
        description="Filtre sur le mois de consommation (nécessite annee)",
    )
    page: int = Field(default=1, ge=1, description="Numéro de page")
    page_size: int = Field(
        default=50,
        ge=1,
        le=100,
        description="Nombre d'éléments par page (défaut: 50)",
    )

    @model_validator(mode="after")
    def validate_mois_requires_annee(self):
        """Ensure mois is only used together with annee."""
        if self.mois is not None and self.annee is None:
            raise ValueError("Le filtre mois nécessite le filtre annee")
        return self


class BulkDeleteConsommationPDLParams(APIModel):
    """Query parameters for bulk deleting consumption records."""

    pdl_id: UUID = Field(description="ID du PDL dont supprimer les consommations")


class ConsommationMensuelleProrateeSchema(APIModel):
    """One stored month of a PDL, prorated by its allocation rate to the site."""

    annee: int = Field(description="Année de la consommation")
    mois: int = Field(ge=1, le=12, description="Mois de la consommation (1-12)")
    quantite: float = Field(
        description=(
            "Consommation finale du mois × taux d'affectation au site / 100, "
            "arrondie à 2 décimales (dans l'unité du PDL)"
        )
    )
    quantite_kwh: float | None = Field(
        default=None,
        description=(
            "quantite convertie en kWh d'énergie finale (annexe I de l'arrêté du "
            "10 avril 2020), même proratisation, arrondie une fois à 2 décimales ; "
            "null sans facteur de conversion"
        ),
    )
    statut: ConsommationStatutEnum = Field(
        description=(
            "Statut calculé de la ligne source ('conflit', 'manuelle', "
            "'correction_manuelle' ou 'api'), identique à celui de "
            "GET /consommations-pdl"
        )
    )
    periodicite: PeriodiciteConsommationEnum = Field(
        default=PeriodiciteConsommationEnum.mensuelle,
        description="Période couverte par la ligne : le mois, ou l'année entière (total importé)",
    )
    consommation_ajustee: float | None = Field(
        default=None,
        description="quantite × facteur d'ajustement climatique du site (null sans facteur)",
    )
    quantite_kwh_ajustee: float | None = Field(
        default=None,
        description=(
            "quantiteKwh × facteur d'ajustement climatique : conversion puis "
            "ajustement, null sans l'un des deux facteurs"
        ),
    )
    ajustement: AjustementSchema | None = Field(
        default=None,
        description="Facteur appliqué et flags de la station, ou raison de l'absence",
    )


class PDLConsommationsMensuellesResponse(PDLAffecteSiteBase):
    """A network PDL attached to a site with its prorated monthly consumptions."""

    consommations: list[ConsommationMensuelleProrateeSchema] = Field(
        default_factory=list,
        description=(
            "Mois stockés, triés par année puis mois croissants, déjà proratisés"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "unit": "kwh",
                    "tauxAffectation": 70.0,
                    "consommations": [
                        {
                            "annee": 2025,
                            "mois": 1,
                            "quantite": 864.19,
                            "quantiteKwh": 864.19,
                            "statut": "manuelle",
                        },
                        {
                            "annee": 2025,
                            "mois": 2,
                            "quantite": 910.0,
                            "quantiteKwh": 910.0,
                            "statut": "api",
                        },
                    ],
                }
            ]
        }
    )


class PDLAgregationsAnnuellesResponse(PDLAffecteSiteBase):
    """A network PDL attached to a site with its prorated annual aggregations.

    ``agregations`` reuses the PDL-level annual schema: ``quantite`` is the
    year's resolved total multiplied by the allocation rate, while ``statut``,
    ``moisManquants`` and ``moisEnConflit`` describe the PDL itself and do
    not depend on the rate.
    """

    agregations: list[ConsommationAgregationAnnuelleSchema] = Field(
        default_factory=list,
        description=(
            "Années de 2021 (ou de la première année stockée) à l'année "
            "courante, triées croissantes, quantités déjà proratisées"
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "pdlId": "550e8400-e29b-41d4-a716-446655440000",
                    "pdlIdentifier": "12345678901234",
                    "typeEnergie": "electricite",
                    "unit": "kwh",
                    "tauxAffectation": 70.0,
                    "agregations": [
                        {
                            "annee": 2025,
                            "quantite": 10164.25,
                            "quantiteKwh": 10164.25,
                            "statut": "renseignee",
                            "moisManquants": [],
                            "moisEnConflit": [],
                        },
                        {
                            "annee": 2026,
                            "quantite": 3661.35,
                            "quantiteKwh": 3661.35,
                            "statut": "donnee_manquante",
                            "moisManquants": [6, 7, 8, 9, 10, 11, 12],
                            "moisEnConflit": [3],
                        },
                    ],
                }
            ]
        }
    )


class KPIConflitMoisSchema(APIModel):
    """A month holding an unresolved manual/API conflict."""

    annee: int = Field(description="Année du mois en conflit")
    mois: int = Field(description="Mois en conflit (1-12)")
    libelle: str = Field(description="Libellé mois/année (ex: 'mai 2025')")


class KPIConflitsSchema(APIModel):
    """Unresolved conflicts to handle on a PDL (all years)."""

    nombre: int = Field(default=0, description="Nombre de conflits non arbitrés")
    mois: list[KPIConflitMoisSchema] = Field(
        default_factory=list,
        description="Mois en conflit, du plus ancien au plus récent",
    )


class KPICouvertureMoisSchema(APIModel):
    """Monthly coverage breakdown for the reference year."""

    mois_couverts: int = Field(
        default=0, description="Mois de l'année de référence ayant au moins une valeur"
    )
    mois_total: int = Field(default=12, description="Nombre de mois total (12)")
    saisies_manuelles: int = Field(
        default=0, description="Mois ayant une valeur saisie manuellement"
    )


class ConsommationPDLKPIResponse(APIModel):
    """Consumption KPIs for a PDL.

    anneeCourante and dernierReleve are null when the PDL has no consumption
    value at all; conflits and couvertureMois are always present.
    """

    annee_courante: KPIAnneeCouranteSchema | None = Field(
        default=None,
        description="Totaux de la période courante (quantité, coût, unité, couverture)",
    )
    dernier_releve: KPIDernierReleveSchema | None = Field(
        default=None,
        description="Dernière entrée saisie sur le PDL",
    )
    conflits: KPIConflitsSchema = Field(
        default_factory=KPIConflitsSchema,
        description="Conflits manuel/API non arbitrés (toutes années)",
    )
    couverture_mois: KPICouvertureMoisSchema = Field(
        default_factory=KPICouvertureMoisSchema,
        description="Couverture mensuelle de l'année de référence",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "anneeCourante": {
                        "quantite": 5230.5,
                        "cout": 812.40,
                        "unite": "kwh",
                        "couverture": {"du": "2026-01-01", "au": "2026-05-31"},
                    },
                    "dernierReleve": {
                        "annee": 2026,
                        "mois": 5,
                        "quantite": 1100.0,
                        "cout": 165.0,
                        "libelle": "mai 2026",
                        "unite": "kwh",
                    },
                    "conflits": {
                        "nombre": 2,
                        "mois": [
                            {"annee": 2025, "mois": 5, "libelle": "mai 2025"},
                            {"annee": 2026, "mois": 6, "libelle": "juin 2026"},
                        ],
                    },
                    "couvertureMois": {
                        "moisCouverts": 9,
                        "moisTotal": 12,
                        "saisiesManuelles": 2,
                    },
                }
            ]
        }
    )
