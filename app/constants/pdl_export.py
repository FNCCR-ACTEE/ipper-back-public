"""Shared constants for the PDL list export (IS-2229).

Neutral ground between the service layer (``app.services.pdl_export``) and
the rendering layer (``app.utils.excel``), mirroring
``app.constants.user_export``.
"""

from app.enums.type_rattachement_pdl import TypeRattachementPDLEnum


# --- Column headers (single source of truth for the export structure) ---

HEADER_TYPE_ENERGIE = "Type d'énergie"
HEADER_IDENTIFIANT_PDL = "Identifiant PDL"
HEADER_IDENTIFIANT_INTERNE = "Identifiant interne"
HEADER_TYPE_RATTACHEMENT = "Type de rattachement"
HEADER_RATTACHEMENT = "Rattachement"
HEADER_ADRESSE_ARMOIRE = "Adresse de l'armoire"
HEADER_DERNIERE_DONNEE = "Dernière donnée"

EXPORT_HEADERS: list[str] = [
    HEADER_TYPE_ENERGIE,
    HEADER_IDENTIFIANT_PDL,
    HEADER_IDENTIFIANT_INTERNE,
    HEADER_TYPE_RATTACHEMENT,
    HEADER_RATTACHEMENT,
    HEADER_ADRESSE_ARMOIRE,
    HEADER_DERNIERE_DONNEE,
]

SHEET_TITLE = "PDL"

# Shown in place of a value that could be filled in but is not
VALEUR_MANQUANTE = "Manquant"
# Separator between the sites of a PDL in the "Rattachement" column
SITES_SEPARATOR = " ; "

# Labels of the PDL list screen (the enum's own label, "Sites et bâtiments",
# is the one of the error messages).
TYPE_RATTACHEMENT_LABELS: dict[TypeRattachementPDLEnum, str] = {
    TypeRattachementPDLEnum.sites_batiments: "Sites & bâtiments",
    TypeRattachementPDLEnum.armoire_eclairage: "Éclairage public",
}
