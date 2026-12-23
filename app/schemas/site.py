from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    ValidationInfo,
    field_validator,
)

from app.core.constants import SITE_BATCH_DELETE_MAX_SITES
from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.site_batch_delete_statut import SiteBatchDeleteStatutEnum
from app.enums.statut_normale import StatutNormaleEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.ressources.string import BATIMENTS_NON_NULL, NOM_NON_NULL, PARCELLES_NON_NULL
from app.schemas.adresse import (
    AdresseCreate,
    AdresseImportResponse,
    AdresseManuelleOptional,
    AdresseResponse,
    reject_ban_and_manual_adresse,
)
from app.schemas.base import APIModel, SafeText, SafeTextOptional, none_forbidden
from app.schemas.batiment import (
    BatimentCreate,
    BatimentPdlBasculeResponse,
    BatimentPdlDissociationResponse,
    BatimentResponse,
    BatimentSimpleResponse,
    BatimentUpdate,
)
from app.schemas.geojson import MultiPolygon


class SitePDLSchema(APIModel):
    id: UUID
    pdl_identifier: str

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "9b2504e0-4f89-11d3-9a0c-0305e82c3302",
                    "pdlIdentifier": "12345678901234",
                }
            ]
        }
    )


class SiteParcelleResponse(APIModel):
    reference_cadastrale: str = Field(
        ..., description="Reference cadastrale de la parcelle"
    )


class SiteBase(APIModel):
    """Shared site fields, without ``emprise`` (geometry) nor ``pdls``.

    - ``SiteResponse`` adds ``emprise`` + ``pdls`` (full response).
    - ``SiteSimpleResponse`` adds ``pdls`` but omits ``emprise`` (deferred at the
      DB layer, never read).
    """

    id: UUID = Field(..., description="ID du site")
    op_id: str = Field(..., description="SIREN de l'OP auquel appartient le site")
    nom: str = Field(..., description="Nom du site")
    est_verifie: bool = Field(..., description="True si le site est vérifié")
    est_incomplet: bool = Field(
        ...,
        description="True si le site ou ses batiments ont des donnees manquantes pour la verification",
    )
    surface_totale: float | None = Field(
        default=None,
        ge=0.0,
        description=(
            "Surface totale du site (m²). Somme des surfaces plancher des "
            "bâtiments dont la surface est renseignée ; si aucun bâtiment n'a "
            "de surface, utilise la surface plancher de fallback du site "
            "(champ interne setté en base). 0 si aucun bâtiment et pas de "
            "fallback. NULL si des bâtiments existent mais aucune surface "
            "connue et pas de fallback."
        ),
    )
    surfaces_manquantes: int | None = Field(
        default=None,
        ge=0,
        description="Nombre de bâtiments dont la surface plancher n'est pas définie. NULL si le site ne contient aucun bâtiment.",
    )
    niveau_hpe: str | None = Field(
        default=None,
        description="Statut HPE agrégé du site (le plus bloquant parmi les bâtiments). NULL si aucun bâtiment.",
    )
    usage_principal: UsageBatimentEnum | None = Field(
        default=None, description="Usage principal"
    )
    adresse_principale: AdresseResponse | None = Field(
        default=None, description="Adresse principale du site"
    )

    adresse_manuelle: str | None = Field(
        default=None,
        description=(
            "Adresse saisie librement par l'utilisateur (non normalisée BAN). "
            "Exclusive de adressePrincipale"
        ),
    )

    adresse_import: AdresseImportResponse | None = Field(
        default=None,
        description="Adresse principale du site (importée)",
    )
    parcelles_import: str | None = Field(
        default=None, description="Références cadastrales des parcelles (importées)"
    )

    est_non_localise: bool = Field(
        ...,
        description=(
            "True si le site n'est pas localisé, c'est-à-dire s'il n'a aucune "
            "parcelle cadastrale (l'adresse n'intervient pas)"
        ),
    )
    motif_ajustement: AjustementAbsenceEnum | None = Field(
        default=None,
        description=(
            "Motif d'absence d'ajustement climatique du site (site_non_localise, "
            "site_sans_station, usage_non_renseigne, usage_sans_categorie, "
            "normale_insuffisante, site_sans_surface_chauffee) ; null quand le site "
            "est ajusté ou n'a rien à corriger. Dans la liste : valeur au dernier "
            "recalcul, null tant qu'aucun n'a tourné. Dans le détail : même valeur "
            "que ajustementClimatique.motifAbsence, calculée sur le site chargé, "
            "recalcul_en_cours quand un recalcul attend"
        ),
    )

    parcelles: list[SiteParcelleResponse] = Field(
        default_factory=list, validation_alias="site_parcelles"
    )


