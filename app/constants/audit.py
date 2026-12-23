"""
Constantes pour les actions et types d'entités du système d'audit IPPER.
"""

ACTION_CREATE = "CREATE"
ACTION_UPDATE = "UPDATE"
ACTION_DELETE = "DELETE"
# Generic link/unlink actions — used for PDLs today, reusable for any relationship.
ACTION_LINK = "LINK"
ACTION_UNLINK = "UNLINK"
# Status transition (e.g. site Brouillon -> Vérifié).
ACTION_STATUS_CHANGE = "STATUS_CHANGE"
# Bulk import of an organisation's data (one event per OP processed).
ACTION_IMPORT = "IMPORT"
# A successful login (ProConnect or magic link), carried by the user. Not a
# business action: the activity statistics leave it out of every action
# counter and the Audits page hides it unless asked.
ACTION_LOGIN = "LOGIN"

# What "the user did something" means for the adoption emails (IS-2226): a
# login or a bulk import is not an action.
USER_ACTIONS: tuple[str, ...] = (
    ACTION_CREATE,
    ACTION_UPDATE,
    ACTION_DELETE,
    ACTION_LINK,
    ACTION_UNLINK,
    ACTION_STATUS_CHANGE,
)

# Wraps an entity name inside a human-readable description
# (e.g. "Suppression du bâtiment 'École Ferry'").
AUDIT_ENTITY_NAME_WRAPPER = "'{name}'"

# Error text stored in new_values["erreur"] is bounded: a driver exception can
# embed the failing statement and its parameters, and the row is read by the
# activity reporting.
AUDIT_ERROR_MAX_LENGTH = 500
AUDIT_ERROR_TRUNCATION_SUFFIX = "… [tronqué]"

# Inventaire Patrimonial
ENTITY_SITE = "site"
ENTITY_BATIMENT = "batiment"

# Énergie
ENTITY_PDL = "pdl"

# The inventory an editor works on: the entities whose actions count for the
# adoption emails (IS-2226).
INVENTORY_ENTITIES: tuple[str, ...] = (ENTITY_SITE, ENTITY_BATIMENT, ENTITY_PDL)
ENTITY_CONSOMMATION_PDL = "consommation_pdl"
ENTITY_CONSOMMATION_EAU = "consommation_eau"
ENTITY_LIVRAISON_PDL = "livraison_pdl"
ENTITY_CONSOMMATION_VEHICULE = "consommation_vehicule"
ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC = "consommation_eclairage_public"
ENTITY_ARMOIRE_ECLAIRAGE = "armoire_eclairage"

# Consentements
ENTITY_CONSENTEMENT_COLLECTE = "consentement_collecte"

# Assistants IA (autorisations OAuth des clients MCP)
ENTITY_MCP_AUTHORIZATION = "mcp_authorization"

# Administration (the audited entity of a role event is the user whose rights
# change; an import event is carried by the request that uploaded the file)
ENTITY_USER_ROLE = "user_role"
ENTITY_SITE_IMPORT = "site_import"
# The user account itself (LOGIN events).
ENTITY_USER = "user"

# System actors (audit rows with no authenticated user: user_id is NULL and
# user_name carries this label).
SYSTEM_ACTOR_ENEDIS = "Système (Enedis)"
SYSTEM_ACTOR_GRDF = "Système (GRDF)"
# Scheduled IPPER rule with no external source (e.g. a consent reaching the
# end of validity chosen by its holder).
SYSTEM_ACTOR_IPPER = "Système (IPPER)"

ENTITY_DISPLAY_NAMES = {
    # Inventaire Patrimonial
    ENTITY_SITE: ("site", "du"),
    ENTITY_BATIMENT: ("bâtiment", "du"),
    # Énergie
    ENTITY_PDL: ("point de livraison", "du"),
    ENTITY_CONSOMMATION_PDL: ("consommation du point de livraison", "de la"),
    ENTITY_CONSOMMATION_EAU: ("consommation d'eau du point de livraison", "de la"),
    ENTITY_LIVRAISON_PDL: ("livraison du point de livraison", "de la"),
    ENTITY_CONSOMMATION_VEHICULE: ("consommation véhicule", "de la"),
    ENTITY_CONSOMMATION_ECLAIRAGE_PUBLIC: (
        "consommation éclairage public",
        "de la",
    ),
    ENTITY_ARMOIRE_ECLAIRAGE: ("armoire d'éclairage", "de l'"),
    # Consentements
    ENTITY_CONSENTEMENT_COLLECTE: ("consentement de collecte", "du"),
    # Assistants IA
    ENTITY_MCP_AUTHORIZATION: ("autorisation d'assistant IA", "de l'"),
    # Administration
    ENTITY_USER_ROLE: ("rôle de l'utilisateur", "du"),
    ENTITY_SITE_IMPORT: ("import de sites", "de l'"),
    ENTITY_USER: ("utilisateur", "de l'"),
}
# Nested fields for audit used for capture_changes_nested()
ENTITY_NESTED_FIELDS = {
    ENTITY_CONSOMMATION_VEHICULE: {
        "essence": ["valeur", "unit", "nombre_vehicules"],
        "diesel": ["valeur", "unit", "nombre_vehicules"],
        "gaz": ["valeur", "unit", "nombre_vehicules"],
        "electrique": ["valeur", "unit", "nombre_vehicules"],
    }
}
