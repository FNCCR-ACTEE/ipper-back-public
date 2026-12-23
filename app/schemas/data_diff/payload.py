"""Payload contract of the team-data diff inbox.

Each ``data_diff`` row carries a JSON object shaped as::

    {
      "key": {"id": "0000c5f9-...", ...},      # the *app* primary key
      "new": {"nom": "...", "emprise": "..."}, # columns to write (partial)
      "old": {"nom": "...", "emprise": "..."}  # previous values (optional)
    }

Rules enforced here, before anything reaches PostGIS or the applier:

- ``key`` always identifies the target by the **app primary key**, never by a
  data-team internal id (``id_bdnb`` is treated as a plain data column). Extra
  key fields are tolerated and ignored; missing required fields are a
  ``missing_key`` skip.
- ``new`` is the authoritative list of columns to write (``changed_columns`` on
  the row is advisory metadata). Fields that exist on the table but are never
  applied by the pipeline (computed caches, app-managed columns, v1 out of
  scope) are accepted and dropped, and reported in
  ``ValidatedDiff.ignored_columns``. A column that does not exist on the table
  at all is a contract violation (``unknown_column``).
- Geometries are hex-encoded EWKB (SRID 4326) or GeoJSON, validated by
  ``app.utils.geometry.normalize_geometry`` (``invalid_payload`` otherwise).

``TABLE_SPECS`` is the registry of the **app tables the applier may write**.
``EXTERNAL_DIFF_TABLES`` names the data team's own tables (``adresse``,
``rnb``, ``parcelle``): the inbox accepts their diffs, but a separate pipeline
owns their processing, so the applier refuses to map them onto an app table.
In particular, the app's ``adresse`` table (fed by the referentiel sync task)
is not a data-diff write target.

Failures raise a ``DiffPayloadError`` carrying the ``skip_reason`` the consumer
must store on the row; nothing here raises a database-level error.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Annotated, Any, ClassVar
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)
from pydantic_core import PydanticCustomError
from shapely.geometry import MultiPolygon, Point

from app.enums.data_diff import DataDiffSkipReasonEnum, DataDiffTypeEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.schemas.base import Siren9
from app.utils.geometry import normalize_geometry


def _validate_point(value: str | dict[str, Any]) -> str:
    return normalize_geometry(value, Point)


def _validate_multipolygon(value: str | dict[str, Any]) -> str:
    return normalize_geometry(value, MultiPolygon)


PointHex = Annotated[str | dict[str, Any], AfterValidator(_validate_point)]
"""Hex EWKB (SRID 4326) or GeoJSON Point, normalized to hex WKB."""

MultiPolygonHex = Annotated[
    str | dict[str, Any], AfterValidator(_validate_multipolygon)
]
"""Hex EWKB (SRID 4326) or GeoJSON MultiPolygon, normalized to hex WKB."""


class DiffPayloadError(ValueError):
    """Payload contract violation.

    The consumer marks the row ``skipped`` with ``skip_reason``; it never
    aborts a run.
    """

    skip_reason: DataDiffSkipReasonEnum = DataDiffSkipReasonEnum.invalid_payload

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class UnknownTableError(DiffPayloadError):
    """``table_name`` is not in the applier registry."""

    skip_reason = DataDiffSkipReasonEnum.unknown_table


class ExternalTableError(DiffPayloadError):
    """``table_name`` is an external table, handled by a separate pipeline.

    Its diffs are accepted by the inbox (they are not an ``unknown_table``),
    but no app table must ever be written from them.
    """

    skip_reason = DataDiffSkipReasonEnum.external_table


class MissingKeyError(DiffPayloadError):
    """The ``key`` object is absent, empty or missing required fields."""

    skip_reason = DataDiffSkipReasonEnum.missing_key


class UnknownColumnError(DiffPayloadError):
    """A payload column does not exist on the target table."""

    skip_reason = DataDiffSkipReasonEnum.unknown_column

    def __init__(self, table_name: str, columns: Sequence[str]):
        self.columns = sorted(columns)
        super().__init__(
            f"Unknown column(s) for table {table_name!r}: {', '.join(self.columns)}"
        )


class DiffKeyBase(BaseModel):
    """Target row identity: the app primary key.

    Extra fields are tolerated and ignored (identity is read from the declared
    fields only), but required fields must be present, so a payload keyed on
    ``id_bdnb`` is skipped with ``missing_key`` instead of being matched
    heuristically.
    """

    model_config = ConfigDict(extra="allow")


class DiffPatchBase(BaseModel):
    """Partial row values (``new`` or ``old``).

    Declared fields are the columns the pipeline may write. Known target
    columns that the pipeline never applies live in ``ignored_columns``: they
    are accepted and dropped (the writer ships computed caches, for instance).
    Anything else is a contract violation.
    """

    model_config = ConfigDict(extra="allow")

    #: Known target columns this pipeline never applies, with why: computed
    #: caches, app-managed fields (verification/HPE/user data) or columns out of
    #: v1 scope. Dropped from ``new`` and reported to the consumer through
    #: ``ValidatedDiff.ignored_columns``.
    ignored_columns: ClassVar[frozenset[str]] = frozenset()

    @classmethod
    def writable_columns(cls) -> tuple[str, ...]:
        """Names of the columns this patch may write."""
        return tuple(cls.model_fields)

    @model_validator(mode="after")
    def _reject_unknown_columns(self) -> DiffPatchBase:
        unknown = set(self.__pydantic_extra__ or {}) - self.ignored_columns
        if unknown:
            raise PydanticCustomError(
                "data_diff_unknown_columns",
                "Unknown column(s): {columns}",
                {"columns": sorted(unknown)},
            )
        return self

    @property
    def ignored_present(self) -> frozenset[str]:
        """Ignored columns present in this payload."""
        return frozenset(self.__pydantic_extra__ or {})

    def declared_values(self) -> dict[str, Any]:
        """Declared fields explicitly provided in the payload.

        Extras (ignored columns) are excluded by construction: they must never
        reach a write statement.
        """
        return {
            name: getattr(self, name)
            for name in type(self).model_fields
            if name in self.model_fields_set
        }


class DiffPayloadBase(BaseModel):
    """One inbox payload: target key plus optional partial values."""

    model_config = ConfigDict(extra="forbid")


# --- site --------------------------------------------------------------------


class SiteKey(DiffKeyBase):
    id: UUID


class SitePatch(DiffPatchBase):
    ignored_columns: ClassVar[frozenset[str]] = frozenset(
        {
            # Identity is carried by `key`, never by `new`.
            "id",
            # Computed caches, recomputed by app.services.site after a chunk.
            "est_verifie",
            "est_incomplet",
            "surface_totale",
            "surfaces_manquantes",
            "niveau_hpe",
            "est_non_localise",
            # Free-text address typed by a user, never written by a diff.
            "adresse_manuelle",
        }
    )

    op_id: Siren9 | None = None
    id_bdnb: str | None = None
    nom: str | None = None
    usage_principal: str | None = None
    surface_plancher: float | None = None
    emprise: MultiPolygonHex | None = None
    adresse_principale_id: str | None = None
    adresse_label_import: str | None = None
    code_postal_import: str | None = None
    nom_commune_import: str | None = None
    parcelles_import: str | None = None


class SiteDiffPayload(DiffPayloadBase):
    key: SiteKey
    new: SitePatch | None = None
    old: SitePatch | None = None


# --- batiment ----------------------------------------------------------------


class BatimentKey(DiffKeyBase):
    id: UUID


class BatimentPatch(DiffPatchBase):
    ignored_columns: ClassVar[frozenset[str]] = frozenset(
        {
            # Identity is carried by `key`, never by `new`.
            "id",
            # Computed cache (derived from the HPE fields below).
            "niveau_hpe",
            # HPE audit workflow, app-managed (app/schemas/batiment.py).
            "reference_audit",
            "date_realisation_audit",
            "date_envisagee_atteinte_hpe",
            "date_atteinte_hpe",
            # Free-text address typed by a user, never written by a diff.
            "adresse_manuelle",
        }
    )

    site_id: UUID | None = None
    id_bdnb: str | None = None
    id_metier: str | None = None
    nom: str | None = None
    usage_principal: str | None = None
    annee_construction: int | None = None
    siren_proprietaire: str | None = None
    siren_occupant: str | None = None
    est_occupation_totale: bool | None = None
    surface_plancher: float | None = None
    source_surface_plancher: str | None = None
    surface_chauffee: float | None = None
    est_chauffe_refroidi: bool | None = None
    emprise: MultiPolygonHex | None = None
    adresse_principale_id: str | None = None
    adresse_label_import: str | None = None
    code_postal_import: str | None = None
    nom_commune_import: str | None = None
    rnbs_import: str | None = None


class BatimentDiffPayload(DiffPayloadBase):
    key: BatimentKey
    new: BatimentPatch | None = None
    old: BatimentPatch | None = None


# --- link tables -------------------------------------------------------------


class BatimentRnbKey(DiffKeyBase):
    batiment_id: UUID
    rnb_id: str = Field(..., min_length=1, max_length=15)


class BatimentRnbPatch(DiffPatchBase):
    """Link row: insert creates the link, delete removes it, no values."""

    ignored_columns: ClassVar[frozenset[str]] = frozenset({"batiment_id", "rnb_id"})


class BatimentRnbDiffPayload(DiffPayloadBase):
    key: BatimentRnbKey
    new: BatimentRnbPatch | None = None
    old: BatimentRnbPatch | None = None


class SiteParcelleKey(DiffKeyBase):
    site_id: UUID
    reference_cadastrale: str = Field(..., min_length=1, max_length=255)


class SiteParcellePatch(DiffPatchBase):
    """Link row: insert creates the link, delete removes it, no values."""

    ignored_columns: ClassVar[frozenset[str]] = frozenset(
        {"site_id", "reference_cadastrale"}
    )


class SiteParcelleDiffPayload(DiffPayloadBase):
    key: SiteParcelleKey
    new: SiteParcellePatch | None = None
    old: SiteParcellePatch | None = None


# --- pdl ---------------------------------------------------------------------


class PdlKey(DiffKeyBase):
    id: UUID


class PdlPatch(DiffPatchBase):
    ignored_columns: ClassVar[frozenset[str]] = frozenset(
        {
            # Identity is carried by `key`, never by `new`.
            "id",
            # Set by the backend SGE verification task, never by data diffs.
            "distributeur",
            "distributeur_verifie_at",
            # App-managed identifier (the data team owns pdl_identifier instead).
            "custom_identifier",
            # Joined-table subclass columns (pdl_electricite, pdl_gaznaturel,
            # pdl_rcu_rfu, pdl_gaz_hors_reseau, pdl_eau): not part of the v1
            # contract.
            "marque_modele",
            "date_mise_en_service",
            "volume_de_stockage",
            "distributeur_eau",
            "puissance_souscrite",
            "tarif",
            "est_communicant",
            "description_equipements",
            "consommation_annuelle_reference",
            "profil_consommation",
            "option_tarifaire",
            # Set by the backend GRDF sync, never by data diffs.
            "frequence_releve",
            "date_mes",
            "matricule_compteur",
            "donnees_ct_synced_at",
            "prestataire_reseau",
            "sous_station_associee",
        }
    )

    energy_class: PDLClassEnum | None = None
    type_energie: EnergyTypeEnum | None = None
    op_id: Siren9 | None = None
    pdl_identifier: str | None = None
    mandat_status: MandateStatusEnum | None = None
    position: PointHex | None = None
    description: str | None = None
    identifiant_contrat: str | None = None
    fournisseur: str | None = None
    date_debut_contrat: date | None = None
    date_fin_contrat: date | None = None
    unit: str | None = None
    # SourceDonneeEnum is intentionally open (new sources may appear) and the
    # column is a plain VARCHAR, so the value is not constrained here.
    source: str | None = None


class PdlDiffPayload(DiffPayloadBase):
    key: PdlKey
    new: PdlPatch | None = None
    old: PdlPatch | None = None


# --- distribution_pdl --------------------------------------------------------


class DistributionPdlKey(DiffKeyBase):
    id: UUID


class DistributionPdlPatch(DiffPatchBase):
    ignored_columns: ClassVar[frozenset[str]] = frozenset({"id"})

    pdl_id: UUID | None = None
    site_id: UUID | None = None
    batiment_id: UUID | None = None
    percentage: float | None = Field(None, ge=0, le=100)


class DistributionPdlDiffPayload(DiffPayloadBase):
    key: DistributionPdlKey
    new: DistributionPdlPatch | None = None
    old: DistributionPdlPatch | None = None


# --- consommation_pdl --------------------------------------------------------


class ConsommationPdlKey(DiffKeyBase):
    id: UUID


class ConsommationPdlPatch(DiffPatchBase):
    ignored_columns: ClassVar[frozenset[str]] = frozenset(
        {
            # Identity is carried by `key`, never by `new`.
            "id",
            # API-retrieved values and the arbitration fields they drive:
            # owned by the Enedis pipeline and the app's users.
            "consommation_api",
            "api_provider",
            "api_updated_at",
            "api_nature",
            "source_retenue",
            "motif",
            "motif_precision",
            "saisie_user_id",
            "saisie_user_name",
            "saisie_at",
            "selection_user_id",
            "selection_user_name",
            "selection_at",
        }
    )

    pdl_id: UUID | None = None
    annee: int | None = Field(None, ge=2020)
    mois: int | None = Field(None, ge=1, le=12)
    consommation: float | None = Field(None, ge=0)
    cout: float | None = Field(None, ge=0)


class ConsommationPdlDiffPayload(DiffPayloadBase):
    key: ConsommationPdlKey
    new: ConsommationPdlPatch | None = None
    old: ConsommationPdlPatch | None = None


# --- registry ----------------------------------------------------------------


@dataclass(frozen=True)
class DiffTableSpec:
    """Everything the consumer needs to validate one target table's payloads."""

    payload: type[DiffPayloadBase]
    patch: type[DiffPatchBase]

    @property
    def writable_columns(self) -> tuple[str, ...]:
        return self.patch.writable_columns()