class SiteResponse(SiteBase):
    """Full site response, including the ``emprise`` geometry (GeoJSON) and PDLs."""

    emprise: MultiPolygon | None = Field(
        default=None, description="Emprise au sol du site"
    )
    pdls: list[SitePDLSchema] = Field(
        default_factory=list, description="PDLs associés au site"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
                    "opId": "219400801",
                    "nom": "Site Inventaire A",
                    "estVerifie": True,
                    "estIncomplet": False,
                    "surfaceTotale": 5000,
                    "surfacesManquantes": 0,
                    "niveauHpe": "non_renseigne",
                    "usagePrincipal": "ecole",
                    "adressePrincipale": AdresseResponse.model_config[
                        "json_schema_extra"
                    ]["examples"][0],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-0.570280, 44.840770],
                                    [-0.570266, 44.840786],
                                    [-0.570216, 44.840840],
                                    [-0.570280, 44.840770],
                                ]
                            ]
                        ],
                    },
                    "pdls": [
                        {
                            "id": "9b2504e0-4f89-11d3-9a0c-0305e82c3302",
                            "pdlIdentifier": "12345678901234",
                        }
                    ],
                }
            ]
        }
    )


class SiteSimpleResponse(SiteBase):
    """Site response with PDLs but without ``emprise``.

    Used by ``GET /sites?includeEmprises=false``: the geometry column is deferred
    at the DB layer, so ``emprise`` must be absent here to avoid a lazy load of the
    unloaded attribute during ORM validation.
    """

    pdls: list[SitePDLSchema] = Field(
        default_factory=list, description="PDLs associés au site"
    )


class SiteSimpleWithBatimentsResponse(SiteSimpleResponse):
    """Site schema with preloaded batiments data, without emprises."""

    batiments: list[BatimentSimpleResponse] = Field(
        default_factory=list, description="Batiments situés sur le site"
    )


class AjustementClimatiqueSiteSchema(APIModel):
    """State of the climatic adjustment of a site, next to its own data."""

    station_meteo_id: str | None = Field(
        default=None, description="Numéro Météo-France de la station du site"
    )
    station_nom: str | None = Field(
        default=None, description="Nom de la station (annexe III)"
    )
    statut_normale: StatutNormaleEnum | None = Field(
        default=None, description="Fiabilité de la normale 2001-2020 de la station"
    )
    est_station_remplacee: bool | None = Field(
        default=None,
        description=(
            "La station de l'annexe est fermée, les réels viennent d'une station "
            "de repli"
        ),
    )
    motif_absence: AjustementAbsenceEnum | None = Field(
        default=None,
        description=(
            "Pourquoi le site n'a pas de facteur climatique, au dernier recalcul "
            "(site_non_localise, site_sans_station, usage_non_renseigne, "
            "usage_sans_categorie, normale_insuffisante, site_sans_surface_chauffee) ; "
            "`recalcul_en_cours` quand un recalcul attend et que le motif peut être "
            "périmé ; null quand le site est ajusté ou n'a rien à corriger"
        ),
    )
    est_approximatif: bool = Field(
        default=False,
        description=(
            "Part chauffée estimée faute de surface déclarée (bâtiment sans surface "
            "plancher, ou avec surface plancher sans surface chauffée déclarée) ; "
            "false dès qu'il y a un motif"
        ),
    )
    recalcul_en_cours: bool = Field(
        description=(
            "Un recalcul climatique du site (station, facteurs) est en attente ou "
            "en cours : les blocs `ajustement` de ses consommations peuvent être "
            "périmés, relire après son passage"
        )
    )


