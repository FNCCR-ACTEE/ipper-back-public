from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi.exceptions import RequestValidationError
from pydantic import (
    ConfigDict,
    Discriminator,
    Field,
    Tag,
    model_serializer,
    model_validator,
)

from app.constants.pattern import PDL_IDENTIFIER_PATTERN
from app.enums.energy_storage_unit import EnergyStorageUnitEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.pdl_deletion_motif import PDLDeletionMotifEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.models.pdl import (
    PDL,
    PDLRCURFU,
    PDLEau,
    PDLElectricite,
    PDLGazNaturel,
    PDLOffNetwork,
)
from app.schemas.armoire_eclairage import (
    ArmoireEclairageCreate,
    ArmoireEclairageResponse,
)
from app.schemas.base import APIModel, SafeTextOptional, none_forbidden
from app.schemas.geojson import Point


class PDLListParams(APIModel):
    site_id: UUID | None = Field(default=None, description="Filter by site id")
    op_id: str | None = Field(default=None, description="Filter by op id (SIREN)")
    type_energie: EnergyTypeEnum | None = Field(
        default=None,
        description=(
            "Filtre par type d'énergie : les compteurs d'eau sont ceux de type eau"
        ),
    )
    type_rattachement: TypeRattachementPDLEnum | None = Field(
        default=None,
        description=(
            "Filtre par type de rattachement : sites_batiments ou "
            "armoire_eclairage (compteurs d'éclairage public)"
        ),
    )

    @model_validator(mode="after")
    def check_not_empty(self) -> Self:
        if not self.site_id and not self.op_id:
            raise ValueError("Le siteId ou opId doit être fourni")
        if self.site_id and self.op_id:
            raise ValueError("Ne peut pas filtrer par siteId et opId à la fois")
        return self


class PDLExportParams(APIModel):
    """Query parameters of the PDL list export endpoint"""

    op_id: str = Field(
        ..., description="SIREN de l'organisme public dont les PDL sont exportés"
    )
    type_energie: list[EnergyTypeEnum] | None = Field(
        default=None,
        description=(
            "Filtre par type d'énergie, un ou plusieurs (paramètre répété : "
            "typeEnergie=electricite&typeEnergie=eau)"
        ),
    )
    type_rattachement: list[TypeRattachementPDLEnum] | None = Field(
        default=None,
        description=(
            "Filtre par type de rattachement, un ou plusieurs (paramètre "
            "répété) : sites_batiments, armoire_eclairage"
        ),
    )
    search: str | None = Field(
        default=None,
        description=(
            "Texte contenu dans le type d'énergie, l'identifiant PDL, "
            "l'identifiant interne, le nom d'un site rattaché ou le nom de "
            "l'armoire (accents et casse ignorés)"
        ),
    )


class PDLDeleteParams(APIModel):
    """Query parameters for the PDL deletion endpoint"""

    motif: PDLDeletionMotifEnum | None = Field(
        default=None,
        description="Motif de la suppression, tracé dans l'audit",
    )


class PDLIdentifierConfirmationParams(APIModel):
    """The PDL identifier repeated by the MCP deletion tools as a safeguard."""

    pdl_identifier: str = Field(
        min_length=1,
        description=(
            "Identifiant exact du PDL (PRM, numéro de compteur…), tel que renvoyé "
            "par rechercher_pdl ou detail_pdl : garde-fou contre un identifiant "
            "technique copié de travers, la suppression est refusée s'il ne "
            "correspond pas."
        ),
    )


class PDLMcpDeleteParams(PDLDeleteParams, PDLIdentifierConfirmationParams):
    """Deletion parameters of the MCP ``supprimer_pdl`` tool: the API ones plus
    the PDL identifier repeated as a safeguard."""


class PDLCheckIdentifierParams(APIModel):
    pdl_identifier: str
    type_energie: EnergyTypeEnum
    op_id: str


class PDLCheckIdentifierChecksSchema(APIModel):
    format_valid: bool
    unique: bool


class PDLCheckIdentifierResponse(APIModel):
    valid: bool
    checks: PDLCheckIdentifierChecksSchema

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "valid": True,
                "checks": {
                    "formatValid": True,
                    "unique": True,
                },
            }
        }
    )


