"""Build flat Excel rows from sites/batiments for the v2 export (IS-948).

One row per batiment, with site columns repeated for every row of the same
site. The dicts returned by ``build_export_rows`` carry the 14 display
columns plus the internal grouping markers consumed by the Excel renderer.
"""

from app.constants.site_export import (
    HEADER_ADRESSE_BATIMENT,
    HEADER_ADRESSE_SITE,
    HEADER_ANNEE_CONSTRUCTION,
    HEADER_COMMUNE,
    HEADER_NOM_BATIMENT,
    HEADER_NOM_SITE,
    HEADER_OCCUPANT_PRINCIPAL,
    HEADER_PARCELLES,
    HEADER_PROPRIETAIRE,
    HEADER_RNBS,
    HEADER_SURFACE_BATIMENT,
    HEADER_SURFACE_SITE,
    HEADER_USAGE_BATIMENT,
    HEADER_USAGE_SITE,
    INTERNAL_HAS_MISSING_SURFACES,
    INTERNAL_SITE_UUID,
)
from app.enums.usage_batiment import USAGE_BATIMENT_LABELS, UsageBatimentEnum
from app.models.adresse import Adresse
from app.models.batiment import Batiment, BatimentRNB
from app.models.site import Site, SiteParcelle
from app.utils.adresse import format_adresse_ban


# --- Formatting helpers -----------------------------------------------------


def _format_commune(adresse: Adresse | None) -> str | None:
    """Format the 'Commune' column as '{nom_commune} {code_postal}'."""
    if adresse is None:
        return None
    commune = (adresse.nom_commune or "").strip()
    cp = (adresse.code_postal or "").strip()
    if commune and cp:
        return f"{commune} {cp}"
    return commune or cp or None


def _format_voie(adresse: Adresse | None) -> str | None:
    """Format a street part as '{numero}{rep} {nom_voie}' (no commune/CP)."""
    if adresse is None:
        return None
    return format_adresse_ban(
        numero=str(adresse.numero) if adresse.numero else None,
        rep=adresse.rep,
        nom_voie=adresse.nom_voie,
        format_type="short",
    )


def _format_adresse_complete(adresse: Adresse | None) -> str | None:
    """Format the building address with commune and postal code (col H)."""
    if adresse is None:
        return None
    return format_adresse_ban(
        numero=str(adresse.numero) if adresse.numero else None,
        rep=adresse.rep,
        nom_voie=adresse.nom_voie,
        code_postal=adresse.code_postal,
        commune=adresse.nom_commune,
        format_type="full",
    )


def _format_parcelles(parcelles: list[SiteParcelle]) -> str | None:
    """Format cadastral parcelles as newline-joined sorted references."""
    if not parcelles:
        return None
    refs = sorted({p.reference_cadastrale for p in parcelles if p.reference_cadastrale})
    return "\n".join(refs) if refs else None


def _format_rnbs(rnbs: list[BatimentRNB]) -> str | None:
    """Format RNB identifiers as newline-joined sorted ids."""
    if not rnbs:
        return None
    ids = sorted({rnb.rnb_id for rnb in rnbs if rnb.rnb_id})
    return "\n".join(ids) if ids else None


# --- Row builders -----------------------------------------------------------


def _format_usage(value: str | None) -> str | None:
    """Return the « Typologie » display label of a usage, as the import expects it.

    Values outside the enum (legacy rows) are exported unchanged.
    """
    if value is None:
        return None
    try:
        return USAGE_BATIMENT_LABELS[UsageBatimentEnum(value)]
    except ValueError:
        return value


def _site_block(site: Site) -> dict:
    """Build the columns A→F that repeat for every batiment of a site."""
    return {
        HEADER_NOM_SITE: site.nom,
        HEADER_COMMUNE: _format_commune(site.adresse_principale),
        HEADER_ADRESSE_SITE: _format_voie(site.adresse_principale)
        or site.adresse_manuelle,
        HEADER_PARCELLES: _format_parcelles(site.site_parcelles),
        HEADER_USAGE_SITE: _format_usage(site.usage_principal),
        HEADER_SURFACE_SITE: site.surface_totale,
    }


def _empty_batiment_block() -> dict:
    """Build empty G→N columns for sites without any batiment (IS-829)."""
    return {
        HEADER_NOM_BATIMENT: "",
        HEADER_ADRESSE_BATIMENT: None,
        HEADER_ANNEE_CONSTRUCTION: None,
        HEADER_SURFACE_BATIMENT: None,
        HEADER_RNBS: None,
        HEADER_USAGE_BATIMENT: None,
        HEADER_OCCUPANT_PRINCIPAL: None,
        HEADER_PROPRIETAIRE: None,
    }


def _batiment_block(batiment: Batiment) -> dict:
    """Build the columns G→N for one batiment row."""
    return {
        HEADER_NOM_BATIMENT: batiment.nom or "",
        HEADER_ADRESSE_BATIMENT: _format_adresse_complete(batiment.adresse_principale)
        or batiment.adresse_manuelle,
        HEADER_ANNEE_CONSTRUCTION: batiment.annee_construction,
        HEADER_SURFACE_BATIMENT: batiment.surface_plancher,
        HEADER_RNBS: _format_rnbs(batiment.batiment_rnbs),
        HEADER_USAGE_BATIMENT: _format_usage(batiment.usage_principal),
        HEADER_OCCUPANT_PRINCIPAL: batiment.siren_occupant,
        HEADER_PROPRIETAIRE: batiment.siren_proprietaire,
    }


def _site_grouping_markers(site: Site) -> dict:
    return {
        INTERNAL_SITE_UUID: str(site.id),
        INTERNAL_HAS_MISSING_SURFACES: bool(
            site.surfaces_manquantes and site.surfaces_manquantes > 0
        ),
    }


def build_export_rows(sites: list[Site]) -> list[dict]:
    """Build flat Excel rows from sites.

    One row per batiment with site columns repeated. Sites without any
    batiment produce a single row with empty G→N columns (IS-829).
    """
    rows: list[dict] = []
    for site in sites:
        site_block = _site_block(site)
        markers = _site_grouping_markers(site)

        if not site.batiments:
            rows.append({**markers, **site_block, **_empty_batiment_block()})
            continue

        for batiment in site.batiments:
            rows.append({**markers, **site_block, **_batiment_block(batiment)})
    return rows