class SiteDetailedResponse(SiteResponse):
    """Site schema with preloaded batiments data"""

    batiments: list[BatimentResponse] = Field(
        default_factory=list, description="Batiments situés sur le site"
    )
    ajustement_climatique: AjustementClimatiqueSiteSchema | None = Field(
        default=None,
        description="État de l'ajustement climatique du site (toujours renseigné sur GET /sites/{id})",
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": "3f2504e0-4f89-11d3-9a0c-0305e82c3301",
                    "opId": "219400801",
                    "nom": "Site Inventaire A",
                    "estVerifie": True,
                    "estIncomplet": False,
                    "surfaceTotale": 5000,
                    "surfacesManquantes": 0,
                    "niveauHpe": "non_renseigne",
                    "usagePrincipal": "ecole",
                    "adressePrincipale": AdresseResponse.model_config[
                        "json_schema_extra"
                    ]["examples"][0],
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [-0.570280, 44.840770],
                                    [-0.570266, 44.840786],
                                    [-0.570216, 44.840840],
                                    [-0.570280, 44.840770],
                                ]
                            ]
                        ],
                    },
                    "pdls": [
                        {
                            "id": "9b2504e0-4f89-11d3-9a0c-0305e82c3302",
                            "pdlIdentifier": "12345678901234",
                        }
                    ],
                    "batiments": BatimentResponse.model_config["json_schema_extra"][
                        "examples"
                    ],
                }
            ]
        }
    )


# Subclasses are listed before their parents so Pydantic's Union resolution
# always matches the most specific schema (batiment-bearing variants first).
SiteListResponseUnion = (
    SiteDetailedResponse
    | SiteSimpleWithBatimentsResponse
    | SiteResponse
    | SiteSimpleResponse
)
"""Item schema of ``GET /sites`` (internal and partner APIs).

Mirrors the ``withBatiments`` / ``includeEmprises`` toggles: the
batiment-bearing variants come first, then the emprise-bearing ones.
"""


class SiteCreateBase(APIModel):
    """Fields of a site at creation and their rules, shared by the API
    (``SiteCreate``) and the MCP (``SiteMcpCreate``), which each declare their
    own ``batiments`` list. The site ``emprise`` is never an input: it is
    derived server-side from the ``parcelles`` references.
    """

    op_id: str = Field(..., description="SIREN de l'organisme public")
    nom: SafeText = Field(..., description="Nom du site")
    usage_principal: UsageBatimentEnum = Field(
        ..., description="Usage principal du site"
    )
    adresse_principale: str | None = Field(
        default=None,
        description="Adresse principale (optionnelle) : cle_interop_ban",
        validation_alias="adressePrincipale",
    )
    # Declared after adresse_principale on purpose: the single-address-type
    # validator reads it from the values already validated (info.data).
    adresse_manuelle: AdresseManuelleOptional = Field(
        default=None,
        description=(
            "Adresse saisie librement (non normalisée BAN), quand aucune adresse "
            "BAN ne convient. Exclusive de adressePrincipale : l'enregistrer "
            "vide l'adresse BAN, et inversement"
        ),
    )
    parcelles: list[str] = Field(
        ...,
        min_length=1,
        description=(
            "Liste des références cadastrales des parcelles du site. "
            "L'emprise du site est calculée automatiquement à partir de ces "
            "parcelles (union géométrique)."
        ),
    )

    @field_validator("adresse_manuelle")
    @classmethod
    def validate_single_adresse_type(cls, value, info: ValidationInfo):
        """Reject a BAN address and a manual address sent together."""
        return reject_ban_and_manual_adresse(value, info)


