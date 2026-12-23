"""Service for importing sites and batiments from a CSV file.

The import replaces all data (sites + batiments) for each organisme public
present in the file. One CSV row per batiment.

Rows are grouped into sites by the composite key
(site_nom, site_adresse, site_code_postal), then into batiments
by site_source_id.

Format: separator `;`, based on the matched_results CSV format.
"""

import csv
from datetime import date
import io
import logging
import re
from typing import Any
import unicodedata
from uuid import UUID, uuid4

from fastapi import UploadFile
from geoalchemy2 import WKBElement
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.pattern import ENERGY_TYPE_TO_FORMAT_PATTERN, SIREN_PATTERN
from app.core.constants import SITE_IMPORT_FICHIER_MAX_OCTETS
from app.core.context import request_id_ctx
from app.core.settings import get_enedis_sge_settings
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.enums.source_donnee import SourceDonneeEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.exceptions.site_import import SiteImportValidationError
from app.models.armoire_eclairage import ArmoireEclairage
from app.models.batiment import Batiment, BatimentRNB
from app.models.organisme_public import OrganismePublic
from app.models.pdl import (
    PDL,
    PDLRCURFU,
    DistributionPDL,
    PDLElectricite,
    PDLGazNaturel,
    PDLOffNetwork,
)
from app.models.site import Site, SiteParcelle
from app.schemas.site_import import (
    SiteImportOpDetailErreurSchema,
    SiteImportOpDetailSchema,
    SiteImportResponse,
    SiteImportWarningSchema,
)
from app.services.adresse import get_or_create_adresses_bulk
from app.services.audit.helper import log_import_audit
from app.services.enedis_sync import defer_pdl_verification, is_prm_identifier
from app.services.organisme_public import get_op_name_by_id
from app.services.referentiel import (
    ParcelleEmprisesResult,
    compute_emprise_union_for_refs,
    fetch_parcelles_emprises_batch,
    fetch_rnb_emprises_batch,
)
from app.services.site import recompute_site_computed_fields
from app.services.site_climat import queue_site_climat_refresh


logger = logging.getLogger(__name__)

REQUIRED_COLUMNS = {
    "batiment_nom",
    "siren",
    "site_nom",
    "site_adresse",
    "site_code_postal",
}

# ---------------------------------------------------------------------------
# Usage principal : mapping display labels → enum values
# ---------------------------------------------------------------------------

# Mapping from normalized display label (lowercase, ascii, no emojis,
# spaces around slashes) → UsageBatimentEnum value.
USAGE_DISPLAY_TO_ENUM: dict[str, UsageBatimentEnum] = {
    "administratif et bureaux": UsageBatimentEnum.administratif,
    "alimentation en eau": UsageBatimentEnum.alimentation_eau,
    "autres": UsageBatimentEnum.autres,
    "autre etablissement scolaire / formation": UsageBatimentEnum.autre_etablissement_scolaire,
    "batiments d'usine et d'ateliers": UsageBatimentEnum.batiments_usine,
    "bibliotheque / mediatheque": UsageBatimentEnum.bibliotheque_mediatheque,
    "cimetiere et pompes funebres": UsageBatimentEnum.cimetiere,
    "college": UsageBatimentEnum.college,
    "commerce": UsageBatimentEnum.commerce,
    "lieux de culte": UsageBatimentEnum.cultuel,
    "cultuel": UsageBatimentEnum.cultuel,
    "ecoles (maternelle / primaire)": UsageBatimentEnum.ecole,
    "equipement culturel (theatre, musees, salle de spectacle...)": UsageBatimentEnum.equipement_culturel,
    "equipement de loisirs": UsageBatimentEnum.equipement_loisirs,
    "equipement sportif (hors piscines)": UsageBatimentEnum.equipement_sportif,
    "etablissement sanitaire (dont hopitaux)": UsageBatimentEnum.etablissements_sanitaires,
    # Label used before IS-2101, still present in older files.
    "etablissements sanitaires": UsageBatimentEnum.etablissements_sanitaires,
    "forces armees": UsageBatimentEnum.forces_armees,
    "gestion des dechets": UsageBatimentEnum.gestion_dechets,
    "logement": UsageBatimentEnum.logement_habitation,
    "lycee": UsageBatimentEnum.lycee,
    "mairie": UsageBatimentEnum.mairie,
    "medico-social (dont ehpad)": UsageBatimentEnum.medico_social,
    "petite enfance": UsageBatimentEnum.petite_enfance,
    "petite enfance (dont creche)": UsageBatimentEnum.petite_enfance,
    "piscine / centre aquatique": UsageBatimentEnum.piscine,
    "restauration collective": UsageBatimentEnum.restauration_collective,
    "salle des fetes / salle polyvalente": UsageBatimentEnum.salle_fetes_polyvalente,
    "salles serveurs et centres d'exploitation informatiques": UsageBatimentEnum.salles_serveurs_centres_exploitation_informatique,
    "centre de secours / pompiers": UsageBatimentEnum.secours_pompiers,
    "traitement des eaux residuaires": UsageBatimentEnum.traitement_eaux_residuaires,
    "universites et enseignement superieur": UsageBatimentEnum.universite_enseignement_superieur,
    # Values present in source files but absent from the official display
    # mapping → best-effort fallback to autres.
    "associatif": UsageBatimentEnum.autres,
    "centre technique": UsageBatimentEnum.autres,
}

# Mapping from CSV column name → (EnergyTypeEnum, PDLClassEnum, communicant_col, unit)
PDL_COLUMNS: list[dict[str, Any]] = [
    {
        "identifier_col": "N° compteur élec.",
        "communicant_col": "Compteur comm. (elec)",
        "type_energie": EnergyTypeEnum.electricite,
        "energy_class": PDLClassEnum.electricite,
        "unit": "kwh",
    },
    {
        "identifier_col": "N° compteur gaz",
        "communicant_col": "Compteur comm. (gaz)",
        "type_energie": EnergyTypeEnum.gaz_naturel,
        "energy_class": PDLClassEnum.gaz_naturel,
        "unit": "kwh",
    },
    {
        "identifier_col": "N° Réseau de chaleur urbain",
        "communicant_col": None,
        "type_energie": EnergyTypeEnum.rcu,
        "energy_class": PDLClassEnum.rcu_rfu,
        "unit": "kwh",
    },
    {
        "identifier_col": "N°  Réseau de froid urbain",
        "communicant_col": None,
        "type_energie": EnergyTypeEnum.rfu,
        "energy_class": PDLClassEnum.rcu_rfu,
        "unit": "kwh",
    },
    {
        "identifier_col": "N°  Bois (plaquettes, bûches)",
        "communicant_col": None,
        "type_energie": EnergyTypeEnum.bois_buches,
        "energy_class": PDLClassEnum.hors_reseau,
        "unit": "kwh",
    },
    {
        "identifier_col": "N°  Fioul, charbon et autres",
        "communicant_col": None,
        "type_energie": EnergyTypeEnum.fioul_domestique,
        "energy_class": PDLClassEnum.hors_reseau,
        "unit": "kwh",
    },
]

# Excel scientific-notation artifact (e.g. "2,3103E+13" from a French locale,
# "2.3103E+13" from an English one). Such values are lossy — the original
# digits are unrecoverable — so they must be rejected, never expanded.
SCIENTIFIC_NOTATION_RE = re.compile(r"^\d+([.,]\d+)?[eE][+-]?\d+$")

# Whitespace variants Excel uses as thousand separators inside numeric cells
# (regular space, NBSP, narrow NBSP).
_IDENTIFIER_WHITESPACE_RE = re.compile("[ \u00a0\u202f]")