RATTACHEMENT_ECLAIRAGE_ELECTRICITE_SEULEMENT = (
    "Le rattachement à l'éclairage public est réservé aux PDL électricité"
)
RATTACHEMENT_ECLAIRAGE_SANS_REPARTITION = (
    "Un compteur d'éclairage public n'a ni site ni répartition"
)
RATTACHEMENT_SITES_SANS_ARMOIRE = (
    "Une armoire n'est acceptée que pour un compteur d'éclairage public"
)
RATTACHEMENT_SITES_REPARTITION_OBLIGATOIRE = (
    "La répartition est obligatoire pour un PDL rattaché à des sites et bâtiments"
)
RATTACHEMENT_SITES_AU_MOINS_UN_SITE = "La répartition doit contenir au moins un site"
PDL_IDENTIFIER_NON_NULL = (
    "Le numéro du compteur ne peut pas être mis à null : envoyer une nouvelle valeur"
)


UNITS_BY_ENERGY_TYPE_FORCED = {
    EnergyTypeEnum.electricite: EnergyStorageUnitEnum.kwh,
    EnergyTypeEnum.rcu: EnergyStorageUnitEnum.kwh,
    EnergyTypeEnum.rfu: EnergyStorageUnitEnum.kwh,
    EnergyTypeEnum.charbon_agglomeres_briquettes: EnergyStorageUnitEnum.kwh,
    EnergyTypeEnum.autres_combustibles_fossiles: EnergyStorageUnitEnum.kwh,
    EnergyTypeEnum.eau: EnergyStorageUnitEnum.m3,
}

