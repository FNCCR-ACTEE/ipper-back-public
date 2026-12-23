"""Shared constants and value-objects for the v2 sites & batiments export.

This module is the neutral ground that both the service layer
(``app.services.site_export``) and the rendering layer
(``app.utils.excel``) import from, so neither has to import from the
other and create a cross-layer dependency.
"""

from dataclasses import dataclass


# --- Column headers (single source of truth for the export structure) ---

HEADER_NOM_SITE = "Nom du site"
HEADER_COMMUNE = "Commune"
HEADER_ADRESSE_SITE = "Adresse du site"
HEADER_PARCELLES = "Parcelle(s) cadastrale(s)"
HEADER_USAGE_SITE = "Usage principal site"
HEADER_SURFACE_SITE = "Surface totale site (m²)"
HEADER_NOM_BATIMENT = "Nom du bâtiment"
HEADER_ADRESSE_BATIMENT = "Adresse bâtiment"
HEADER_ANNEE_CONSTRUCTION = "Année de construction"
HEADER_SURFACE_BATIMENT = "Surface bâtiment (m²)"
HEADER_RNBS = "RNBs"
HEADER_USAGE_BATIMENT = "Usage du bâtiment"
HEADER_OCCUPANT_PRINCIPAL = "Occupant principal"
HEADER_PROPRIETAIRE = "Propriétaire"

EXPORT_HEADERS: list[str] = [
    HEADER_NOM_SITE,
    HEADER_COMMUNE,
    HEADER_ADRESSE_SITE,
    HEADER_PARCELLES,
    HEADER_USAGE_SITE,
    HEADER_SURFACE_SITE,
    HEADER_NOM_BATIMENT,
    HEADER_ADRESSE_BATIMENT,
    HEADER_ANNEE_CONSTRUCTION,
    HEADER_SURFACE_BATIMENT,
    HEADER_RNBS,
    HEADER_USAGE_BATIMENT,
    HEADER_OCCUPANT_PRINCIPAL,
    HEADER_PROPRIETAIRE,
]


# --- Internal grouping markers ---
# Carried on every row so the renderer can group rows by site (for merges,
# alternating colors, and the "surface manquante" comment). Stripped before
# the row reaches the worksheet.
INTERNAL_SITE_UUID = "__site_uuid__"
INTERNAL_HAS_MISSING_SURFACES = "__site_has_missing_surfaces__"
INTERNAL_KEYS = (INTERNAL_SITE_UUID, INTERNAL_HAS_MISSING_SURFACES)


# --- Value object shared between row builder and renderer ---


@dataclass(frozen=True)
class SiteRange:
    """Row range (1-indexed, header excluded) covered by a single site."""

    site_uuid: str
    first_row: int  # first data row in the worksheet (>= 2)
    last_row: int
    has_missing_surfaces: bool