# RNB identifiers are 12-character codes ("W3FXS2EB38EM") and the
# `batiment_rnb.rnb_id` column is a String(15): an identifier that does not fit
# cannot be stored and would abort the whole OP import (one DELETE+INSERT
# transaction per OP), so over-long values are rejected with a visible warning
# instead. Guarded against the model by a unit test.
RNB_ID_MAX_LENGTH = 15


def _remove_emojis(text: str) -> str:
    """Remove emoji characters from *text*."""
    emoji_pattern = re.compile(
        "["
        "\U0001f600-\U0001f64f"  # emoticons
        "\U0001f300-\U0001f5ff"  # symbols & pictographs
        "\U0001f680-\U0001f6ff"  # transport & map
        "\U0001f1e0-\U0001f1ff"  # flags
        "\U00002702-\U000027b0"  # dingbats
        "\U000024c2-\U0001f251"  # misc symbols
        "\U0001f900-\U0001f9ff"  # supplemental symbols
        "\U0001fa00-\U0001fa6f"  # chess symbols
        "\U0001fa70-\U0001faff"  # symbols extended-A
        "\U00002600-\U000026ff"  # misc symbols
        "\U0000fe00-\U0000fe0f"  # variation selectors
        "]+",
        flags=re.UNICODE,
    )
    return emoji_pattern.sub("", text).strip()


def _normalize_usage_label(label: str) -> str:
    """Normalize a usage display label for dictionary lookup.

    Steps:
    1. Remove emojis.
    2. NFKD-normalize (decompose accents).
    3. Drop combining diacritical marks → plain ascii.
    4. Lowercase.
    5. Normalize slashes: ``a/b`` → ``a / b``.
    6. Collapse whitespace.
    """
    label = _remove_emojis(label)
    label = unicodedata.normalize("NFKD", label)
    label = "".join(c for c in label if not unicodedata.combining(c))
    label = label.lower()
    label = re.sub(r"\s*/\s*", " / ", label)
    label = re.sub(r"\s+", " ", label).strip()
    return label


def _parse_usage_from_typologie(value: str | None, context: str = "") -> str | None:
    """Convert a *Typologie* display value to a ``UsageBatimentEnum`` member.

    Returns the enum value (string) on success, ``None`` otherwise.
    """
    if not value or not value.strip():
        return None
    normalized = _normalize_usage_label(value)
    if not normalized:
        return None
    enum_value = USAGE_DISPLAY_TO_ENUM.get(normalized)
    if enum_value is None:
        ctx = f" pour {context}" if context else ""
        logger.warning(
            "Typologie non reconnue%s: '%s' (normalisé: '%s')",
            ctx,
            value,
            normalized,
        )
        return None
    # Safety: validate that the mapped value is a real enum member.
    try:
        UsageBatimentEnum(enum_value)
        return enum_value
    except ValueError:
        logger.warning(
            "Valeur enum invalide dans le mapping pour '%s': '%s'", value, enum_value
        )
        return None


# ---------------------------------------------------------------------------
# Low-level parsers
# ---------------------------------------------------------------------------

_BOOL_TRUE_VALUES = frozenset({"1", "true", "vrai", "oui", "yes", "y", "t"})
_BOOL_FALSE_VALUES = frozenset({"0", "false", "faux", "non", "no", "n", "f"})