#: ``table_name`` → payload contract, for the **app** tables the applier may
#: write. Tables outside this registry are ``unknown_table`` skips (visible in
#: the admin stats) rather than guesses.
#:
#: Not registered on purpose:
#: - ``organisme_public``: not in the current contract; a wrong OP write is
#:   high impact (its deletes cascade to sites and PDLs);
#: - ``adresse``: the app table is fed by the referentiel sync task, not by
#:   data diffs (the diff of the same name targets the data team's external
#:   table, see ``EXTERNAL_DIFF_TABLES``);
#: - ``rnb``: external table with no app counterpart (only ``batiment_rnb``).
TABLE_SPECS: dict[str, DiffTableSpec] = {
    "batiment": DiffTableSpec(BatimentDiffPayload, BatimentPatch),
    "batiment_rnb": DiffTableSpec(BatimentRnbDiffPayload, BatimentRnbPatch),
    "consommation_pdl": DiffTableSpec(ConsommationPdlDiffPayload, ConsommationPdlPatch),
    "distribution_pdl": DiffTableSpec(DistributionPdlDiffPayload, DistributionPdlPatch),
    "pdl": DiffTableSpec(PdlDiffPayload, PdlPatch),
    "site": DiffTableSpec(SiteDiffPayload, SitePatch),
    "site_parcelle": DiffTableSpec(SiteParcelleDiffPayload, SiteParcellePatch),
}

