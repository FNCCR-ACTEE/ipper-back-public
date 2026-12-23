APP_NAME = "IPPER"
APP_DESCRIPTION = """❤️💙⭐<br/>
Bienvenue sur l'API de l'application IPPER: Inventaire du Patrimoine Public, de l'Energie et de la Rénovation."""
APP_LICENSE_INFO: dict[str, str] = {
    "name": "ADEME+SASU FNCCR",
    "url": "https://www.ademe.fr/",
}
APP_CONTACT: dict[str, str] = {
    "name": "DEE",
    "url": "https://www.consultations-publiques.developpement-durable.gouv.fr/concertation-des-organismes-publics-sur-les-a3005.html",
}

USER_DOES_NOT_EXIST_ERROR = "user does not exist"

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
headers = {"Content-Disposition": "attachment; filename=site_inventaire.xlsx"}

# First year exposed by the annual aggregation endpoints (/annuelles): the
# series always spans from this year to the current one, even without data.
ANNEE_DEBUT_AGREGATIONS_ANNUELLES = 2021

# Maximum number of site ids accepted by POST /sites/batch-delete (sequential,
# one commit per site). Raise or drop it if a larger selection is ever needed.
SITE_BATCH_DELETE_MAX_SITES = 200

# Maximum number of SIRENs accepted by POST /organismes-publics/verify (one
# IN() query, far below the asyncpg bind parameter cap).
ORGANISME_PUBLIC_VERIFY_MAX_SIRENS = 500

# POST /sites/import: maximum size of the uploaded CSV file. Enforced by the
# service so the JWT route (/api/v1/sites/import) and its partner counterpart
# (/api/partner/v1/sites/import) share the exact same budget.
SITE_IMPORT_FICHIER_MAX_OCTETS = 50 * 1024 * 1024  # 50 Mo

# POST /declarations-op-enfants/{op_id}/controle-fichier: uploaded SIREN file.
DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS = 1 * 1024 * 1024  # 1 Mo
# .xlsx is a zip: cap the declared decompressed size so a 1 Mo "zip bomb" is refused.
DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS_DECOMPRESSES = 20 * 1024 * 1024  # 20 Mo
DECLARATION_OP_ENFANT_FICHIER_EXTENSIONS = frozenset({".csv", ".xlsx"})
# asyncpg caps bind parameters at 32767: keep IN() lookups well below.
DECLARATION_OP_ENFANT_SIREN_LOOKUP_CHUNK = 5000
# IS-2016: front path of one verification request in the superadmin screen,
# appended to settings.front_url in the CSM notification email. Front paths
# are code, not per-environment configuration. TODO: align with the front.
FRONT_ADMIN_VERIFICATION_PERIMETRE_PATH = "/admin/verifications-perimetre"
# Front path of the "private organisations" tab of the superadmin access
# requests screen; followed by the requester id it opens the drawer of their
# request. Appended to settings.front_url in the CSM notification email.
FRONT_ADMIN_DEMANDES_AJOUTS_PRIVES_PATH = "/admin/demandes-ajouts/organismes-prives"
# IS-2064: front path of the member collectivities declaration flow of an OP,
# appended to settings.front_url in the email sent to its administrators. A
# logged-out administrator is sent to the login first and comes back to it.
FRONT_CONFIGURATION_PERIMETRE_PATH = "/app/{op_id}/configuration-perimetre"

# Path of the MCP endpoint under the API prefix (``/api/mcp``): served by
# ``app/mcp/server.py``, shown as the connector URL by ``app/mcp/oauth.py``.
MCP_PATH_SUFFIX = "/mcp"

# Business rules of the collectivité API keys (minted by an OP admin for its own
# tools): at most this many *active* keys per owner OP, and a mandatory expiry
# at most this far away (twelve months, leap year included).
PARTNER_KEY_MAX_ACTIVE_PER_OP = 10
PARTNER_KEY_MAX_VALIDITY_DAYS = 366
# The expiry reminder email goes out once, this many days before a key expires.
PARTNER_KEY_EXPIRY_REMINDER_DAYS = 30
# Front paths of the key screens, appended to settings.front_url in that
# reminder: the « Accès distants » tab of the owner OP for a collectivité key,
# the super admin « Clés API » screen for an internal key.
FRONT_ADMIN_CLES_API_PATH = "/admin/cles-api"
# IS-2078: the consent expiry reminder goes out once, this many days before
# the end of validity chosen by the holder (or as soon as the consent is
# granted, when it is shorter).
CONSENTEMENT_EXPIRY_REMINDER_DAYS = 30
# Front path of the consents page of an OP, appended to settings.front_url in
# the expiry emails: the place where its administrator grants a new consent.
FRONT_CONSENTEMENTS_PATH = "/app/{op_id}/consentements"
FRONT_ACCES_DISTANTS_PATH = "/app/{op_id}/acces-distants"