def _parse_bool(value: str | bool | int | None) -> bool | None:
    """Parse a boolean-like CSV value.

    The value is normalized by removing emojis (e.g. ``"✅ Oui"``), accents,
    case and surrounding whitespace before being matched against the common
    boolean spellings found in CSV exports:

    - true: ``true``, ``vrai``, ``oui``, ``yes``, ``y``, ``t``, ``1``
    - false: ``false``, ``faux``, ``non``, ``no``, ``n``, ``f``, ``0``

    Float-formatted ``0``/``1`` (``"0.0"``, ``"1,0"``) are also accepted.
    Unknown or empty values return ``None``.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value

    text = _remove_emojis(str(value))
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"\s+", " ", text).strip().lower()

    if text in _BOOL_TRUE_VALUES:
        return True
    if text in _BOOL_FALSE_VALUES:
        return False

    # Tolerate float-formatted 0/1 (e.g. Excel CSV exports).
    numeric_text = text.replace(",", ".")
    try:
        numeric = float(numeric_text)
    except ValueError:
        return None
    if numeric == 0:
        return False
    if numeric == 1:
        return True
    return None


def _parse_float(value: str | None) -> float | None:
    """Parse a surface value, rounded to 2 decimal places. 0 → NULL."""
    if not value:
        return None
    try:
        f = round(float(value.strip()), 2)
        if f == 0:
            return None
        return f
    except ValueError, TypeError:
        return None


def _parse_int(value: str | None) -> int | None:
    if not value:
        return None
    try:
        return int(float(value.strip()))
    except ValueError, TypeError:
        return None


def _parse_date(value: str | None) -> date | None:
    if not value or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError, TypeError:
        logger.warning("Could not parse date: '%s'", value)
        return None


def _first_non_empty(values: list[Any]) -> Any:
    for v in values:
        if v is not None and v != "":
            return v
    return None


def _validate_usage_principal(value: str | None, context: str = "") -> str | None:
    if not value:
        return None
    try:
        UsageBatimentEnum(value)
        return value
    except ValueError:
        ctx = f" pour {context}" if context else ""
        logger.warning(
            "Usage principal invalide%s: '%s'. Valeurs acceptées: %s",
            ctx,
            value,
            [e.value for e in UsageBatimentEnum],
        )
        return None


def parse_csv(file_content: bytes) -> list[dict[str, str]]:
    text = file_content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    rows = []
    for row in reader:
        # A data row with more values than the header would otherwise be parsed
        # with a `None` key and blow up below (500). This happens when a cell
        # holding ';' (several RNB ids, parcelles or PDLs) is not quoted.
        if None in row:
            raise SiteImportValidationError(
                "Fichier CSV invalide : une ligne contient plus de valeurs que "
                "de colonnes. Les cellules contenant des valeurs séparées par "
                "';' doivent être entourées de guillemets (\") dans le fichier."
            )
        cleaned = {
            key.strip(): value.strip() if value else "" for key, value in row.items()
        }
        if any(v for v in cleaned.values()):
            rows.append(cleaned)
    if not rows:
        raise SiteImportValidationError(
            "Le fichier CSV est vide ou ne contient aucune ligne valide."
        )
    return rows


def validate_columns(columns: set[str]) -> None:
    missing = REQUIRED_COLUMNS - columns
    if missing:
        raise SiteImportValidationError(
            f"Colonnes obligatoires manquantes : {', '.join(sorted(missing))}"
        )


def validate_import_file_size_or_raise(size: int) -> None:
    """Raise 422 when an uploaded CSV exceeds the import size budget.

    Lives in the service (rather than in a route) so the JWT route
    (``POST /api/v1/sites/import``) and its partner counterpart
    (``POST /api/partner/v1/sites/import``) enforce the exact same limit.
    """
    if size > SITE_IMPORT_FICHIER_MAX_OCTETS:
        raise SiteImportValidationError(
            f"Fichier trop volumineux ({size} octets). "
            f"Taille maximale autorisée : {SITE_IMPORT_FICHIER_MAX_OCTETS} octets "
            f"({SITE_IMPORT_FICHIER_MAX_OCTETS / (1024 * 1024):g} Mo)."
        )


async def read_import_upload(file: UploadFile) -> bytes:
    """Read an uploaded CSV, enforcing the size budget before buffering it.

    The multipart parser already knows the declared size (``file.size``), so an
    oversized upload is rejected without being read into memory. The content is
    then re-checked for the odd client that streams without a known size, so the
    budget stays authoritative whatever the upload path.
    """
    if file.size is not None:
        validate_import_file_size_or_raise(file.size)
    content = await file.read()
    validate_import_file_size_or_raise(len(content))
    return content


def _split_semicolon_values(value: str) -> list[str]:
    """Split a CSV cell holding ';'-separated values into individual parts.

    Several import cells may hold multiple values separated by ``;``:
    ``rnb_id`` / ``rnb_id_retenu`` / ``cand_rnb_id`` (several RNB
    identifiers), ``reference_cadastrale`` / ``reference_cadastrale_resolved``
    (several cadastral references) and the ``N°`` PDL columns (several PDL
    identifiers). Each non-empty part is trimmed and returned individually.
    """
    return [part.strip() for part in value.split(";") if part.strip()]


def merge_batiment_rows(rows: list[dict[str, str]]) -> dict[str, Any]:
    """Merge multiple CSV rows that share the same site_source_id into one batiment.

    For fields that exist in both a user-entered and a BDNB-enriched column, the
    user-entered value takes priority and the BDNB-enriched column is only used as
    a fallback when the user column is empty.
    """
    merged: dict[str, Any] = {}

    merged["nom"] = _first_non_empty([r.get("batiment_nom", "") for r in rows]) or ""

    # --- usage_principal ---
    # Priority: 1) Typologie bâtiment  2) BDNB-enriched usage_principal
    typologie_raw = _first_non_empty([r.get("Typologie bâtiment", "") for r in rows])
    usage_from_typologie = _parse_usage_from_typologie(
        typologie_raw, context=f"bâtiment {merged['nom']}"
    )
    if usage_from_typologie is not None:
        merged["usage_principal"] = usage_from_typologie
    else:
        # Fall back to old behaviour: BDNB-enriched usage_principal column
        usage_data = _first_non_empty([r.get("usage_principal", "") for r in rows])
        if usage_data:
            raw_usage = usage_data.strip()
            merged["usage_principal"] = _validate_usage_principal(
                raw_usage, context=f"bâtiment {merged['nom']}"
            )
            if merged["usage_principal"] is None:
                merged["_raw_usage_principal"] = raw_usage
        if merged.get("usage_principal") is None and typologie_raw:
            # The user-facing typologie value takes precedence over an
            # invalid BDNB value in the import warning.
            merged["_raw_usage_principal"] = typologie_raw.strip()

    # --- annee_construction ---
    # User-entered "Année de construction" first, then BDNB-enriched fallback
    annee_input = _first_non_empty([r.get("Année de construction", "") for r in rows])
    if annee_input:
        merged["annee_construction"] = _parse_int(annee_input)
    else:
        annee_bdnb = _first_non_empty([r.get("annee_construction", "") for r in rows])
        merged["annee_construction"] = _parse_int(annee_bdnb)

    # --- surface_plancher and its source ---
    # User-entered "Surface plancher (m²)" first, then BDNB-enriched fallback.
    # The source must follow the same branch as the retained value: a surface
    # typed by the agent is always 'utilisateur', whatever the file's optional
    # source_surface_plancher column says. That column (filled by the data
    # team with urbs/operat/bdnb) only describes the enriched fallback, so any
    # absent, empty or unrecognized value there falls back to 'utilisateur'.
    # A row without any usable surface gets no source at all.
    surf_input = _first_non_empty([r.get("Surface plancher (m²)", "") for r in rows])
    if surf_input:
        merged["surface_plancher"] = _parse_float(surf_input)
        merged["source_surface_plancher"] = SourceDonneeEnum.utilisateur.value
    else:
        surf_bdnb = _first_non_empty([r.get("surface_plancher", "") for r in rows])
        merged["surface_plancher"] = _parse_float(surf_bdnb)
        source_raw = _first_non_empty(
            [r.get("source_surface_plancher", "") for r in rows]
        )
        source_norm = str(source_raw).strip().lower() if source_raw is not None else ""
        merged["source_surface_plancher"] = (
            source_norm
            if source_norm in {s.value for s in SourceDonneeEnum}
            else SourceDonneeEnum.utilisateur.value
        )

    if merged["surface_plancher"] is None:
        merged["source_surface_plancher"] = None

    # --- est_chauffe_refroidi ---
    # User-entered "Chauffé / refroidi" only: None (not filled in) when it is
    # empty or unknown. The BDNB-enriched column is deliberately ignored, it
    # carried a "no" by default that stood for "unknown" (455 872 buildings in
    # production), the very thing the three-valued field tells apart.
    chauf_input = _first_non_empty([r.get("Chauffé / refroidi", "") for r in rows])
    merged["est_chauffe_refroidi"] = _parse_bool(chauf_input) if chauf_input else None

    # --- id_bdnb (BDNB-enriched only) ---
    merged["id_bdnb"] = _first_non_empty([r.get("id_bdnb", "") for r in rows]) or None

    # --- siren_proprietaire ---
    # User-entered "proprietaire_batiment" first, then BDNB-enriched fallback
    siren_prop = _first_non_empty([r.get("proprietaire_batiment", "") for r in rows])
    if not siren_prop:
        siren_prop = _first_non_empty([r.get("siren_proprietaire", "") for r in rows])
    merged["siren_proprietaire"] = siren_prop or None

    # --- siren_occupant ---
    # User-entered "occupant" first, then BDNB-enriched fallback
    siren_occ = _first_non_empty([r.get("occupant", "") for r in rows])
    if not siren_occ:
        siren_occ = _first_non_empty([r.get("siren_occupant", "") for r in rows])
    merged["siren_occupant"] = siren_occ or None

    # --- est_occupation_totale (BDNB-enriched only, no input fallback) ---
    merged["est_occupation_totale"] = _parse_bool(
        _first_non_empty([r.get("est_occupation_totale", "") for r in rows])
    )

    # --- emprise is no longer parsed from CSV input ---
    # Emprise is now computed from the RNB/parcelle data fetched from the referentiel

    # --- adresse_principale_id ---
    # Use "ban_result_id_resolved": the BAN key (cle_interop_ban) the import algo
    # has already arbitrated from the user-entered address — user-geocoded, resolved
    # to a full key, empty when nothing resolvable. Resolved downstream by
    # get_or_create_adresses_bulk.
    merged["adresse_principale_id_data"] = (
        _first_non_empty([r.get("ban_result_id_resolved", "") for r in rows]) or None
    )

    # --- Import fields ---
    merged["adresse_label_import"] = (
        _first_non_empty([r.get("bat_adresse", "") for r in rows]) or None
    )
    merged["code_postal_import"] = (
        _first_non_empty([r.get("bat_code_postal", "") for r in rows]) or None
    )
    merged["nom_commune_import"] = (
        _first_non_empty([r.get("commune", "") for r in rows]) or None
    )

    # --- RNB fields ---
    # rnbs_import: aggregate all unique rnb_id values across merged rows
    rnb_id_set: set[str] = set()
    for r in rows:
        val = r.get("rnb_id", "").strip()
        if val:
            rnb_id_set.add(val)
    merged["rnbs_import"] = "\n".join(sorted(rnb_id_set)) if rnb_id_set else None

    # rnb_id_retenu: aggregate all unique resolved candidate RNB IDs.
    # The source column was renamed from `cand_rnb_id` to `rnb_id_retenu`;
    # both names are accepted, the new one taking precedence per row when
    # both are present (legacy fallback when the new column is empty).
    # A cell may hold several identifiers separated by ';' (the data team
    # lists every RNB id retained for the building), so each part is stored
    # as its own BatimentRNB association. Identifiers that cannot fit in the
    # `batiment_rnb.rnb_id` column are rejected here and reported as warnings
    # by the caller: storing one would abort the whole OP import.
    rnb_resolved_set: set[str] = set()
    rejected_rnb_ids: list[str] = []
    for r in rows:
        val = r.get("rnb_id_retenu", "").strip() or r.get("cand_rnb_id", "").strip()
        for rnb_id in _split_semicolon_values(val):
            if len(rnb_id) > RNB_ID_MAX_LENGTH:
                if rnb_id not in rejected_rnb_ids:
                    rejected_rnb_ids.append(rnb_id)
                logger.warning(
                    "Identifiant RNB trop long ignoré pour le bâtiment '%s': '%s'",
                    merged["nom"],
                    rnb_id,
                )
                continue
            rnb_resolved_set.add(rnb_id)
    merged["_rnb_id_retenu"] = rnb_resolved_set
    merged["_rnb_ids_rejetes"] = rejected_rnb_ids

    # --- HPE fields ---
    # User-entered "HPE" first, then BDNB-enriched fallback
    niveau_hpe = _first_non_empty([r.get("HPE", "") for r in rows])
    if not niveau_hpe:
        niveau_hpe = _first_non_empty([r.get("niveau_hpe", "") for r in rows])
    merged["niveau_hpe"] = (
        niveau_hpe.strip() if niveau_hpe and niveau_hpe.strip() else "non_renseigne"
    )

    # User-entered "HPE — Réf. audit" first, then BDNB-enriched fallback
    ref_audit = _first_non_empty([r.get("HPE — Réf. audit", "") for r in rows])
    if not ref_audit:
        ref_audit = _first_non_empty([r.get("reference_audit", "") for r in rows])
    merged["reference_audit"] = ref_audit or None

    merged["date_realisation_audit"] = _parse_date(
        _first_non_empty([r.get("HPE — Date audit", "") for r in rows])
    )
    merged["date_envisagee_atteinte_hpe"] = _parse_date(
        _first_non_empty([r.get("HPE — Date visée", "") for r in rows])
    )
    merged["date_atteinte_hpe"] = _parse_date(
        _first_non_empty([r.get("HPE — Date atteinte", "") for r in rows])
    )

    return merged


def _partition_parcelle_refs(
    resolved_refs: set[str],
    known_refs: set[str],
    failed_refs: set[str],
) -> tuple[list[str], list[tuple[str, str]]]:
    """Partition resolved cadastral references into definitive and rejected.

    Only references confirmed by the parcelle referentiel become definitive
    (``SiteParcelle`` rows); everything else is buffered (``parcelles_import``)
    with an explanatory message (fail-closed: a reference whose referentiel
    lookup failed is buffered too).

    Returns:
        (valid_refs sorted, rejects as (ref, message) sorted by ref)
    """
    valid: list[str] = []
    rejects: list[tuple[str, str]] = []
    for ref in sorted(resolved_refs):
        if ref in known_refs:
            valid.append(ref)
        elif ref in failed_refs:
            rejects.append(
                (
                    ref,
                    f"Parcelle non vérifiée (référentiel indisponible): '{ref}'"
                    " — conservée en donnée tampon uniquement.",
                )
            )
        else:
            rejects.append(
                (
                    ref,
                    f"Parcelle inconnue du référentiel: '{ref}'"
                    " — conservée en donnée tampon uniquement.",
                )
            )
    return valid, rejects


def _clean_pdl_identifier(raw: str, type_energie: EnergyTypeEnum) -> str:
    """Clean a PDL identifier from CSV input.

    For electricite and gaz_naturel, numeric identifiers may carry Excel
    formatting artifacts in CSV cells: a float ``.0`` suffix
    (``50002407698710.0``) and/or thousand-separator spaces
    (``231 421 128 402 44``, possibly NBSP/narrow-NBSP). Both are removed
    only when the result is purely numeric, so free-form alphanumeric
    identifiers are never altered. All values remain strings.
    """
    if type_energie in (EnergyTypeEnum.electricite, EnergyTypeEnum.gaz_naturel):
        candidate = _IDENTIFIER_WHITESPACE_RE.sub("", raw)
        if candidate.isdigit():
            return candidate
        # Strip trailing ".0" (float formatting in CSV)
        if candidate.endswith(".0") and candidate[:-2].isdigit():
            return candidate[:-2]
    return raw


def _validate_pdl_identifier(cleaned: str, type_energie: EnergyTypeEnum) -> str | None:
    """Validate a cleaned PDL identifier from CSV input.

    Returns a user-facing rejection message, or None when the identifier
    is acceptable. Scientific-notation artifacts are rejected for every
    energy type: the original digits are unrecoverable, so expanding them
    would fabricate a plausible but wrong identifier. Electricite and gaz
    identifiers must additionally match the same format pattern enforced
    by the manual-creation API.
    """
    if SCIENTIFIC_NOTATION_RE.match(cleaned):
        return (
            f"Identifiant PDL en notation scientifique: '{cleaned}' — PDL "
            "ignoré. Reformatez la colonne en nombre entier ou texte dans "
            "Excel avant l'export CSV."
        )
    pattern = ENERGY_TYPE_TO_FORMAT_PATTERN.get(type_energie)
    if pattern and not re.match(pattern, cleaned):
        return f"Identifiant PDL invalide: '{cleaned}' — PDL ignoré."
    return None


def _collect_pdl_data(
    rows: list[dict[str, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract PDL data from the rows of a single batiment (grouped by source_id).

    Each CSV row can contain up to 6 PDL columns (one per energy type), and
    each cell may hold several identifiers separated by ``;``.
    All values should be treated as strings.
    Returns a tuple ``(pdls, rejects)``:
    - pdls: list of dicts with keys type_energie, energy_class,
      pdl_identifier, est_communicant, unit;
    - rejects: list of dicts with keys type_energie, raw, message for
      identifiers refused by :func:`_validate_pdl_identifier`, deduplicated
      by (type_energie, raw).
    """
    pdls: list[dict[str, Any]] = []
    rejects: list[dict[str, Any]] = []
    rejected_keys: set[tuple[EnergyTypeEnum, str]] = set()

    # Collect identifiers per energy type across all merged rows (deduplicate)
    seen: dict[EnergyTypeEnum, set[str]] = {}
    communicant_flags: dict[EnergyTypeEnum, bool | None] = {}

    for pdl_col in PDL_COLUMNS:
        type_energie = pdl_col["type_energie"]
        identifier_col = pdl_col["identifier_col"]
        communicant_col = pdl_col.get("communicant_col")

        identifiers: set[str] = set()
        est_communicant: bool | None = None

        for row in rows:
            val = row.get(identifier_col, "").strip()
            if val:
                # A cell may hold several identifiers separated by ';'.
                # Each part is cleaned and validated independently: a single
                # invalid identifier only rejects itself, not its neighbours.
                cell_has_accepted = False
                for part in _split_semicolon_values(val):
                    cleaned = _clean_pdl_identifier(part, type_energie)
                    rejection = _validate_pdl_identifier(cleaned, type_energie)
                    if rejection is not None:
                        if (type_energie, cleaned) not in rejected_keys:
                            rejected_keys.add((type_energie, cleaned))
                            rejects.append(
                                {
                                    "type_energie": type_energie,
                                    "raw": cleaned,
                                    "message": rejection,
                                }
                            )
                        continue
                    identifiers.add(cleaned)
                    cell_has_accepted = True

                if not cell_has_accepted:
                    # Legacy behaviour kept for single-value cells: when every
                    # identifier of the cell is rejected, the row's est_communicant
                    # value is not parsed.
                    continue

            if communicant_col:
                comm_val = row.get(communicant_col, "").strip()
                parsed_communicant = _parse_bool(comm_val)
                if parsed_communicant is not None:
                    est_communicant = parsed_communicant
                # If value is present but unrecognized, keep previous/None

        if identifiers:
            seen[type_energie] = identifiers
            communicant_flags[type_energie] = est_communicant

    for type_energie, identifiers in seen.items():
        for identifier in identifiers:
            pdl_def = next(p for p in PDL_COLUMNS if p["type_energie"] == type_energie)
            pdls.append(
                {
                    "type_energie": type_energie,
                    "energy_class": pdl_def["energy_class"],
                    "pdl_identifier": identifier,
                    "est_communicant": (
                        communicant_flags.get(type_energie)
                        if pdl_def.get("communicant_col")
                        else None
                    ),
                    "unit": pdl_def["unit"],
                }
            )

    return pdls, rejects