#: Table names of the data team's own (external) tables. Their diffs are allowed
#: in the inbox — ``unknown_table`` would be a lie — but their processing is a
#: separate machinery, out of the applier's scope: the consumer records
#: ``external_table`` instead of guessing a mapping onto an app table.
EXTERNAL_DIFF_TABLES: frozenset[str] = frozenset({"adresse", "rnb", "parcelle"})


@dataclass(frozen=True)
class ValidatedDiff:
    """A validated inbox row, ready for the applier.

    ``values`` and ``previous`` only contain the keys explicitly present in the
    payload: an explicit JSON ``null`` is present and means "write NULL", an
    absent key means "not part of this diff". Ignored columns never appear in
    either.
    """

    table_name: str
    diff_type: DataDiffTypeEnum
    key: dict[str, Any]
    values: dict[str, Any]
    previous: dict[str, Any]
    ignored_columns: frozenset[str]

    @property
    def is_delete(self) -> bool:
        return self.diff_type is DataDiffTypeEnum.delete


def _classify_validation_error(
    exc: ValidationError, table_name: str
) -> DiffPayloadError:
    """Map a Pydantic validation error to its ``skip_reason``.

    Unknown columns are distinguished from other malformed payloads so the
    writer contract can be fixed from the admin stats.
    """
    unknown: set[str] = set()
    missing_key = False
    details: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error["loc"])
        details.append(f"{loc or '<root>'}: {error['msg']}")
        if error["type"] == "data_diff_unknown_columns":
            unknown.update(error.get("ctx", {}).get("columns", ()))
        elif error["type"] == "missing" and (loc == "key" or loc.startswith("key.")):
            missing_key = True
    detail = "; ".join(details[:5])
    if unknown:
        return UnknownColumnError(table_name, unknown)
    if missing_key:
        return MissingKeyError(f"Missing key field(s): {detail}")
    return DiffPayloadError(f"Invalid payload: {detail}")


