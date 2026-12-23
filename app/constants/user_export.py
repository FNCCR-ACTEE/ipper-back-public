"""Shared constants for the users listing export (IS-1549).

Neutral ground between the service layer (``app.services.user_export``)
and the rendering layer (``app.utils.excel``), mirroring
``app.constants.site_export``.

Deliberately excluded column: ``id`` (internal UUID).
"""

from zoneinfo import ZoneInfo


# --- Column headers (single source of truth for the export structure) ---

HEADER_NOM = "Nom"
HEADER_PRENOM = "Prénom"
HEADER_EMAIL = "Email"
HEADER_ROLES = "Rôles"
HEADER_PROCONNECT_SIRET = "SIRET ProConnect"
HEADER_API_ENTREPRISE_NOM = "Organisme (API entreprise)"
HEADER_API_ENTREPRISE_STATUT = "Statut SIREN"
HEADER_ORGANISME_PUBLIC = "Organisme public"
HEADER_ACTIF = "Actif"
HEADER_EN_ATTENTE = "En attente"
HEADER_CGU_ACCEPTEES_LE = "CGU acceptées le"
HEADER_DERNIERE_CONNEXION = "Dernière connexion"
HEADER_NOMBRE_CONNEXIONS = "Nombre de connexions"
HEADER_CREE_LE = "Créé le"
HEADER_MODIFIE_LE = "Modifié le"

EXPORT_HEADERS: list[str] = [
    HEADER_NOM,
    HEADER_PRENOM,
    HEADER_EMAIL,
    HEADER_ROLES,
    HEADER_PROCONNECT_SIRET,
    HEADER_API_ENTREPRISE_NOM,
    HEADER_API_ENTREPRISE_STATUT,
    HEADER_ORGANISME_PUBLIC,
    HEADER_ACTIF,
    HEADER_EN_ATTENTE,
    HEADER_CGU_ACCEPTEES_LE,
    HEADER_DERNIERE_CONNEXION,
    HEADER_NOMBRE_CONNEXIONS,
    HEADER_CREE_LE,
    HEADER_MODIFIE_LE,
]

EXPORT_FILENAME_PREFIX = "export_membres"
SHEET_TITLE = "Membres"

# Separator between concatenated roles in the "Rôles" column
ROLES_SEPARATOR = " ; "
# Label used in place of an OP name for global (platform-wide) roles
GLOBAL_ROLE_LABEL = "Global"

DATETIME_FORMAT = "%d/%m/%Y %H:%M"
# Datetimes are stored in UTC; convert to this timezone before display
EXPORT_TIMEZONE = ZoneInfo("Europe/Paris")