class SiteCreate(SiteCreateBase):
    """Creation of a site with its buildings through the API."""

    est_verifie: bool = Field(default=False, description="True si le site est vérifié")
    adresse_principale: str | AdresseCreate | None = Field(
        default=None,
        description=(
            "Adresse principale (optionnelle): soit cle_interop_ban (string), "
            "soit objet adresse complet"
        ),
        validation_alias="adressePrincipale",
    )
    batiments: list[BatimentCreate] = Field(
        default_factory=list, description="Liste des bâtiments à créer sur le site"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "opId": "219400801",
                    "nom": "Nouveau Site",
                    "estVerifie": False,
                    "usagePrincipal": "ecole",
                    "adressePrincipale": "92040_0000_9999",
                    "parcelles": ["920400000AB0123", "920400000AB0124"],
                    "batiments": [
                        {
                            "nom": "Bâtiment A",
                            "usagePrincipal": "ecole",
                            "anneeConstruction": 1980,
                            "sirenProprietaire": "123456789",
                            "sirenOccupant": "123456789",
                            "estOccupationTotale": True,
                            "surfacePlancher": 500.0,
                            "estChauffeRefroidi": True,
                            "adressePrincipale": "92040_0000_9999",
                            "rnbs": ["RNB001", "RNB002"],
                            "hpe": {
                                "niveauHpe": "atteint",
                                "dateAtteinteHpe": "2016-12-30",
                            },
                        }
                    ],
                },
                {
                    "opId": "219400801",
                    "nom": "Site avec adresse manuelle",
                    "usagePrincipal": "administratif",
                    "adresseManuelle": "Lieu-dit Les Granges, 92040 Issy",
                    "parcelles": ["920400000AB0123"],
                    "batiments": [],
                },
                {
                    "opId": "219400801",
                    "nom": "Site sans adresse",
                    "usagePrincipal": "administratif",
                    "parcelles": ["920400000AB0123"],
                    "batiments": [],
                },
            ]
        }
    )


class SiteBatimentCreateItem(BatimentCreate):
    """Batiment to create on the site (no ``id``): same rules as ``BatimentCreate``."""


class SiteBatimentUpdateItem(BatimentUpdate):
    """Existing batiment of the site, partially updated: same rules as
    ``BatimentUpdate`` (emprise and rnbs together, nom never null...)."""

    id: UUID = Field(
        ..., description="ID du bâtiment existant (doit appartenir au site)"
    )


def _batiment_item_tag(value: Any) -> str:
    """Route a ``batiments`` item on the presence of ``id``: update vs create."""
    raw_id = value.get("id") if isinstance(value, dict) else getattr(value, "id", None)
    return "update" if raw_id is not None else "create"


SiteBatimentReconfigurationItem = Annotated[
    Annotated[SiteBatimentCreateItem, Tag("create")]
    | Annotated[SiteBatimentUpdateItem, Tag("update")],
    Discriminator(_batiment_item_tag),
]
"""One item of the target batiments list of ``PATCH /sites/{id}``."""