async def import_sites_from_csv(
    db: AsyncSession, file_content: bytes
) -> SiteImportResponse:
    # 0. Reject an oversized upload before doing any work
    validate_import_file_size_or_raise(len(file_content))

    # 1. Parse CSV
    rows = parse_csv(file_content)

    # 2. Validate columns
    if rows:
        validate_columns(set(rows[0].keys()))

    # 3. Group by siren → (site_nom, site_adresse, site_code_postal) → site_source_id
    siren_groups: dict[
        str, dict[tuple[str, str, str], dict[str, list[dict[str, str]]]]
    ] = {}
    for row in rows:
        siren = row.get("siren", "").strip()
        site_nom = row.get("site_nom", "").strip()
        site_adresse = row.get("site_adresse", "").strip()
        site_code_postal = row.get("site_code_postal", "").strip()
        site_source_id = row.get("site_source_id", "").strip()

        if not siren:
            continue

        site_key = (site_nom, site_adresse, site_code_postal)
        siren_groups.setdefault(siren, {}).setdefault(site_key, {}).setdefault(
            site_source_id if site_source_id else "__no_source_id__", []
        ).append(row)

    # 4. Process each OP
    details: list[SiteImportOpDetailSchema] = []
    total_sites_crees = 0
    total_batiments_crees = 0
    total_sites_supprimes = 0
    total_batiments_supprimes = 0
    total_pdls_crees = 0
    total_pdls_supprimes = 0
    global_warnings: list[SiteImportWarningSchema] = []
    error_details: list[SiteImportOpDetailErreurSchema] = []
    import_id = _import_audit_id()

    for siren, site_groups in siren_groups.items():
        # A SIREN that does not even look like one (the data team sometimes
        # falls back to the owner's name, e.g. "Etat") can never match an OP:
        # report it explicitly instead of the misleading "OP introuvable".
        if not re.match(SIREN_PATTERN, siren):
            logger.warning("SIREN invalide '%s' dans le fichier, ignoré.", siren)
            global_warnings.append(
                SiteImportWarningSchema(
                    op_id=siren,
                    message=(
                        f"SIREN invalide: '{siren}' — lignes ignorées. "
                        "La colonne siren doit contenir un SIREN à 9 chiffres."
                    ),
                )
            )
            continue

        try:
            # The OP name is resolved before the import so that a failure of
            # the lookup can never follow a committed import (the OP would be
            # counted both as imported and as failed).
            op_name = await get_op_name_by_id(db, siren)
            op_detail = await _import_for_op(db, siren, site_groups)
        except Exception as exc:
            logger.exception("Échec de l'import pour l'OP %s", siren)
            error_details.append(
                SiteImportOpDetailErreurSchema(
                    op_id=siren, erreur=f"Échec de l'import pour l'OP {siren}: {exc}"
                )
            )
            # No DB lookup here: the session may be mid-rollback after the failure.
            await log_import_audit(
                import_id=import_id,
                op_id=siren,
                op_name=None,
                new_values={},
                erreur=f"{type(exc).__name__}: {exc}",
            )
            continue

        if op_detail is None:
            global_warnings.append(
                SiteImportWarningSchema(
                    op_id=siren,
                    message=f"OP {siren} introuvable en base, ignoré.",
                )
            )
            continue

        details.append(op_detail)
        total_sites_crees += op_detail.sites_crees
        total_batiments_crees += op_detail.batiments_crees
        total_sites_supprimes += op_detail.sites_supprimes
        total_batiments_supprimes += op_detail.batiments_supprimes
        total_pdls_crees += op_detail.pdls_crees
        total_pdls_supprimes += op_detail.pdls_supprimes
        # Audit writes never raise (own session, errors swallowed and logged).
        await log_import_audit(
            import_id=import_id,
            op_id=siren,
            op_name=op_name,
            new_values=_import_audit_values(op_detail),
        )

    return SiteImportResponse(
        ops_traites=len(details),
        sites_crees=total_sites_crees,
        batiments_crees=total_batiments_crees,
        sites_supprimes=total_sites_supprimes,
        batiments_supprimes=total_batiments_supprimes,
        pdls_crees=total_pdls_crees,
        pdls_supprimes=total_pdls_supprimes,
        details=details,
        avertissements=global_warnings,
        ops_en_erreur=error_details,
    )