UNITS_BY_ENERGY_TYPE_CHOICE = {
    EnergyTypeEnum.gaz_naturel: [
        EnergyStorageUnitEnum.kwh,
        EnergyStorageUnitEnum.m3,
    ],
    EnergyTypeEnum.gaz_naturel_liquefie: [
        EnergyStorageUnitEnum.m3,
        EnergyStorageUnitEnum.kg,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.propane: [
        EnergyStorageUnitEnum.m3,
        EnergyStorageUnitEnum.kg,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.butane: [
        EnergyStorageUnitEnum.m3,
        EnergyStorageUnitEnum.kg,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.bois_buches: [
        EnergyStorageUnitEnum.stere,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.plaquettes_industrie: [
        EnergyStorageUnitEnum.kg,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.plaquettes_forestieres: [
        EnergyStorageUnitEnum.kg,
        EnergyStorageUnitEnum.kwh,
    ],
    EnergyTypeEnum.pellets: [EnergyStorageUnitEnum.kg, EnergyStorageUnitEnum.kwh],
    EnergyTypeEnum.fioul_domestique: [
        EnergyStorageUnitEnum.litre,
        EnergyStorageUnitEnum.kwh,
    ],
}

# Unit applied at creation when the payload gives none. An energy with a
# choice and no entry here requires the unit.
DEFAULT_UNIT_BY_ENERGY_TYPE = {
    EnergyTypeEnum.gaz_naturel: EnergyStorageUnitEnum.kwh,
}


class DistributionPDLBatimentItemRequest(APIModel):
    batiment_id: UUID
    percentage: float = Field(ge=0, le=100)


class DistributionPDLSiteItemRequest(APIModel):
    """One slice of a PDL's distribution, scoped to a single site.

    A request item is in **sites mode** when ``percentage`` is set (strictly
    positive: a selected site at 0 % is rejected) and ``batiments`` is empty;
    in **batiments mode** when ``batiments`` is non-empty (at least one
    building above 0 %) and ``percentage`` is omitted. Mixing the two on the
    same item is rejected (XOR).
    """

    site_id: UUID
    percentage: float | None = Field(default=None, gt=0, le=100)
    batiments: list[DistributionPDLBatimentItemRequest] = Field(default_factory=list)

    @model_validator(mode="after")
    def _exclusive_mode(self) -> Self:
        has_pct = self.percentage is not None
        has_bats = len(self.batiments) > 0
        if has_pct == has_bats:
            raise ValueError(
                "Each site item must set either `percentage` or `batiments`, not both"
            )
        # A building may be at 0 (not served by the PDL), but a selected site
        # must be served through at least one of its buildings.
        if has_bats and not any(bat.percentage > 0 for bat in self.batiments):
            raise ValueError(
                "Each site must have at least one batiment with a percentage above 0"
            )
        return self


class DistributionPDLRequest(APIModel):
    """Hierarchical PDL distribution payload.

    All items share a single mode at the PDL level: either every item is
    flat-site (``percentage`` set) or every item carries a non-empty
    ``batiments`` list. Mode mixing across items is rejected. The total of
    all leaf percentages must not exceed 100.
    """

    items: list[DistributionPDLSiteItemRequest] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate(self) -> Self:
        if not self.items:
            return self

        modes = {
            "sites" if item.percentage is not None else "batiments"
            for item in self.items
        }
        if len(modes) > 1:
            raise ValueError(
                "All site items must share the same mode (sites or batiments)"
            )

        if "sites" in modes:
            total = sum(item.percentage or 0 for item in self.items)
        else:
            total = sum(bat.percentage for item in self.items for bat in item.batiments)
        if total > 100:
            raise ValueError(f"Total percentage must not exceed 100 (got: {total})")
        return self


class DistributionPDLBatimentItemResponse(APIModel):
    batiment_id: UUID
    batiment_name: str
    percentage: float


class DistributionPDLSiteItemResponse(APIModel):
    site_id: UUID
    site_name: str
    percentage: float | None = None
    batiments: list[DistributionPDLBatimentItemResponse] = Field(default_factory=list)


class DistributionPDLResponse(APIModel):
    items: list[DistributionPDLSiteItemResponse]


def build_distribution_response(pdl: PDL) -> DistributionPDLResponse:
    """Construct the hierarchical distribution response from a PDL with its
    ``distribution`` relationship eager-loaded (and ``Batiment`` + ``Site``).

    Flat ``distribution_pdl`` rows are grouped by ``site_id``. For each group:
    rows with ``batiment_id`` populate the ``batiments`` list (batiments mode);
    a single row with ``batiment_id IS NULL`` populates ``percentage`` directly
    (sites mode). Mode is enforced uniform across the PDL by the service layer.

    Each site item is then completed with the rest of the site's batiments at
    ``percentage`` 0 (requires ``Site.batiments`` eager-loaded): the client
    always gets the full building list of every involved site, whichever mode
    and whatever subset was filled in (IS-1248).

    Returns an empty ``DistributionPDLResponse`` for an orphan PDL (no distribution rows at all).
    """
    rows = pdl.distribution
    if not rows:
        return DistributionPDLResponse(items=[])

    sites: dict[UUID, Any] = {}
    grouped: dict[UUID, DistributionPDLSiteItemResponse] = {}
    for row in rows:
        site_item = grouped.get(row.site_id)
        if site_item is None:
            site_item = DistributionPDLSiteItemResponse(
                site_id=row.site.id,
                site_name=row.site.nom,
            )
            grouped[row.site_id] = site_item
            sites[row.site_id] = row.site

        if row.batiment_id is None:
            site_item.percentage = row.percentage
        else:
            site_item.batiments.append(
                DistributionPDLBatimentItemResponse(
                    batiment_id=row.batiment.id,
                    batiment_name=row.batiment.nom,
                    percentage=row.percentage,
                )
            )

    for site_id, site_item in grouped.items():
        filled_ids = {bat.batiment_id for bat in site_item.batiments}
        site_item.batiments.extend(
            DistributionPDLBatimentItemResponse(
                batiment_id=batiment.id,
                batiment_name=batiment.nom,
                percentage=0,
            )
            for batiment in sites[site_id].batiments
            if batiment.id not in filled_ids
        )

    return DistributionPDLResponse(items=list(grouped.values()))


class PDLContratBase(APIModel):
    identifiant: str | None = Field(default=None, max_length=255)
    fournisseur: str | None = Field(default=None, max_length=255)
    date_debut: date | None = None
    date_fin: date | None = None


class PDLContratElectricite(PDLContratBase):
    puissance_souscrite: float | None = Field(default=None, ge=0)
    tarif: str | None = Field(default=None, max_length=255)


class PDLContratGazNaturel(PDLContratBase):
    consommation_annuelle_reference: float | None = Field(default=None, ge=0)
    profil_consommation: str | None = Field(default=None, max_length=255)
    option_tarifaire: str | None = Field(default=None, max_length=255)


class PDLContratRCURFU(PDLContratBase):
    puissance_souscrite: float | None = Field(default=None, ge=0)
    prestataire_reseau: str | None = Field(default=None, max_length=255)
    sous_station_associee: str | None = Field(default=None, max_length=255)


class PDLBase(APIModel):
    op_id: str
    type_energie: EnergyTypeEnum
    pdl_identifier: str = Field(min_length=1, max_length=255)
    custom_identifier: str | None = Field(default=None, max_length=255)

    position: Point | None = None
    description: str | None = Field(default=None, max_length=1024)


class PDLBaseCreate(PDLBase):
    # PDL_IDENTIFIER_PATTERN uses a lookahead, unsupported by Pydantic's
    # default rust-regex engine
    model_config = ConfigDict(regex_engine="python-re")

    pdl_identifier: str = Field(min_length=1, max_length=20)
    contrat: PDLContratBase = Field(default_factory=PDLContratBase)
    type_rattachement: TypeRattachementPDLEnum = Field(
        default=TypeRattachementPDLEnum.sites_batiments,
        description=(
            "Rattachement du compteur : sites_batiments (répartition sur des "
            "sites ou bâtiments, obligatoire) ou armoire_eclairage (éclairage "
            "public, électricité seulement, sans site ni répartition)"
        ),
    )
    distribution: DistributionPDLRequest | None = Field(
        default=None,
        exclude=True,
        description="Répartition sur les sites ou bâtiments (sites_batiments seulement)",
    )
    armoire: ArmoireEclairageCreate | None = Field(
        default=None,
        exclude=True,
        description=(
            "Armoire du compteur d'éclairage public (armoire_eclairage seulement, "
            "facultative)"
        ),
    )
    unit: str | None = None

    @model_serializer(mode="wrap")
    def flatten_model(self, handler) -> dict[str, object]:
        """Flatten the contrat submodel into top-level fields. The
        ``distribution`` field is excluded from the dump (it has no ORM
        column on PDL itself); the service consumes it separately to populate
        ``distribution_pdl``. A type without a contract (water) declares
        ``contrat`` as ``None``: the key is dropped, never flattened.
        """
        data = handler(self)
        contrat_rename_map = {
            "identifiant": "identifiant_contrat",
            "date_debut": "date_debut_contrat",
            "date_fin": "date_fin_contrat",
        }
        contrat = data.pop("contrat", None)
        if isinstance(contrat, dict):
            for subfield, value in contrat.items():
                if subfield in contrat_rename_map:
                    data[contrat_rename_map[subfield]] = value
                else:
                    data[subfield] = value
        return data

    @model_validator(mode="after")
    def _validate_unit(self):
        forced_unit = UNITS_BY_ENERGY_TYPE_FORCED.get(self.type_energie)
        if forced_unit:
            self.unit = forced_unit.value
            return self

        choices = UNITS_BY_ENERGY_TYPE_CHOICE.get(self.type_energie)
        if choices:
            if self.unit is None:
                default_unit = DEFAULT_UNIT_BY_ENERGY_TYPE.get(self.type_energie)
                if default_unit:
                    self.unit = default_unit.value
                    return self
                raise ValueError(
                    f"unit is required when type_energie={self.type_energie.value} "
                    f"(allowed: {', '.join(sorted(choices))})"
                )
            if self.unit not in choices:
                raise ValueError(
                    f"invalid unit for type_energie={self.type_energie.value}; allowed: {', '.join(sorted(choices))}"
                )
            return self

        raise ValueError(f"Unhandled type_energie={self.type_energie.value}")

    @model_validator(mode="after")
    def _validate_rattachement(self) -> Self:
        """A sites/buildings PDL needs a distribution and has no armoire; a
        public lighting PDL is an electricity one, with no distribution."""
        if self.type_rattachement == TypeRattachementPDLEnum.armoire_eclairage:
            if self.type_energie != EnergyTypeEnum.electricite:
                raise ValueError(RATTACHEMENT_ECLAIRAGE_ELECTRICITE_SEULEMENT)
            if self.distribution is not None and self.distribution.items:
                raise ValueError(RATTACHEMENT_ECLAIRAGE_SANS_REPARTITION)
            self.distribution = None
            return self
        if self.armoire is not None:
            raise ValueError(RATTACHEMENT_SITES_SANS_ARMOIRE)
        if self.distribution is None:
            raise ValueError(RATTACHEMENT_SITES_REPARTITION_OBLIGATOIRE)
        return self


class PDLElectriciteCreate(PDLBaseCreate):
    pdl_identifier: str = Field(pattern=PDL_IDENTIFIER_PATTERN)
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None
    est_communicant: bool = Field(
        default=False,
        description=(
            "Compteur est_communicant (déclaratif). Écrasé par la vérification "
            "Enedis asynchrone lorsque le point est trouvé chez le distributeur."
        ),
    )
    description_equipements: str | None = Field(default=None, max_length=500)

    contrat: PDLContratElectricite = Field(default_factory=PDLContratElectricite)


class PDLGazNaturelCreate(PDLBaseCreate):
    pdl_identifier: str = Field(pattern=PDL_IDENTIFIER_PATTERN)
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None
    est_communicant: bool = False

    contrat: PDLContratGazNaturel = Field(default_factory=PDLContratGazNaturel)


class PDLRCURFUCreate(PDLBaseCreate):
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None

    contrat: PDLContratRCURFU = Field(default_factory=PDLContratRCURFU)


class PDLOffNetworkCreate(PDLBaseCreate):
    volume_de_stockage: float | None = None


class PDLEauCreate(PDLBaseCreate):
    """Creation of a water meter.

    The meter number is the only mandatory field. Water has no supplier,
    contract dates nor technical data: the optional fields are limited to the
    internal identifier (``custom_identifier``), the water operator
    (``distributeur_eau``) and the description. The unit is always m³ and the
    consent is never applicable.
    """

    pdl_identifier: str = Field(pattern=PDL_IDENTIFIER_PATTERN)
    distributeur_eau: SafeTextOptional = Field(
        default=None,
        max_length=255,
        description=(
            "Distributeur d'eau (régie, Veolia, Saur…), texte libre et facultatif"
        ),
    )
    contrat: None = Field(
        default=None,
        description="Sans objet pour un compteur d'eau",
    )


ENERGY_TYPE_TO_PDL_TYPE_MAPPING = {
    EnergyTypeEnum.electricite: PDLClassEnum.electricite,
    EnergyTypeEnum.gaz_naturel: PDLClassEnum.gaz_naturel,
    EnergyTypeEnum.rcu: PDLClassEnum.rcu_rfu,
    EnergyTypeEnum.rfu: PDLClassEnum.rcu_rfu,
    EnergyTypeEnum.plaquettes_industrie: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.plaquettes_forestieres: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.pellets: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.bois_buches: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.gaz_naturel_liquefie: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.propane: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.butane: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.fioul_domestique: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.charbon_agglomeres_briquettes: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.autres_combustibles_fossiles: PDLClassEnum.hors_reseau,
    EnergyTypeEnum.eau: PDLClassEnum.eau,
}


def get_pdl_type_value_for_create(v: Any) -> str:
    if isinstance(v, dict):
        energy_type_str = v.get("type_energie", v.get("typeEnergie"))
        try:
            energy_type = EnergyTypeEnum(energy_type_str)
        except ValueError:
            raise RequestValidationError(f"Type d'énergie inconnu: {energy_type_str}")
    else:
        energy_type = v.type_energie

    if energy_type not in ENERGY_TYPE_TO_PDL_TYPE_MAPPING:
        raise RequestValidationError(f"Type d'énergie inconnu: {energy_type}")
    return ENERGY_TYPE_TO_PDL_TYPE_MAPPING[energy_type].value


PDLCreate = Annotated[
    Annotated[PDLElectriciteCreate, Tag(PDLClassEnum.electricite.value)]
    | Annotated[PDLGazNaturelCreate, Tag(PDLClassEnum.gaz_naturel.value)]
    | Annotated[PDLRCURFUCreate, Tag(PDLClassEnum.rcu_rfu.value)]
    | Annotated[PDLOffNetworkCreate, Tag(PDLClassEnum.hors_reseau.value)]
    | Annotated[PDLEauCreate, Tag(PDLClassEnum.eau.value)],
    Discriminator(get_pdl_type_value_for_create),
]


class PDLDistributionOnlyUpdate(APIModel):
    distribution: DistributionPDLRequest | None = Field(default=None, exclude=True)

    @model_serializer(mode="wrap")
    def flatten_model(self, handler) -> dict[str, object]:
        """Flatten the contrat submodel when present. ``distribution`` is
        excluded from the dump and consumed separately by the service. A type
        without a contract (water) declares ``contrat`` as ``None``: the key
        is dropped, never flattened.
        """
        data = handler(self)
        contrat_rename_map = {
            "identifiant": "identifiant_contrat",
            "date_debut": "date_debut_contrat",
            "date_fin": "date_fin_contrat",
        }
        contrat = data.pop("contrat", None)
        if isinstance(contrat, dict):
            for subfield, value in contrat.items():
                if subfield in contrat_rename_map:
                    data[contrat_rename_map[subfield]] = value
                else:
                    data[subfield] = value
        return data


class PDLGenericUpdate(PDLDistributionOnlyUpdate):
    type_energie: EnergyTypeEnum

    custom_identifier: str | None = Field(default=None, max_length=255)

    position: Point | None = None
    description: str | None = Field(default=None, max_length=1024)

    unit: str | None = Field(
        default=None,
        description=(
            "Unité du PDL, fixée à la création et non modifiable : toute valeur "
            "différente de l'unité actuelle du PDL est refusée."
        ),
    )
    contrat: PDLContratBase | None = Field(default=None)

    @model_validator(mode="after")
    def _validate_unit(self):
        forced_unit = UNITS_BY_ENERGY_TYPE_FORCED.get(self.type_energie)
        if forced_unit:
            self.unit = forced_unit.value
            return self

        choices = UNITS_BY_ENERGY_TYPE_CHOICE.get(self.type_energie)
        if choices:
            if self.unit is None:
                return self
            if self.unit not in choices:
                raise ValueError(
                    f"invalid unit for type_energie={self.type_energie.value}; allowed: {', '.join(sorted(choices))}"
                )
            return self

        raise ValueError(f"Unhandled type_energie={self.type_energie.value}")


class PDLElectriciteUpdate(PDLGenericUpdate):
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None
    est_communicant: bool = Field(
        default=False,
        description=(
            "Compteur est_communicant (déclaratif). Écrasé par la vérification "
            "Enedis asynchrone lorsque le point est trouvé chez le distributeur."
        ),
    )
    description_equipements: str | None = Field(default=None, max_length=500)

    contrat: PDLContratElectricite = Field(default=None)


class PDLGazNaturelUpdate(PDLGenericUpdate):
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None
    est_communicant: bool = False

    contrat: PDLContratGazNaturel = Field(default=None)


class PDLRCURFUUpdate(PDLGenericUpdate):
    pdl_identifier: str | None = Field(default=None, min_length=1, max_length=20)
    marque_modele: str | None = Field(default=None, max_length=255)
    date_mise_en_service: date | None = None

    contrat: PDLContratRCURFU = Field(default=None)


class PDLOffNetworkUpdate(PDLGenericUpdate):
    pdl_identifier: str | None = Field(default=None, min_length=1, max_length=20)
    volume_de_stockage: float | None = None


class PDLEauUpdate(PDLGenericUpdate):
    """Update of a water meter.

    The meter number stays editable (a typo must be fixable); the unit is set
    by the schema to m³ and never written, and the contract is not applicable.
    """

    model_config = ConfigDict(regex_engine="python-re")

    pdl_identifier: Annotated[
        str | None,
        none_forbidden(PDL_IDENTIFIER_NON_NULL),
    ] = Field(default=None, pattern=PDL_IDENTIFIER_PATTERN)
    distributeur_eau: SafeTextOptional = Field(default=None, max_length=255)
    contrat: None = Field(
        default=None,
        description="Sans objet pour un compteur d'eau",
    )


def get_pdl_type_value_for_update(v: Any) -> str:
    if isinstance(v, dict):
        energy_type_str = v.get("type_energie", v.get("typeEnergie", None))
        if energy_type_str is None:
            return "__DEFAULT__"
        try:
            energy_type = EnergyTypeEnum(energy_type_str)
        except ValueError:
            raise RequestValidationError(f"Type d'énergie inconnu: {energy_type_str}")
    else:
        if hasattr(v, "type_energie"):
            energy_type = v.type_energie
        else:
            return "__DEFAULT__"

    if energy_type not in ENERGY_TYPE_TO_PDL_TYPE_MAPPING:
        raise RequestValidationError(f"Type d'énergie inconnu: {energy_type}")
    return ENERGY_TYPE_TO_PDL_TYPE_MAPPING[energy_type].value


PDLUpdate = Annotated[
    Annotated[PDLElectriciteUpdate, Tag(PDLClassEnum.electricite.value)]
    | Annotated[PDLGazNaturelUpdate, Tag(PDLClassEnum.gaz_naturel.value)]
    | Annotated[PDLRCURFUUpdate, Tag(PDLClassEnum.rcu_rfu.value)]
    | Annotated[PDLOffNetworkUpdate, Tag(PDLClassEnum.hors_reseau.value)]
    | Annotated[PDLEauUpdate, Tag(PDLClassEnum.eau.value)]
    | Annotated[PDLDistributionOnlyUpdate, Tag("__DEFAULT__")],
    Discriminator(get_pdl_type_value_for_update),
]


class PDLBaseResponse(PDLBase):
    id: UUID
    pdl_identifier: str | None = None
    unit: str
    distribution: DistributionPDLResponse = Field(
        default_factory=lambda: DistributionPDLResponse(items=[])
    )
    est_orphelin: bool = Field(
        description=(
            "True si un PDL rattaché à des sites et bâtiments n'a plus aucune "
            "ligne de répartition, par exemple après la suppression de son "
            "dernier site. Toujours false pour un compteur d'éclairage public, "
            "qui n'a jamais de répartition. Calculé par le backend, non "
            "modifiable."
        ),
    )
    type_rattachement: TypeRattachementPDLEnum = Field(
        description=(
            "Rattachement du compteur : sites_batiments ou armoire_eclairage "
            "(éclairage public)"
        ),
    )
    armoire: ArmoireEclairageResponse | None = Field(
        default=None,
        description=(
            "Armoire d'un compteur d'éclairage public, null si aucune n'a été "
            "renseignée ou si le PDL est rattaché à des sites"
        ),
    )
    contrat: PDLContratBase
    last_data_update: datetime | None = None
    mandat_status: MandateStatusEnum
    distributeur: str | None = Field(
        default=None,
        description=(
            "Distributeur avec lequel une connexion a été établie ('enedis'), "
            "null si aucune. Calculé par le backend, non modifiable."
        ),
    )
    distributeur_verifie_at: datetime | None = Field(
        default=None,
        description=(
            "Date de la dernière vérification auprès du distributeur, null si "
            "jamais vérifié. Une vérification n'expire pas. Calculé par le "
            "backend, non modifiable."
        ),
    )


class PDLElectriciteResponse(PDLBaseResponse):
    marque_modele: str | None = None
    date_mise_en_service: date | None = None
    est_communicant: bool
    description_equipements: str | None = None

    contrat: PDLContratElectricite

    model_config = ConfigDict(from_attributes=True)


class PDLGazNaturelResponse(PDLBaseResponse):
    marque_modele: str | None = None
    date_mise_en_service: date | None = None

    contrat: PDLContratGazNaturel
    est_communicant: bool
    frequence_releve: str | None = Field(
        default=None,
        description=(
            "Code GRDF de la fréquence de relève du compteur (6M, 1M, MM, JJ). "
            "Calculé par le backend, non modifiable."
        ),
    )
    date_mes: date | None = Field(
        default=None,
        description=(
            "Date de mise en service connue de GRDF. Calculé par le backend, "
            "non modifiable."
        ),
    )
    matricule_compteur: str | None = Field(
        default=None,
        description=(
            "Matricule du compteur connu de GRDF. Calculé par le backend, "
            "non modifiable."
        ),
    )
    donnees_ct_synced_at: datetime | None = Field(
        default=None,
        description=(
            "Date de la dernière synchronisation des données contractuelles et "
            "techniques GRDF, null si jamais synchronisé. Calculé par le "
            "backend, non modifiable."
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class PDLRCURFUResponse(PDLBaseResponse):
    marque_modele: str | None = None
    date_mise_en_service: date | None = None

    contrat: PDLContratRCURFU

    model_config = ConfigDict(from_attributes=True)


class PDLOffNetworkResponse(PDLBaseResponse):
    volume_de_stockage: float | None = None

    model_config = ConfigDict(from_attributes=True)


class PDLEauResponse(PDLBaseResponse):
    distributeur_eau: str | None = Field(
        default=None,
        description=(
            "Distributeur d'eau saisi par l'utilisateur (régie, Veolia, Saur…), "
            "null si non renseigné"
        ),
    )

    model_config = ConfigDict(from_attributes=True)


class PDLDeletionSummarySiteResponse(APIModel):
    id: UUID
    nom: str | None = None


class PDLDeletionSummaryBase(APIModel):
    """PDL a deletion recap is about."""

    pdl_id: UUID
    pdl_identifier: str | None = None


class PDLDeletionSummaryResponse(PDLDeletionSummaryBase):
    """Pre-deletion recap: sites to dissociate and data volumes to delete."""

    sites: list[PDLDeletionSummarySiteResponse]
    consommations_count: int
    livraisons_count: int
    consommations_eau_count: int = Field(
        default=0,
        description=(
            "Années de consommation d'eau supprimées en cascade (compteur d'eau), "
            "toujours 0 pour un autre PDL"
        ),
    )


class PDLRattachementSummaryResponse(PDLDeletionSummaryBase):
    """Recap of a change of attachment, nothing being modified.

    Only two attachment types exist, so the target is the other one. The
    consumptions and deliveries are kept by the change: their counts are given
    to reassure the member, not as a loss.
    """

    type_rattachement: TypeRattachementPDLEnum = Field(
        description="Rattachement actuel du PDL"
    )
    type_rattachement_cible: TypeRattachementPDLEnum = Field(
        description="Rattachement après le changement"
    )
    repartition_perdue: DistributionPDLResponse = Field(
        description=(
            "Répartition sur les sites et bâtiments supprimée par le passage en "
            "éclairage public (vide pour un PDL d'éclairage public)"
        )
    )
    armoire_perdue: ArmoireEclairageResponse | None = Field(
        default=None,
        description=(
            "Armoire supprimée par le passage en sites et bâtiments (absente "
            "pour un PDL de sites et bâtiments ou sans armoire)"
        ),
    )
    consommations_count: int = Field(
        description="Consommations mensuelles du PDL, conservées"
    )
    livraisons_count: int = Field(description="Livraisons du PDL, conservées")


class PDLDonneesTotalSchema(APIModel):
    """Total quantity deleted in one unit."""

    unite: str
    quantite: float


class PDLDonneesDeletionSummaryResponse(PDLDeletionSummaryBase):
    """Recap of the bulk deletion of a PDL's data, the PDL itself being kept.

    Network PDL: its manual monthly consumptions; the rows holding a
    telemetered value are kept, manual correction included. Off-network PDL:
    all its deliveries. Water meter: every entered year.
    """

    classe: PDLClassEnum
    nombre_lignes_supprimables: int = Field(
        description=(
            "Consommations mensuelles saisies à la main (PDL réseau), livraisons "
            "(PDL hors réseau) ou années de consommation (compteur d'eau) "
            "supprimées par l'opération"
        )
    )
    nombre_lignes_telerelevees_conservees: int = Field(
        description=(
            "Mois portant une valeur télérelevée, conservés (avec leur éventuelle "
            "correction manuelle) ; toujours 0 pour un PDL hors réseau ou un "
            "compteur d'eau"
        )
    )
    premier_mois: date | None = Field(
        description=(
            "Première période concernée (1er du mois, ou 1er janvier de l'année "
            "pour un compteur d'eau), absente s'il n'y a rien"
        )
    )
    dernier_mois: date | None = Field(
        description=(
            "Dernière période concernée (1er du mois, ou 1er janvier de l'année "
            "pour un compteur d'eau), absente s'il n'y a rien"
        )
    )
    totaux: list[PDLDonneesTotalSchema] = Field(
        description=(
            "Quantités supprimées par unité : une seule entrée en kwh pour un PDL "
            "réseau ; une par unité saisie pour les livraisons (une livraison peut "
            "avoir une autre unité que celle du PDL) ; vide s'il n'y a rien"
        )
    )


def get_pdl_type_response_value(v: Any) -> str:
    return v.__class__.__name__


PDLResponse = Annotated[
    Annotated[PDLElectriciteResponse, Tag(PDLElectricite.__name__)]
    | Annotated[PDLGazNaturelResponse, Tag(PDLGazNaturel.__name__)]
    | Annotated[PDLRCURFUResponse, Tag(PDLRCURFU.__name__)]
    | Annotated[PDLOffNetworkResponse, Tag(PDLOffNetwork.__name__)]
    | Annotated[PDLEauResponse, Tag(PDLEau.__name__)],
    Discriminator(get_pdl_type_response_value),
]


class RattachementSitesBatimentsRequest(APIModel):
    """Attach a PDL to sites and buildings: its armoire, if any, is deleted."""

    type: Literal[TypeRattachementPDLEnum.sites_batiments]
    distribution: DistributionPDLRequest = Field(
        description="Nouvelle répartition, sur au moins un site"
    )

    @model_validator(mode="after")
    def _au_moins_un_site(self) -> Self:
        if not self.distribution.items:
            raise ValueError(RATTACHEMENT_SITES_AU_MOINS_UN_SITE)
        return self


class RattachementArmoireEclairageRequest(APIModel):
    """Attach a PDL to public lighting: its distribution is deleted."""

    type: Literal[TypeRattachementPDLEnum.armoire_eclairage]
    armoire: ArmoireEclairageCreate | None = Field(
        default=None, description="Armoire du compteur (facultative)"
    )


RattachementPDLRequest = Annotated[
    RattachementSitesBatimentsRequest | RattachementArmoireEclairageRequest,
    Field(discriminator="type"),
]