class SiteUpdateBase(APIModel):
    """Editable fields of a site and their rules, shared by the API
    (``SiteUpdate``, which adds the ``batiments`` target list) and the MCP
    (``SiteMcpUpdate``). Omitted field = unchanged, an explicit ``null`` is
    refused on the fields a site cannot lose."""

    nom: Annotated[SafeTextOptional, none_forbidden(NOM_NON_NULL)] = Field(
        default=None, description="Nom du site"
    )
    usage_principal: UsageBatimentEnum | None = Field(
        default=None, description="Usage principal"
    )
    adresse_principale: str | None = Field(
        default=None,
        description="Adresse principale: cle_interop_ban (string)",
        validation_alias="adressePrincipale",
    )
    # Declared after adresse_principale on purpose: the single-address-type
    # validator reads it from the values already validated (info.data).
    adresse_manuelle: AdresseManuelleOptional = Field(
        default=None,
        description=(
            "Adresse saisie librement (non normalisée BAN), quand aucune adresse "
            "BAN ne convient. Exclusive de adressePrincipale : l'enregistrer "
            "vide l'adresse BAN, et inversement"
        ),
    )
    parcelles: Annotated[list[str] | None, none_forbidden(PARCELLES_NON_NULL)] = Field(
        default=None,
        min_length=1,
        description=(
            "Liste des références cadastrales des parcelles du site. "
            "L'emprise du site est recalculée automatiquement à partir de ces "
            "parcelles. Champ omis = parcelles "
            "inchangées ; null explicite refusé (un site doit toujours avoir "
            "au moins une parcelle)."
        ),
    )

    @field_validator("adresse_manuelle")
    @classmethod
    def validate_single_adresse_type(cls, value, info: ValidationInfo):
        """Reject a BAN address and a manual address sent together."""
        return reject_ban_and_manual_adresse(value, info)


class SiteUpdate(SiteUpdateBase):
    """Partial update of a site through the API: the editable fields plus the
    ``batiments`` target list (reconfiguration of the site's buildings)."""

    batiments: Annotated[
        list[SiteBatimentReconfigurationItem] | None,
        none_forbidden(BATIMENTS_NON_NULL),
    ] = Field(
        default=None,
        description=(
            "Liste cible complète des bâtiments du site. Item avec `id` = "
            "bâtiment existant mis à jour partiellement ; item sans `id` = "
            "bâtiment créé ; bâtiment du site absent de la liste = supprimé "
            "(ses PDL sont dissociés, jamais supprimés). Champ omis = "
            "bâtiments inchangés ; `[]` = suppression de tous les bâtiments ; "
            "null explicite refusé."
        ),
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "nom": "Site Inventaire A",
                    "usagePrincipal": "ecole",
                    "adressePrincipale": "92040_0000_9999",
                },
                {
                    "parcelles": ["920400000AB0123", "920400000AB0124"],
                    "batiments": [
                        {
                            "id": "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                            "nom": "Bâtiment A rénové",
                            "surfacePlancher": 520.0,
                        },
                        {
                            "nom": "Bâtiment C",
                            "usagePrincipal": "ecole",
                            "rnbs": ["RNB009"],
                            "emprise": {
                                "type": "MultiPolygon",
                                "coordinates": [
                                    [
                                        [
                                            [-0.570280, 44.840770],
                                            [-0.570266, 44.840786],
                                            [-0.570216, 44.840840],
                                            [-0.570280, 44.840770],
                                        ]
                                    ]
                                ],
                            },
                        },
                    ],
                },
            ]
        }
    )


class SiteBatimentSupprimeResponse(BatimentPdlDissociationResponse):
    """Batiment removed by the reconfiguration and the effect on its PDLs."""

    id: UUID
    nom: str


class SiteBatimentsReconfigurationResponse(APIModel):
    """Outcome of the ``batiments`` target list of ``PATCH /sites/{id}``."""

    batiments_crees: list[UUID] = Field(description="IDs des bâtiments créés")
    batiments_modifies: list[UUID] = Field(
        description="IDs des bâtiments existants ayant au moins un changement effectif"
    )
    batiments_supprimes: list[SiteBatimentSupprimeResponse] = Field(
        description="Bâtiments retirés, avec le sort de leurs PDL (jamais supprimés)"
    )


class SiteUpdateResponse(SiteResponse):
    """Updated site plus the outcome of the batiments reconfiguration.

    ``batimentsReconfiguration`` is null when the ``batiments`` field was
    omitted from the request (same precedent as ``SiteVerifierResponse``).
    """

    batiments_reconfiguration: SiteBatimentsReconfigurationResponse | None = Field(
        default=None,
        description="Bilan de la liste cible `batiments` (null si le champ était omis)",
    )
    ajustement_climatique: AjustementClimatiqueSiteSchema | None = Field(
        default=None,
        description=(
            "État de l'ajustement climatique du site : `recalculEnCours` est vrai "
            "juste après la modification, le recalcul part quelques secondes plus tard"
        ),
    )