def _import_audit_id() -> UUID:
    """Id shared by the audit events of one imported file: the request id of
    the upload, else a fresh UUID (CLI or tests without a request context)."""
    return request_id_ctx.get() or uuid4()


def _import_audit_values(op_detail: SiteImportOpDetailSchema) -> dict[str, int]:
    """Volumes written for one OP, as stored in its IMPORT audit event."""
    values = op_detail.model_dump(exclude={"op_id", "avertissements"})
    values["avertissements"] = len(op_detail.avertissements)
    return values


def _make_warning(
    op_id: str,
    message: str,
    site_nom: str | None = None,
    batiment_nom: str | None = None,
    champ: str | None = None,
) -> SiteImportWarningSchema:
    return SiteImportWarningSchema(
        op_id=op_id,
        site_nom=site_nom,
        batiment_nom=batiment_nom,
        champ=champ,
        message=message,
    )


async def _create_pdl_for_import(
    db: AsyncSession,
    siren: str,
    batiment_ids: list[Any],
    pdl_data: dict[str, Any],
) -> PDL | None:
    """Create a single PDL from import data and link it to one or more batiments.

    When a PDL is shared between multiple batiments (same pdl_identifier appears
    in several CSV rows with different source_ids), a single PDL record is
    created with one DistributionPDL row per batiment.

    Args:
        db: Database session.
        siren: OP SIREN.
        batiment_ids: List of batiment UUIDs to link the PDL to.
        pdl_data: Dict with keys: type_energie, energy_class, pdl_identifier,
                  est_communicant (optional), unit.

    Returns:
        The created PDL or None if creation failed silently.
    """
    try:
        type_energie = pdl_data["type_energie"]
        energy_class = pdl_data["energy_class"]
        pdl_identifier = pdl_data["pdl_identifier"]
        unit = pdl_data.get("unit", "kwh")

        if energy_class == PDLClassEnum.electricite:
            pdl = PDLElectricite(
                id=uuid4(),
                op_id=siren,
                type_energie=type_energie,
                energy_class=energy_class,
                pdl_identifier=pdl_identifier,
                unit=unit,
                mandat_status=MandateStatusEnum.not_applicable,
                est_communicant=bool(pdl_data.get("est_communicant", False)),
            )
        elif energy_class == PDLClassEnum.gaz_naturel:
            pdl = PDLGazNaturel(
                id=uuid4(),
                op_id=siren,
                type_energie=type_energie,
                energy_class=energy_class,
                pdl_identifier=pdl_identifier,
                unit=unit,
                mandat_status=MandateStatusEnum.not_applicable,
                est_communicant=bool(pdl_data.get("est_communicant", False)),
            )
        elif energy_class == PDLClassEnum.rcu_rfu:
            pdl = PDLRCURFU(
                id=uuid4(),
                op_id=siren,
                type_energie=type_energie,
                energy_class=energy_class,
                pdl_identifier=pdl_identifier,
                unit=unit,
                mandat_status=MandateStatusEnum.not_applicable,
            )
        elif energy_class == PDLClassEnum.hors_reseau:
            pdl = PDLOffNetwork(
                id=uuid4(),
                op_id=siren,
                type_energie=type_energie,
                energy_class=energy_class,
                pdl_identifier=pdl_identifier,
                unit=unit,
                mandat_status=MandateStatusEnum.not_applicable,
            )
        else:
            logger.warning("Classe PDL inconnue: %s", energy_class)
            return None

        db.add(pdl)
        await db.flush()

        # Create DistributionPDL for each batiment sharing this PDL.
        # When shared, split 100% equally across batiments.
        from app.models.batiment import Batiment as BatimentModel

        share = 100.0 / len(batiment_ids)

        for batiment_id in batiment_ids:
            bat_result = await db.execute(
                select(BatimentModel.site_id).where(BatimentModel.id == batiment_id)
            )
            bat_row = bat_result.first()
            if bat_row is None:
                logger.warning("Batiment %s introuvable pour le lien PDL", batiment_id)
                continue
            site_id = bat_row[0]

            db.add(
                DistributionPDL(
                    pdl_id=pdl.id,
                    site_id=site_id,
                    batiment_id=batiment_id,
                    percentage=share,
                )
            )
        await db.flush()

        return pdl

    except Exception:
        logger.exception(
            "Échec de la création du PDL %s pour l'OP %s",
            pdl_data.get("pdl_identifier", "?"),
            siren,
        )
        return None


