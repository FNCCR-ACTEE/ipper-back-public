"""Build flat Excel rows from PDLs for the PDL list export (IS-2229).

One row per PDL, whatever its number of sites. The text search mirrors the one
of the PDL list screen, which runs in the browser: same fields, same "contains"
matching, so that the file holds the rows the user sees.
"""

from collections.abc import Mapping
from datetime import date, datetime
import unicodedata
from uuid import UUID

from app.constants.pdl_export import (
    HEADER_ADRESSE_ARMOIRE,
    HEADER_DERNIERE_DONNEE,
    HEADER_IDENTIFIANT_INTERNE,
    HEADER_IDENTIFIANT_PDL,
    HEADER_RATTACHEMENT,
    HEADER_TYPE_ENERGIE,
    HEADER_TYPE_RATTACHEMENT,
    SITES_SEPARATOR,
    TYPE_RATTACHEMENT_LABELS,
    VALEUR_MANQUANTE,
)
from app.enums.energy_type import EnergyTypeEnum
from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum
from app.models.armoire_eclairage import ArmoireEclairage
from app.models.pdl import PDL
from app.schemas.pdl import (
    DistributionPDLSiteItemResponse,
    build_distribution_response,
)
from app.utils.adresse import format_adresse_ban


# --- Search -----------------------------------------------------------------


def _fold(value: str) -> str:
    """Lower-case and drop accents, keeping punctuation (as the front does)."""
    return "".join(
        char
        for char in unicodedata.normalize("NFD", value.lower())
        if not unicodedata.combining(char)
    )


def _searchable_values(pdl: PDL) -> list[str]:
    values = [
        EnergyTypeEnum(pdl.type_energie).label,
        pdl.pdl_identifier,
        pdl.custom_identifier,
        pdl.armoire.nom if pdl.armoire else None,
        *(row.site.nom for row in pdl.distribution),
    ]
    return [value for value in values if value]


def filter_pdls_by_search(pdls: list[PDL], search: str | None) -> list[PDL]:
    """Keep the PDLs with a displayed text containing ``search``.

    Case and accents are ignored. A blank search keeps every PDL.
    """
    term = _fold((search or "").strip())
    if not term:
        return pdls
    return [
        pdl
        for pdl in pdls
        if any(term in _fold(value) for value in _searchable_values(pdl))
    ]


# --- Formatting helpers -----------------------------------------------------


def _format_percentage(value: float) -> str:
    """Format as French text with at most 2 decimals: ``60 %``, ``33,33 %``."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')} %"


def _format_site(item: DistributionPDLSiteItemResponse) -> str:
    """Format a site with its share; in batiments mode, the sum of its batiments."""
    percentage = (
        item.percentage
        if item.percentage is not None
        else sum(batiment.percentage for batiment in item.batiments)
    )
    return f"{item.site_name} ({_format_percentage(percentage)})"


def _format_rattachement(pdl: PDL) -> str | None:
    if pdl.type_rattachement == TypeRattachementPDLEnum.armoire_eclairage:
        return pdl.armoire.nom if pdl.armoire else None
    return SITES_SEPARATOR.join(
        _format_site(item) for item in build_distribution_response(pdl).items
    )


def _format_adresse_armoire(armoire: ArmoireEclairage | None) -> str | None:
    adresse = armoire.adresse_principale if armoire else None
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


# --- Row builders -----------------------------------------------------------


def _build_row(pdl: PDL, derniere_donnee: datetime | None) -> dict[str, str | date]:
    type_rattachement = TypeRattachementPDLEnum(pdl.type_rattachement)
    row = {
        HEADER_TYPE_ENERGIE: EnergyTypeEnum(pdl.type_energie).label,
        HEADER_IDENTIFIANT_PDL: pdl.pdl_identifier,
        HEADER_IDENTIFIANT_INTERNE: pdl.custom_identifier,
        HEADER_TYPE_RATTACHEMENT: TYPE_RATTACHEMENT_LABELS[type_rattachement],
        HEADER_RATTACHEMENT: _format_rattachement(pdl),
        HEADER_ADRESSE_ARMOIRE: _format_adresse_armoire(pdl.armoire),
        # Plain date: Excel has no timezone-aware datetime
        HEADER_DERNIERE_DONNEE: derniere_donnee.date() if derniere_donnee else None,
    }
    row = {header: value or VALEUR_MANQUANTE for header, value in row.items()}
    # A sites/batiments PDL never has an armoire: nothing is missing there
    if type_rattachement == TypeRattachementPDLEnum.sites_batiments:
        row[HEADER_ADRESSE_ARMOIRE] = ""
    return row


def build_export_rows(
    pdls: list[PDL], latest_dates: Mapping[UUID, datetime]
) -> list[dict[str, str | date]]:
    """Build one row per PDL, sorted by energy label then PDL identifier.

    The PDLs must be loaded as ``app.services.pdl.get_pdls`` does (distribution
    with sites and batiments, armoire with its address).
    """
    ordered = sorted(
        pdls,
        key=lambda pdl: (
            _fold(EnergyTypeEnum(pdl.type_energie).label),
            pdl.pdl_identifier,
        ),
    )
    return [_build_row(pdl, latest_dates.get(pdl.id)) for pdl in ordered]