def load_diff_payload(
    *,
    table_name: str,
    diff_type: str,
    payload: Mapping[str, Any] | None,
) -> ValidatedDiff:
    """Validate one inbox row and return its applier-ready form.

    ``insert``/``update`` require ``new`` (except on link tables, which carry no
    values); ``delete`` only uses ``key`` — a ``new`` block in a delete payload
    is ignored. ``table_name`` must be an app table of ``TABLE_SPECS``: external
    tables (``EXTERNAL_DIFF_TABLES``) are accepted by the inbox but raise
    ``ExternalTableError`` rather than being applied to an app table. Raises a
    ``DiffPayloadError`` subclass for every contract violation.
    """
    if table_name in EXTERNAL_DIFF_TABLES:
        raise ExternalTableError(
            f"External table, handled by a separate pipeline: {table_name!r}"
        )

    spec = TABLE_SPECS.get(table_name)
    if spec is None:
        raise UnknownTableError(f"Unknown table_name: {table_name!r}")

    try:
        type_enum = DataDiffTypeEnum(diff_type)
    except ValueError as exc:
        raise DiffPayloadError(f"Unknown diff type: {diff_type!r}") from exc

    if not isinstance(payload, Mapping):
        raise DiffPayloadError("diff_payload must be a JSON object")

    try:
        parsed = spec.payload.model_validate(dict(payload))
    except ValidationError as exc:
        raise _classify_validation_error(exc, table_name) from exc

    key = {
        name: getattr(parsed.key, name)
        for name in type(parsed.key).model_fields
        if name in parsed.key.model_fields_set
    }
    if not key:
        raise MissingKeyError("Empty key object")

    values: dict[str, Any] = {}
    ignored: frozenset[str] = frozenset()
    if type_enum in (DataDiffTypeEnum.insert, DataDiffTypeEnum.update):
        if parsed.new is None:
            if spec.writable_columns:
                raise DiffPayloadError(
                    f"{type_enum.value} payload requires a 'new' object "
                    f"(writable columns: {', '.join(spec.writable_columns)})"
                )
        else:
            values = parsed.new.declared_values()
            ignored = parsed.new.ignored_present
            if not values and spec.writable_columns:
                raise DiffPayloadError(
                    f"{type_enum.value} payload has no writable value"
                )

    previous = parsed.old.declared_values() if parsed.old is not None else {}

    return ValidatedDiff(
        table_name=table_name,
        diff_type=type_enum,
        key=key,
        values=values,
        previous=previous,
        ignored_columns=ignored,
    )