async def _defer_import_pdl_verifications(pdl_ids: list[UUID], siren: str) -> int:
    """Queue the Enedis verification of the electricity PRM PDLs of an import.

    Same hook as ``create_new_pdl``: the worker task fills the computed
    ``distributeur``/``est_communicant`` fields (the import only stores the
    declarative ``est_communicant``). Called after the import commit so a rolled
    back import never queues jobs for rows that do not exist. Jobs are
    staggered like the admin sweep to smooth the SGE call rate;
    ``defer_pdl_verification`` never raises. Returns the number of jobs queued.
    """
    spacing = get_enedis_sge_settings().sync_defer_spacing_seconds
    deferred = 0
    for index, pdl_id in enumerate(pdl_ids):
        if await defer_pdl_verification(
            pdl_id, siren, schedule_in_seconds=index * spacing
        ):
            deferred += 1
    return deferred


async def _import_for_op(
    db: AsyncSession,
    siren: str,
    site_groups: dict[tuple[str, str, str], dict[str, list[dict[str, str]]]],
) -> SiteImportOpDetailSchema | None:
    # a. Verify OP exists
    op_result = await db.execute(
        select(OrganismePublic).where(OrganismePublic.id == siren)
    )
    op = op_result.scalars().first()

    if op is None:
        logger.warning("OP %s introuvable en base, ignoré.", siren)
        return None

    try:
        # b. Count the existing batiments + sites (they are deleted in d, once
        # nothing else needs to wait on the referentiel)
        # COUNT direct : charger les entités (et leurs colonnes dérivées) juste
        # pour les compter coûterait cher sur un OP de plusieurs milliers de
        # bâtiments.
        count_bat_stmt = (
            select(func.count())
            .select_from(Batiment)
            .join(Site, Batiment.site_id == Site.id)
            .where(Site.op_id == siren)
        )
        batiments_supprimes = await db.scalar(count_bat_stmt) or 0

        count_site_stmt = (
            select(func.count()).select_from(Site).where(Site.op_id == siren)
        )
        sites_supprimes = await db.scalar(count_site_stmt) or 0

        # Count existing PDLs before deletion. Water meters are left out: they
        # are kept (see d), so they are not part of what the import replaces.
        count_pdl_stmt = (
            select(func.count())
            .select_from(PDL)
            .where(PDL.op_id == siren, PDL.energy_class != PDLClassEnum.eau)
        )
        pdls_supprimes = await db.scalar(count_pdl_stmt) or 0
        eau_identifiers = set(
            (
                await db.execute(
                    select(PDL.pdl_identifier).where(
                        PDL.op_id == siren, PDL.energy_class == PDLClassEnum.eau
                    )
                )
            ).scalars()
        )
        eau_conserves = len(eau_identifiers)

        # c. Collect all unique adresse keys and pre-compute sites_meta
        all_adresse_keys: set[str] = set()
        sites_meta: list[dict[str, Any]] = []
        warnings: list[SiteImportWarningSchema] = []

        for site_key, batiment_groups in site_groups.items():
            all_site_rows = [
                row
                for source_groups in batiment_groups.values()
                for row in source_groups
            ]

            batiments_data: list[dict[str, Any]] = []
            batiments_source_ids: list[str] = []
            for source_id, rows_list in batiment_groups.items():
                merged = merge_batiment_rows(rows_list)
                batiments_data.append(merged)
                batiments_source_ids.append(
                    source_id if source_id != "__no_source_id__" else ""
                )

            for bd in batiments_data:
                adr = bd.get("adresse_principale_id_data")
                if adr:
                    all_adresse_keys.add(adr)

            bat_adr_set: set[str] = set()
            for bd in batiments_data:
                adr = bd.get("adresse_principale_id_data")
                if adr:
                    bat_adr_set.add(adr)
            site_adresse_key: str | None = None
            if len(bat_adr_set) == 1:
                site_adresse_key = bat_adr_set.pop()

            sites_meta.append(
                {
                    "all_site_rows": all_site_rows,
                    "batiments_data": batiments_data,
                    "batiments_source_ids": batiments_source_ids,
                    "site_adresse_key": site_adresse_key,
                    "site_key": site_key,
                }
            )

        # Resolve all addresses in bulk
        adresses_map: dict[str, Any] = {}
        if all_adresse_keys:
            try:
                adresses_map = await get_or_create_adresses_bulk(db, all_adresse_keys)
            except Exception as exc:
                logger.warning(
                    "Échec de la résolution bulk des adresses pour l'OP %s: %s",
                    siren,
                    exc,
                )
                warnings.append(
                    _make_warning(
                        op_id=siren,
                        message=f"Échec de la résolution des adresses: {exc}",
                        champ="adresse_principale_id",
                    )
                )

        # Batch-fetch emprises from the referentiel
        # Collect all resolved RNB IDs and parcelle references (deduplicated)
        all_rnb_ids_set: set[str] = set()
        all_parcelle_refs_set: set[str] = set()
        for meta in sites_meta:
            for bd in meta["batiments_data"]:
                all_rnb_ids_set.update(bd.get("_rnb_id_retenu", set()))

            for r in meta["all_site_rows"]:
                val_resolved = r.get("reference_cadastrale_resolved", "").strip()
                if val_resolved:
                    all_parcelle_refs_set.update(_split_semicolon_values(val_resolved))

        # Fetch emprises in batch
        rnb_emprises: dict[str, WKBElement] = {}
        parcelle_fetch = ParcelleEmprisesResult(
            emprises={}, known_refs=set(), failed_refs=set()
        )

        all_rnb_ids = list(all_rnb_ids_set)
        all_parcelle_refs = list(all_parcelle_refs_set)

        if all_rnb_ids:
            try:
                rnb_emprises = await fetch_rnb_emprises_batch(all_rnb_ids, session=db)
            except Exception as exc:
                logger.warning(
                    "Échec de la récupération des emprises RNB pour l'OP %s: %s",
                    siren,
                    exc,
                )
                warnings.append(
                    _make_warning(
                        op_id=siren,
                        message=f"Échec de la récupération des emprises RNB: {exc}",
                        champ="emprise",
                    )
                )

        if all_parcelle_refs:
            try:
                parcelle_fetch = await fetch_parcelles_emprises_batch(
                    all_parcelle_refs, session=db
                )
            except Exception as exc:
                logger.warning(
                    "Échec de la récupération des emprises parcelles pour l'OP %s: %s",
                    siren,
                    exc,
                )
                # Fail-closed: none of the references could be verified.
                parcelle_fetch = ParcelleEmprisesResult(
                    emprises={},
                    known_refs=set(),
                    failed_refs=all_parcelle_refs_set,
                )
                warnings.append(
                    _make_warning(
                        op_id=siren,
                        message=(
                            f"Échec de la récupération des emprises parcelles: {exc}"
                        ),
                        champ="emprise",
                    )
                )

        # Pre-compute batiment emprises (union of RNB emprises) and store
        # directly on the batiment data dict to avoid fragile index-based mapping.
        for meta in sites_meta:
            for bd in meta["batiments_data"]:
                rnb_ids_for_bat = bd.get("_rnb_id_retenu", set())
                bd["_emprise"] = compute_emprise_union_for_refs(
                    rnb_ids_for_bat, rnb_emprises
                )

        # Pre-compute site emprises (union of parcelle emprises) and store
        # directly on the meta dict.
        for meta in sites_meta:
            resolved_refs: set[str] = set()
            for r in meta["all_site_rows"]:
                val_resolved = r.get("reference_cadastrale_resolved", "").strip()
                if val_resolved:
                    resolved_refs.update(_split_semicolon_values(val_resolved))
            meta["_emprise"] = compute_emprise_union_for_refs(
                resolved_refs, parcelle_fetch.emprises
            )

        # d. Delete the OP's current PDLs, batiments and sites, now that nothing
        # else waits on the referentiel: a slow read (a statement timeout behind
        # a dataset swap) must not hold write locks on the rows being replaced.
        # Delete PDLs first (cascade deletes distribution_pdl), then the public
        # lighting armoires their PDLs were attached to. A water meter is
        # user-entered data no import file describes: it is kept, detached from
        # the sites and batiments this import replaces, with its annual volumes.
        if eau_conserves:
            warnings.append(
                _make_warning(
                    op_id=siren,
                    message=(
                        f"{eau_conserves} compteur(s) d'eau conservé(s) mais "
                        "détaché(s) des sites remplacés : un import ne les décrit "
                        "pas, les rattacher à un site"
                    ),
                )
            )
        await db.execute(
            delete(PDL).where(PDL.op_id == siren, PDL.energy_class != PDLClassEnum.eau)
        )
        await db.execute(
            delete(ArmoireEclairage).where(ArmoireEclairage.op_id == siren)
        )

        await db.execute(
            delete(Batiment).where(
                Batiment.site_id.in_(
                    select(Site.id).where(Site.op_id == siren).scalar_subquery()
                )
            )
        )
        await db.execute(delete(Site).where(Site.op_id == siren))

        # e. Create new sites and batiments
        sites_crees = 0
        batiments_crees = 0
        # Climatic refreshes are queued after the commit: the import can last
        # longer than the job delay, and a job finding no site is retried.
        created_site_ids: list[UUID] = []

        # Collect PDL data: map from batiment source_id to list of PDL dicts.
        # Rejected identifiers (scientific notation, invalid format) are
        # surfaced as visible import warnings instead of being stored.
        pdl_data_by_source_id: dict[str, list[dict[str, Any]]] = {}
        for site_key, batiment_groups in site_groups.items():
            for source_id, rows_list in batiment_groups.items():
                pdl_list, pdl_rejects = _collect_pdl_data(rows_list)
                pdl_data_by_source_id[source_id] = pdl_list
                for reject in pdl_rejects:
                    warnings.append(
                        _make_warning(
                            op_id=siren,
                            site_nom=site_key[0] or None,
                            batiment_nom=_first_non_empty(
                                [r.get("batiment_nom", "") for r in rows_list]
                            ),
                            champ="pdl_identifier",
                            message=reject["message"],
                        )
                    )

        # Map from source_id to created batiment id
        batiment_id_by_source_id: dict[str, Any] = {}

        for meta in sites_meta:
            all_site_rows = meta["all_site_rows"]
            batiments_data = meta["batiments_data"]
            batiments_source_ids = meta.get("batiments_source_ids", [])
            site_adresse_key = meta["site_adresse_key"]

            site_nom = (
                _first_non_empty([r.get("site_nom", "") for r in all_site_rows]) or ""
            )
            site_adresse_label = (
                _first_non_empty([r.get("site_adresse", "") for r in all_site_rows])
                or None
            )
            site_code_postal = (
                _first_non_empty([r.get("site_code_postal", "") for r in all_site_rows])
                or None
            )
            site_nom_commune = (
                _first_non_empty([r.get("commune", "") for r in all_site_rows]) or None
            )

            parcelles_set: set[str] = set()
            parcelles_resolved_set: set[str] = set()
            for r in all_site_rows:
                val = r.get("reference_cadastrale", "").strip()
                if val:
                    parcelles_set.update(_split_semicolon_values(val))
                val_resolved = r.get("reference_cadastrale_resolved", "").strip()
                if val_resolved:
                    parcelles_resolved_set.update(_split_semicolon_values(val_resolved))

            # Guard: only referentiel-confirmed references become definitive
            # SiteParcelle rows; rejected ones stay buffered in
            # parcelles_import with a visible warning.
            parcelles_valides, parcelles_rejetees = _partition_parcelle_refs(
                parcelles_resolved_set,
                known_refs=parcelle_fetch.known_refs,
                failed_refs=parcelle_fetch.failed_refs,
            )
            parcelles_set.update(ref for ref, _ in parcelles_rejetees)
            site_parcelles_import = (
                "\n".join(sorted(parcelles_set)) if parcelles_set else None
            )
            for _ref, reject_message in parcelles_rejetees:
                warnings.append(
                    _make_warning(
                        op_id=siren,
                        site_nom=site_nom,
                        champ="parcelles",
                        message=reject_message,
                    )
                )

            # Deduce site usage_principal
            # Priority: 1) Typologie site  2) consensus of batiment usages
            typologie_site_raw = _first_non_empty(
                [r.get("Typologie site", "") for r in all_site_rows]
            )
            site_usage = _parse_usage_from_typologie(
                typologie_site_raw, context=f"site {site_nom}"
            )
            if site_usage is None:
                # Fall back to old behaviour: consensus of batiment usages
                bat_usage_set = set()
                for bd in batiments_data:
                    if bd.get("usage_principal"):
                        bat_usage_set.add(bd["usage_principal"])
                site_usage = (
                    _validate_usage_principal(
                        bat_usage_set.pop(), context=f"site {site_nom}"
                    )
                    if len(bat_usage_set) == 1
                    else None
                )

            # Resolve site adresse from bulk result
            site_adresse_id = None
            if site_adresse_key:
                adresse = adresses_map.get(site_adresse_key)
                if adresse is not None:
                    site_adresse_id = adresse.cle_interop_ban
                else:
                    logger.warning(
                        "Impossible de résoudre l'adresse site %s pour %s",
                        site_adresse_key,
                        site_nom,
                    )
                    warnings.append(
                        _make_warning(
                            op_id=siren,
                            site_nom=site_nom,
                            message=f"Adresse site non résolue: {site_adresse_key}",
                            champ="adresse_principale_id",
                        )
                    )

            site = Site(
                id=uuid4(),
                op_id=siren,
                nom=site_nom,
                est_verifie=False,
                est_incomplet=True,
                usage_principal=site_usage,
                emprise=meta.get("_emprise"),
                adresse_principale_id=site_adresse_id,
                adresse_label_import=site_adresse_label,
                code_postal_import=site_code_postal,
                nom_commune_import=site_nom_commune,
                parcelles_import=site_parcelles_import,
            )
            db.add(site)
            await db.flush()
            sites_crees += 1

            # Create SiteParcelle associations from referentiel-confirmed
            # cadastral references only
            for ref_cadastrale in parcelles_valides:
                db.add(
                    SiteParcelle(
                        site_id=site.id,
                        reference_cadastrale=ref_cadastrale,
                    )
                )

            for idx, bd in enumerate(batiments_data):
                bat_nom = bd.get("nom", "")
                # Track source_id for PDL linking
                source_id = (
                    batiments_source_ids[idx] if idx < len(batiments_source_ids) else ""
                )

                # Warn about invalid usage_principal
                if bd.get("_raw_usage_principal"):
                    warnings.append(
                        _make_warning(
                            op_id=siren,
                            site_nom=site_nom,
                            batiment_nom=bat_nom,
                            champ="usage_principal",
                            message=(
                                f"Usage principal invalide: "
                                f"'{bd['_raw_usage_principal']}' — remplacé par "
                                f"{UsageBatimentEnum.autres.value}"
                            ),
                        )
                    )

                # Resolve batiment address
                bat_adresse_id = None
                adr_key = bd.pop("adresse_principale_id_data", None)
                if adr_key:
                    adresse = adresses_map.get(adr_key)
                    if adresse is not None:
                        bat_adresse_id = adresse.cle_interop_ban
                    else:
                        logger.warning(
                            "Impossible de résoudre l'adresse bâtiment %s", adr_key
                        )
                        warnings.append(
                            _make_warning(
                                op_id=siren,
                                site_nom=site_nom,
                                batiment_nom=bat_nom,
                                champ="adresse_principale_id",
                                message=f"Adresse bâtiment non résolue: {adr_key}",
                            )
                        )

                batiment = Batiment(
                    id=uuid4(),
                    site_id=site.id,
                    nom=bat_nom,
                    id_bdnb=bd.get("id_bdnb"),
                    # Business rule: a batiment is never stored without an
                    # usage; missing or unrecognized values default to autres.
                    usage_principal=(
                        bd.get("usage_principal") or UsageBatimentEnum.autres.value
                    ),
                    annee_construction=bd.get("annee_construction"),
                    siren_proprietaire=bd.get("siren_proprietaire"),
                    siren_occupant=bd.get("siren_occupant"),
                    est_occupation_totale=bd.get("est_occupation_totale"),
                    surface_plancher=bd.get("surface_plancher"),
                    # Always set by merge_batiment_rows, alongside the surface
                    # it describes.
                    source_surface_plancher=bd["source_surface_plancher"],
                    est_chauffe_refroidi=bd.get("est_chauffe_refroidi"),
                    emprise=bd.get("_emprise"),
                    adresse_principale_id=bat_adresse_id,
                    adresse_label_import=bd.get("adresse_label_import"),
                    code_postal_import=bd.get("code_postal_import"),
                    nom_commune_import=bd.get("nom_commune_import"),
                    rnbs_import=bd.get("rnbs_import"),
                    niveau_hpe=bd.get("niveau_hpe", "non_renseigne"),
                    reference_audit=bd.get("reference_audit"),
                    date_realisation_audit=bd.get("date_realisation_audit"),
                    date_envisagee_atteinte_hpe=bd.get("date_envisagee_atteinte_hpe"),
                    date_atteinte_hpe=bd.get("date_atteinte_hpe"),
                )
                db.add(batiment)
                batiments_crees += 1

                # Create BatimentRNB associations from resolved RNB IDs
                for rnb_id in sorted(bd.get("_rnb_id_retenu", set())):
                    db.add(BatimentRNB(batiment_id=batiment.id, rnb_id=rnb_id))

                # Report RNB identifiers that were dropped because they
                # cannot be stored (they would abort the whole OP import).
                for rejected_rnb_id in bd.get("_rnb_ids_rejetes", []):
                    warnings.append(
                        _make_warning(
                            op_id=siren,
                            site_nom=site_nom,
                            batiment_nom=bat_nom,
                            champ="rnb_id",
                            message=(
                                f"Identifiant RNB invalide: '{rejected_rnb_id}'"
                                " — ignoré (identifiants acceptés :"
                                f" {RNB_ID_MAX_LENGTH} caractères maximum)."
                            ),
                        )
                    )

                # Track source_id → batiment_id for PDL linking
                if source_id:
                    batiment_id_by_source_id[source_id] = batiment.id

            await db.flush()
            await recompute_site_computed_fields(db, site.id, queue_climat=False)
            created_site_ids.append(site.id)

        # f. Create PDLs and link them to batiments
        # Deduplicate PDLs across batiments: a PDL identifier can be shared
        # between multiple batiments (same pdl_identifier in different rows).
        # In that case we create ONE PDL with multiple DistributionPDL rows.
        pdls_crees = 0
        # Electricity PRM PDLs to verify against Enedis once the import is
        # committed (ids captured before the commit expires the instances).
        pdl_ids_a_verifier: list[UUID] = []

        # Dedup map: (pdl_identifier, energy_class_value) -> {pdl_data, [batiment_ids]}
        pdl_dedup_map: dict[tuple[str, str], dict[str, Any]] = {}
        for source_id, pdl_list in pdl_data_by_source_id.items():
            batiment_id = batiment_id_by_source_id.get(source_id)
            if not batiment_id:
                logger.warning(
                    "Impossible de trouver le bâtiment pour source_id=%s, PDLs ignorés",
                    source_id,
                )
                continue

            for pdl_data in pdl_list:
                key = (
                    pdl_data["pdl_identifier"],
                    pdl_data["type_energie"].value,
                )
                if key not in pdl_dedup_map:
                    pdl_dedup_map[key] = {
                        "pdl_data": pdl_data,
                        "batiment_ids": [],
                    }
                pdl_dedup_map[key]["batiment_ids"].append(batiment_id)

        for entry in pdl_dedup_map.values():
            pdl_identifier = entry["pdl_data"]["pdl_identifier"]
            if pdl_identifier in eau_identifiers:
                # A kept water meter still holds its number across the whole
                # organism: the import cannot hand it to an energy PDL.
                warnings.append(
                    _make_warning(
                        op_id=siren,
                        message=(
                            f"Numéro {pdl_identifier} ignoré : il est porté par un "
                            "compteur d'eau conservé"
                        ),
                        champ="pdl_identifier",
                    )
                )
                continue
            pdl = await _create_pdl_for_import(
                db, siren, entry["batiment_ids"], entry["pdl_data"]
            )
            if pdl:
                pdls_crees += 1
                if isinstance(pdl, PDLElectricite) and is_prm_identifier(
                    pdl.pdl_identifier
                ):
                    pdl_ids_a_verifier.append(pdl.id)

        await db.commit()

        for site_id in created_site_ids:
            await queue_site_climat_refresh(site_id)
        await _defer_import_pdl_verifications(pdl_ids_a_verifier, siren)

        return SiteImportOpDetailSchema(
            op_id=siren,
            sites_crees=sites_crees,
            batiments_crees=batiments_crees,
            sites_supprimes=sites_supprimes,
            batiments_supprimes=batiments_supprimes,
            pdls_crees=pdls_crees,
            pdls_supprimes=pdls_supprimes,
            avertissements=warnings,
        )

    except Exception:
        await db.rollback()
        raise