class SiteListParams(APIModel):
    """Query parameters for site list endpoint"""

    op_id: str = Field(..., description="Filter by organisme public SIREN")
    include_emprises: bool = Field(
        default=True,
        description=(
            "Include site emprises (GeoJSON), and the embedded batiments ones "
            "when ``withBatiments=true``. Set false to omit them."
        ),
    )
    with_batiments: bool = Field(
        default=False,
        description="Include each site's batiments in the response.",
    )


class SiteListInternalParams(SiteListParams):
    """Query parameters of the internal site list: the filters the partner
    list does not offer."""

    motif_ajustement: AjustementAbsenceEnum | None = Field(
        default=None,
        description=(
            "Ne garder que les sites dont le motif d'absence d'ajustement "
            "climatique vaut cette valeur (motifs de site seulement : une valeur de "
            "période ou de PDL, ou recalcul_en_cours, ne correspond à aucun site)"
        ),
    )


class SiteExportParams(APIModel):
    """Query parameters for site export endpoint"""

    op_id: str = Field(..., description="Filter by organisme public SIREN")


class SiteDeleteParams(APIModel):
    """Query parameters for site deletion endpoint"""

    delete_pdl_ids: list[UUID] = Field(
        default=[],
        description="IDs des PDLs à supprimer ; les autres PDLs associés sont dissociés par défaut",
    )


class SiteBatchDeleteRequest(APIModel):
    """Body of ``POST /sites/batch-delete``."""

    site_ids: list[UUID] = Field(
        ...,
        min_length=1,
        max_length=SITE_BATCH_DELETE_MAX_SITES,
        description=(
            "IDs des sites à supprimer (doublons ignorés, ordre conservé), "
            f"{SITE_BATCH_DELETE_MAX_SITES} éléments maximum"
        ),
    )

    @field_validator("site_ids")
    @classmethod
    def dedupe_site_ids(cls, value: list[UUID]) -> list[UUID]:
        return list(dict.fromkeys(value))

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "siteIds": [
                        "123e4567-e89b-12d3-a456-426614174000",
                        "123e4567-e89b-12d3-a456-426614174001",
                    ]
                }
            ]
        }
    )


class SiteBatchDeleteItemResponse(BatimentPdlDissociationResponse):
    """Outcome of one site of a batch deletion and the fate of its PDLs."""

    site_id: UUID
    statut: SiteBatchDeleteStatutEnum
    raison: str | None = Field(
        default=None, description="Message d'erreur (uniquement si statut = failure)"
    )
    pdls_dissocies: list[UUID] = Field(
        default_factory=list,
        description=(
            "PDLs dissociés du site (mode sites ou mode bâtiments mono-site), "
            "jamais supprimés"
        ),
    )
    pdls_bascules_mode_site: list[BatimentPdlBasculeResponse] = Field(
        default_factory=list,
        description=(
            "PDLs multi-site en mode bâtiments basculés en mode sites sur les "
            "sites restants"
        ),
    )
    pdls_orphelins: list[UUID] = Field(
        default_factory=list,
        description=(
            "Sous-ensemble de pdlsDissocies : PDLs sans plus aucune ligne de "
            "distribution (à redistribuer via PATCH /pdls/{id})"
        ),
    )


class SiteBatchDeleteResponse(APIModel):
    """Per-site results of ``POST /sites/batch-delete`` (never a global failure)."""

    total: int = Field(description="Nombre de sites demandés (après dédoublonnage)")
    sites_supprimes: int = Field(description="Nombre de sites supprimés")
    sites_en_echec: int = Field(description="Nombre de sites non supprimés")
    resultats: list[SiteBatchDeleteItemResponse] = Field(
        description="Un résultat par site, dans l'ordre de la requête"
    )
