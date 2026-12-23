"""Assembly of the internal MCP server and of its ASGI application.

``get_mcp_http_app`` is cached so that ``app/api.py`` (route) and
``app/main.py`` (lifespan) share the same Starlette application: the session
manager of FastMCP is initialised by that lifespan and must wrap the very app
that is served.
"""

import base64
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI
from fastmcp import Context, FastMCP
from fastmcp.server.auth import AuthProvider, MultiAuth
from fastmcp.server.http import StarletteWithLifespan
from fastmcp.server.providers.openapi import (
    MCPType,
    OpenAPIResource,
    OpenAPIResourceTemplate,
    OpenAPITool,
    RouteMap,
)
from fastmcp.utilities.openapi import HTTPRoute
from mcp.server.request_state import RequestStateSecurity
from mcp.types import Icon, ToolAnnotations
from starlette.routing import Route

from app.core.constants import APP_NAME, MCP_PATH_SUFFIX
from app.core.settings import (
    get_cryptography_settings,
    get_mcp_settings,
    get_settings,
)
from app.mcp.auth import McpKeyVerifier, offered_scopes
from app.mcp.middleware import (
    MCP_WRITE_TAG,
    McpAuditMiddleware,
    McpWriteModeMiddleware,
)
from app.mcp.oauth import build_oauth_proxy
from app.mcp.prompt import register_prompts
from app.mcp.resource import register_resources
from app.mcp.toolbox import create_mcp_toolbox_app
from app.utils.jwt import derive_secret


# The server name carries the environment (consent page, connector lists of the
# clients, audit): ``IPPER DEVELOP MCP``, derived from the environment name,
# except where the derivation reads badly and in production, which carries none.
MCP_ENVIRONMENT_LABEL_OVERRIDES: dict[str, str] = {
    "review": "REVIEW APP",
    "ademe-production": "",
}


def mcp_server_name(environment: str) -> str:
    """``IPPER MCP`` in production, ``IPPER <ENVIRONMENT> MCP`` elsewhere."""
    label = MCP_ENVIRONMENT_LABEL_OVERRIDES.get(
        environment, environment.upper().replace("-", " ")
    )
    return f"{APP_NAME} {label} MCP" if label else f"{APP_NAME} MCP"


# IPPER wordmark shown by the OAuth consent page (same file as the front's
# ``images/logo.svg``), embedded as a data URI so the page depends on no host.
MCP_LOGO_PATH = Path(__file__).parent / "assets" / "ipper-logo.svg"
# Public path of the MCP protocol endpoint. It lives under the API prefix because
# the deployed environments (Traefik compose files, ADEME ingress) only route
# ``/api`` to the backend: anything else reaches the front container. Registered
# as a plain route (not a ``Mount``) so that the path is served directly instead
# of redirecting to a trailing-slash variant.
MCP_PATH = f"{get_settings().api_prefix}{MCP_PATH_SUFFIX}"
# Streamable HTTP: POST carries the JSON-RPC messages, GET opens the optional
# server-to-client stream, DELETE ends a session.
MCP_HTTP_METHODS = ["GET", "POST", "DELETE"]
# RFC 8414 metadata of the OAuth authorization server, as FastMCP routes it.
AUTHORIZATION_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"

MCP_INSTRUCTIONS = (
    "Serveur MCP interne d'IPPER (inventaire du patrimoine, de l'énergie et de la "
    "rénovation des collectivités). Les outils agissent au nom du membre "
    "IPPER lié à la clé : appeler mon_compte en premier pour connaître ses rôles. "
    "Un organisme public (OP) est identifié par son SIREN (op_id) : le retrouver "
    "avec rechercher_organisme avant tout outil qui en a besoin."
)

# Tool names of the API routers included as-is in the toolbox, keyed by the
# handler name (their operationId). The toolbox's own routes carry an explicit
# operation_id and need no entry here.
MCP_TOOL_NAMES = {
    # /declarations-op-enfants
    "create_declaration_op_enfant": "declarer_op_enfant",
    "list_declaration_op_enfant_verifications": "lister_verifications_perimetre",
    "get_declaration_op_enfant_verification": "detail_verification_perimetre",
    "verify_declaration_op_enfant": "verifier_perimetre",
    "create_admins_notification": "notifier_admins_declaration_op",
    "get_declaration_op_enfant_status": "statut_declaration_op",
    # /demandes-acces
    "list_demandes_acces": "lister_demandes_acces",
    "accept_demande_acces_endpoint": "accepter_demande_acces",
    "refuse_demande_acces_endpoint": "refuser_demande_acces",
    # /demandes-creation-op
    "list_demandes_creation_ops": "lister_demandes_creation_op",
    "accept_demande_creation_op": "accepter_demande_creation_op",
    "refuse_demande_creation_op": "refuser_demande_creation_op",
    # /pdls
    "list_pdls": "rechercher_pdl",
    "check_identifier": "verifier_identifiant_pdl",
    "verify_distributor": "verifier_pdl_distributeur",
    "retrieve_pdl": "detail_pdl",
    "create_pdl": "creer_pdl",
    "update_pdl": "modifier_pdl",
    "get_pdl_deletion_summary": "recapitulatif_suppression_pdl",
    "get_pdl_rattachement_summary": "recapitulatif_rattachement_pdl",
    "replace_pdl_rattachement": "modifier_rattachement_pdl",
    "get_grdf_droit_acces_pdl": "droit_acces_grdf_pdl",
    "create_grdf_droit_acces_pdl": "redeclarer_droit_acces_grdf_pdl",
    # /armoires
    "create_armoire": "creer_armoire",
    "update_armoire": "modifier_armoire",
    "retrieve_consommations_pdl": "recuperer_consommations_pdl",
    "get_fetch_consommations_job": "statut_recuperation_consommations_pdl",
    "list_energy_conversion_rates": "facteurs_conversion_energie",
    # /sites/{site_id}/consommations
    "list_consommations_by_site": "consommations_site",
    "list_totaux_annuels_by_site": "totaux_annuels_site",
    # /consommations-pdl
    "list_consommations_pdls": "consommations_pdl",
    "list_consommations_pdl_annuelles": "consommations_pdl_annuelles",
    "get_consommation_pdl": "detail_consommation_pdl",
    "create_consommation_pdl_endpoint": "saisir_consommation_pdl",
    "update_consommation_pdl_endpoint": "modifier_consommation_pdl",
    "arbitrer_consommation_pdl_endpoint": "arbitrer_consommation_pdl",
    "delete_consommation_pdl_endpoint": "supprimer_consommation_pdl",
    # /consommations-eau
    "list_consommations_eau_annuelles": "consommations_eau",
    "list_consommations_eau_by_site": "consommations_eau_site",
    "update_consommation_eau": "modifier_consommation_eau",
    "delete_consommations_eau": "supprimer_consommations_eau",
    # /livraisons-pdl
    "list_livraisons_by_pdl": "livraisons_pdl",
    "list_livraisons_pdl_annuelles": "livraisons_pdl_annuelles",
    "get_livraison_pdl": "detail_livraison",
    "create_livraison_pdl_endpoint": "saisir_livraison",
    "update_livraison_pdl_endpoint": "modifier_livraison",
    "delete_livraison_pdl_endpoint": "supprimer_livraison",
    # /consommations-eclairage-public
    "list_public_lighting_consumptions": "consommations_eclairage_public",
    "get_public_lighting_consumption": "detail_consommation_eclairage_public",
    "create_public_lighting_consumption": "saisir_consommation_eclairage_public",
    "update_public_lighting_consumption": "modifier_consommation_eclairage_public",
    "delete_public_lighting_consumption": "supprimer_consommation_eclairage_public",
    # /consommations-vehicules
    "list_vehicle_consumptions": "consommations_vehicules",
    "get_vehicle_consumption": "detail_consommation_vehicules",
    "update_vehicle_consumption": "modifier_consommation_vehicules",
    "delete_vehicle_consumption": "supprimer_consommation_vehicules",
}

# Descriptions shown to the model for the included API routes, keyed by handler
# name. The API's own descriptions are written for the front developers; these
# say when to call the tool, what to check first and how to read the result.
MCP_TOOL_DESCRIPTIONS = {
    "list_pdls": (
        "Liste les points de livraison (PDL) d'un organisme (`opId`) ou d'un site "
        "(`siteId`), toutes énergies et compteurs d'eau : identifiant, type "
        "(`typeEnergie` = `eau` pour un compteur d'eau, filtrable par ce "
        "paramètre), contrat, "
        "rattachement (`typeRattachement` : sites_batiments avec sa répartition "
        "entre sites ou bâtiments, ou armoire_eclairage avec son `armoire`), date "
        "de la dernière donnée. Le filtre `typeRattachement=armoire_eclairage` "
        "donne les compteurs d'éclairage public de l'organisme (`total` = leur "
        "nombre). Point d'entrée pour retrouver l'identifiant d'un PDL avant "
        "detail_pdl, modifier_pdl ou statut_collecte_pdl."
    ),
    "check_identifier": (
        "Vérifie localement un identifiant de PDL (format selon le type d'énergie, "
        "unicité dans l'organisme) sans appel externe ; toujours 200, le résultat "
        "est dans `checks`. À appeler avant creer_pdl pour éviter un doublon. Pour "
        "les données techniques du distributeur, utiliser verifier_pdl_distributeur."
    ),
    "verify_distributor": (
        "Interroge le distributeur (électricité : Enedis SGE) pour vérifier qu'un "
        "PRM existe et récupérer ses données techniques (adresse, segment, puissance, "
        "compteur communicant) afin de préremplir creer_pdl ; rien n'est enregistré. "
        "Appeler consentement_organisme d'abord : sans consentement Enedis actif la "
        "réponse est partielle (`consentGiven=false`). Électricité uniquement (501 "
        "pour le gaz). Si consentement_organisme indique `collecteSimulee`, les "
        "données renvoyées sont fictives."
    ),
    "retrieve_pdl": (
        "Fiche complète d'un PDL : identifiant, type d'énergie, contrat, "
        "rattachement (`typeRattachement`), répartition entre sites ou bâtiments "
        "(`distribution`) ou armoire d'éclairage public (`armoire`, nom et adresse, "
        "absente si non renseignée), distributeur, compteur communicant, date de "
        "la dernière donnée. Un compteur d'eau (`typeEnergie` = `eau`) a pour "
        "seuls champs facultatifs son identifiant interne et `distributeurEau`, "
        "son unité étant toujours le m³ et son consentement « non applicable »."
    ),
    "create_pdl": (
        "Crée un PDL pour un organisme. Par défaut (`typeRattachement` "
        "sites_batiments), il est rattaché à ses sites ou bâtiments via "
        "`distribution` : soit des sites avec un pourcentage chacun, soit des "
        "bâtiments avec un pourcentage chacun, total 100 %, sans mélanger les deux "
        "modes. Un compteur d'éclairage public (électricité seulement) se crée "
        "avec `typeRattachement` armoire_eclairage, sans `distribution`, et une "
        "`armoire` facultative (nom usuel et/ou `adressePrincipale` = clé BAN "
        "d'une adresse avec numéro, obtenue avec localiser_parcelles ; ne jamais "
        "inventer le nom). Un compteur d'eau (`typeEnergie` = `eau`) se crée de "
        "la même façon, avec son numéro de compteur pour seul champ obligatoire "
        "et, en facultatif, `customIdentifier`, `distributeurEau` et "
        "`description` : ni contrat ni donnée technique, unité m³, aucun "
        "consentement ni collecte. Vérifier l'identifiant avec "
        "verifier_identifiant_pdl, récupérer les "
        "données techniques avec verifier_pdl_distributeur (énergies seulement), "
        "récapituler (identifiant, "
        "énergie, répartition) et obtenir l'accord du membre avant d'appeler "
        "cet outil. Sur un organisme avec consentement Enedis actif, la collecte des "
        "consommations démarre automatiquement : suivre avec statut_collecte_pdl. "
        "Les volumes d'eau se saisissent à part, avec saisir_consommations_eau."
    ),
    "update_pdl": (
        "Modifie un PDL existant : contrat, description, position, et surtout sa "
        "répartition entre sites ou bâtiments (`distribution`, mêmes règles qu'à la "
        "création : un seul mode, total 100 %). `typeEnergie` est obligatoire et "
        "doit être celui du PDL. Récapituler ancienne et nouvelle répartition et "
        "obtenir l'accord du membre avant d'appeler cet outil. Un compteur "
        "d'éclairage public n'a pas de répartition (422) : pour le rattacher à "
        "des sites, utiliser modifier_rattachement_pdl. Un compteur d'eau "
        "(`typeEnergie` = `eau`) n'accepte ni contrat ni champ technique : son "
        "numéro, `customIdentifier`, `distributeurEau` et `description`."
    ),
    "get_pdl_rattachement_summary": (
        "Aperçu, sans rien modifier, de ce que ferait modifier_rattachement_pdl : "
        "rattachement actuel et cible, répartition sur les sites et bâtiments "
        "(`repartitionPerdue`) ou armoire (`armoirePerdue`) qui seraient "
        "supprimées, nombre de consommations et de livraisons, conservées. À "
        "présenter au membre avant de demander son accord pour le changement. "
        "422 pour un PDL non électricité (il ne peut pas passer en éclairage public)."
    ),
    "replace_pdl_rattachement": (
        "Change le rattachement d'un PDL électricité, dans un sens ou dans "
        "l'autre. `type` armoire_eclairage : la répartition sur les sites et "
        "bâtiments est supprimée, `armoire` (nom et/ou clé BAN) facultative. "
        "`type` sites_batiments : l'armoire est supprimée, `distribution` sur au "
        "moins un site obligatoire (mêmes règles que creer_pdl). Perte "
        "définitive : revenir en arrière ne restaure rien. Numéro, consentement "
        "et consommations sont conservés. Appeler d'abord "
        "recapitulatif_rattachement_pdl, présenter au membre ce qui sera perdu et "
        "obtenir son accord explicite. 409 si le PDL a déjà ce rattachement."
    ),
    "create_armoire": (
        "Crée l'armoire d'un compteur d'éclairage public qui n'en a pas (`pdlId`) : "
        "nom usuel et/ou `adressePrincipale` (clé BAN d'une adresse avec numéro, "
        "obtenue avec localiser_parcelles), au moins l'un des deux. Ne jamais "
        "inventer le nom : le demander au membre. 409 si le PDL a déjà une "
        "armoire : utiliser alors modifier_armoire avec l'`id` de `armoire` "
        "donné par detail_pdl."
    ),
    "update_armoire": (
        "Modifie le nom et/ou l'adresse de l'armoire d'un compteur d'éclairage "
        "public (`armoire_id` = `armoire.id` de detail_pdl). Seuls les champs "
        "envoyés changent ; un champ ne peut pas être vidé depuis cet outil "
        "(passer par l'écran du PDL). Récapituler avant et après, et obtenir "
        "l'accord du membre."
    ),
    "list_energy_conversion_rates": (
        "Référentiel des facteurs de conversion en kWh d'énergie finale (PCI) : pour "
        "chaque couple (énergie, unité d'achat), le facteur de l'annexe I de l'arrêté "
        "du 10 avril 2020, celui qu'applique OPERAT, avec la version de l'annexe. "
        "C'est la table qui produit les `quantiteKwh` de consommations_site, "
        "consommations_pdl et livraisons_pdl ; une saisie en kWh sur une énergie hors "
        "table compte pour 1. Aucun paramètre."
    ),
    "get_pdl_deletion_summary": (
        "Aperçu, sans rien modifier, de ce que supprimerait supprimer_pdl : sites "
        "et bâtiments qui seraient détachés, nombre de consommations et de "
        "livraisons supprimées. À présenter au membre avant de demander son "
        "accord pour la suppression."
    ),
    "retrieve_consommations_pdl": (
        "Relance la récupération des consommations mensuelles Enedis d'un PDL "
        "électricité sur une période (`dateDebut`, `dateFin`, bornes par défaut : "
        "l'historique complet), dans une tâche asynchrone : la réponse donne un "
        "`jobId` à suivre avec statut_recuperation_consommations_pdl. Inutile "
        "juste après creer_pdl (la collecte démarre seule) ; utile quand "
        "statut_collecte_pdl indique un échec ou un historique incomplet. Exige un "
        "consentement Enedis actif (403 sinon) ; 409 si une récupération est déjà "
        "en cours ; les saisies manuelles ne sont jamais modifiées."
    ),
    "get_fetch_consommations_job": (
        "Statut d'une récupération Enedis lancée par recuperer_consommations_pdl "
        "(`jobId`) : en attente, en cours, terminée (nombre de mois récupérés) ou "
        "en erreur. Proposer de revérifier dans une minute plutôt que d'interroger "
        "en boucle."
    ),
    "list_consommations_by_site": (
        "Consommations et livraisons mensuelles et annuelles de chaque PDL rattaché "
        "à un site, déjà proratisées par son taux d'affectation au site. `annee` "
        "filtre les vues mensuelles. Pour comparer des sites, appeler l'outil une "
        "fois par site et agréger les vues annuelles. Si consentement_organisme "
        "indique `collecteSimulee`, préciser que les valeurs sont simulées. Un site "
        "sans PDL renvoie une liste vide : voir alors statut_collecte_pdl."
    ),
    "list_totaux_annuels_by_site": (
        "Total annuel d'un site toutes énergies confondues, en kWh d'énergie "
        "finale (`quantiteKwh`) et ajusté au climat (`quantiteKwhAjustee`), avec "
        "le détail par énergie et le nombre de PDL. C'est la somme des vues "
        "annuelles de consommations_site : l'appeler plutôt que d'additionner "
        "soi-même. `complet` à false signale un PDL non convertible ou une année "
        "incomplète : le dire à l'utilisateur. Pour le détail par PDL ou les mois, "
        "consommations_site."
    ),
    # Consommations of network PDLs
    "list_consommations_pdls": (
        "Consommations mensuelles brutes d'un PDL réseau (`pdlId` obligatoire, "
        "`annee` et `mois` optionnels), du mois le plus récent au plus ancien, "
        "paginées. Chaque ligne porte un `statut` : `api` (télérelevé), "
        "`manuelle`, `conflit` (valeur manuelle et télérelevée différentes, à "
        "trancher avec arbitrer_consommation_pdl) ou `correction_manuelle`. "
        "Quantités dans l'unité du PDL (detail_pdl), non proratisées : pour une "
        "vue par site, utiliser consommations_site. Point d'entrée pour "
        "l'identifiant d'une ligne avant modifier_consommation_pdl, "
        "arbitrer_consommation_pdl ou supprimer_consommation_pdl. Réservé aux "
        "PDL réseau : un compteur d'eau n'a qu'un volume par année, voir "
        "consommations_eau."
    ),
    "list_consommations_pdl_annuelles": (
        "Totaux annuels d'un PDL réseau de 2021 à l'année en cours, avec `statut` "
        "(`renseignee`, `annee_en_cours`, `conflit`, `donnee_manquante`), "
        "`moisManquants` et `moisEnConflit`. Pour repérer les trous et les "
        "conflits avant de proposer une saisie ou un arbitrage."
    ),
    "get_consommation_pdl": (
        "Une ligne de consommation par son identifiant, avec le même `statut` que "
        "consommations_pdl."
    ),
    "create_consommation_pdl_endpoint": (
        "Saisit la consommation manuelle d'un mois pour un PDL réseau (`pdlId`, "
        "`annee`, `mois`, `consommation` dans l'unité du PDL, `cout` optionnel). "
        "Le mois le plus récent saisissable est le mois précédent. 409 si le mois "
        "est déjà couvert, par une saisie ou par un télérelevé : ne pas réessayer, "
        "utiliser corriger_consommation_pdl, qui traite tous les cas en un appel. "
        "Plusieurs mois : saisir_consommations_pdl. PDL hors réseau : "
        "saisir_livraison. Compteur d'eau : saisir_consommations_eau. "
        "Récapituler (PDL, mois, valeur) et obtenir l'accord du membre "
        "avant d'appeler cet outil."
    ),
    "update_consommation_pdl_endpoint": (
        "Modifie une ligne de consommation (identifiant obtenu par "
        "consommations_pdl) : `consommation`, `cout`. Sur un mois télérelevé, "
        "envoyer `consommation` seule met la ligne en `conflit` : joindre "
        "`sourceRetenue=manuelle` et `motif` dans le même appel, ou préférer "
        "arbitrer_consommation_pdl. La valeur télérelevée elle-même n'est jamais "
        "modifiable. Pour fixer la valeur d'un mois sans gérer ces cas, "
        "corriger_consommation_pdl."
    ),
    "arbitrer_consommation_pdl_endpoint": (
        "Tranche le conflit entre valeur manuelle et télérelevée d'une ligne "
        "(`statut=conflit`) : `sourceRetenue` (`manuelle` ou `api`), `motif` "
        "obligatoire (`motifPrecision` si `autre`), `consommation` optionnelle "
        "pour corriger la valeur manuelle dans le même appel (avec "
        "`sourceRetenue=manuelle`, y compris sur un mois uniquement télérelevé). "
        "C'est la voie pour corriger un mois télérelevé. Un nouvel appel remplace "
        "l'arbitrage précédent."
    ),
    "delete_consommation_pdl_endpoint": (
        "Supprime une ligne de consommation manuelle par son identifiant. Une "
        "ligne portant un télérelevé n'est jamais supprimable (409) : passer par "
        "arbitrer_consommation_pdl. Irréversible : récapituler (PDL, mois, "
        "valeur) et obtenir l'accord explicite du membre avant d'appeler."
    ),
    # Water meters (annual volumes)
    "list_consommations_eau_annuelles": (
        "Historique annuel d'un compteur d'eau (`pdlId` obligatoire) : pour "
        "chaque année, de la première saisie à l'année en cours, le volume en m³ "
        "et son auteur, ou `volume` null quand l'année n'a pas été saisie (ce "
        "n'est pas une consommation nulle). Point d'entrée avant "
        "modifier_consommation_eau, supprimer_consommations_eau ou "
        "saisir_consommations_eau. L'eau ne se saisit qu'à l'année : pour un PDL "
        "réseau, consommations_pdl."
    ),
    "list_consommations_eau_by_site": (
        "Part d'eau d'un site : chaque compteur d'eau rattaché, avec son taux "
        "d'affectation et ses volumes annuels déjà proratisés. Pour la courbe "
        "annuelle du site, additionner les volumes des compteurs. Les vues "
        "d'énergie (consommations_site, totaux_annuels_site) n'incluent jamais "
        "l'eau."
    ),
    "update_consommation_eau": (
        "Corrige le volume d'une année d'un compteur d'eau (identifiant obtenu "
        "par consommations_eau) : `volume` en m³, positif ou nul. Enregistré "
        "immédiatement ; l'auteur et la date de la modification sont mis à jour. "
        "Pour une année qui n'a pas encore de valeur, saisir_consommations_eau. "
        "Récapituler (compteur, année, ancien et nouveau volume) et obtenir "
        "l'accord du membre."
    ),
    "delete_consommations_eau": (
        "Supprime plusieurs années d'un compteur d'eau en une action (`pdlId`, "
        "`annees` répété). Une année déjà absente est ignorée. Irréversible : "
        "récapituler (compteur, années, volumes) et obtenir l'accord explicite du "
        "membre avant d'appeler."
    ),
    # Livraisons of off-network PDLs
    "list_livraisons_by_pdl": (
        "Livraisons d'un PDL hors réseau (`pdlId` obligatoire), de la plus "
        "récente à la plus ancienne, paginées : date, quantité et unité, coût, "
        "stock avant livraison. Quantités non proratisées : pour une vue par "
        "site, consommations_site. Point d'entrée pour l'identifiant d'une "
        "livraison avant modifier_livraison ou supprimer_livraison."
    ),
    "list_livraisons_pdl_annuelles": (
        "Totaux annuels des livraisons d'un PDL hors réseau de 2021 à l'année en "
        "cours, dans l'unité du PDL, avec `statut` (`renseignee`, "
        "`annee_en_cours`, `aucune_livraison`) et `nombreLivraisons`."
    ),
    "get_livraison_pdl": "Une livraison par son identifiant.",
    "create_livraison_pdl_endpoint": (
        "Enregistre une livraison d'énergie sur un PDL hors réseau (fioul, bois, "
        "GPL, granulés…) : `pdlId`, `dateLivraison`, `quantiteLivree`, `unit` "
        "(par défaut l'unité du PDL, voir detail_pdl ; une unité incompatible "
        "avec l'énergie est refusée), `cout` et `stockAvantLivraison` "
        "optionnels. Plusieurs livraisons : saisir_livraisons. PDL réseau : "
        "saisir_consommation_pdl. Récapituler (PDL, "
        "date, quantité, unité) et obtenir l'accord du membre avant "
        "d'appeler cet outil."
    ),
    "update_livraison_pdl_endpoint": (
        "Modifie une livraison (identifiant obtenu par livraisons_pdl) : date, "
        "quantité, unité, coût, stock avant livraison. Seuls les champs fournis "
        "changent."
    ),
    "delete_livraison_pdl_endpoint": (
        "Supprime une livraison par son identifiant. Irréversible : récapituler "
        "(PDL, date, quantité) et obtenir l'accord explicite du membre "
        "avant d'appeler."
    ),
    # Public lighting (per OP and year)
    "list_public_lighting_consumptions": (
        "Consommations annuelles d'éclairage public d'un organisme (`opId` "
        "obligatoire, `annee` optionnelle) : `nombrePointsLumineux` et "
        "`donneePointsLumineux` (consommation de l'ensemble des points lumineux). "
        "Une ligne au plus par année. Point d'entrée pour l'identifiant d'une "
        "ligne avant modifier_consommation_eclairage_public ou "
        "supprimer_consommation_eclairage_public."
    ),
    "get_public_lighting_consumption": (
        "Une ligne annuelle d'éclairage public par son identifiant."
    ),
    "create_public_lighting_consumption": (
        "Enregistre l'éclairage public d'un organisme pour une année (`opId`, "
        "`annee` ≥ 2021, `nombrePointsLumineux`, `donneePointsLumineux`). Si "
        "l'année existe déjà, la ligne est remplacée entièrement : vérifier avec "
        "consommations_eclairage_public, récapituler anciennes et nouvelles "
        "valeurs et obtenir l'accord du membre avant d'appeler. Pour "
        "changer un seul champ, modifier_consommation_eclairage_public."
    ),
    "update_public_lighting_consumption": (
        "Modifie un ou deux champs d'une ligne annuelle d'éclairage public "
        "(identifiant obtenu par consommations_eclairage_public)."
    ),
    "delete_public_lighting_consumption": (
        "Supprime une ligne annuelle d'éclairage public par son identifiant. "
        "Irréversible : récapituler (organisme, année, valeurs) et obtenir "
        "l'accord explicite du membre avant d'appeler."
    ),
    # Vehicle fleet (per OP and year)
    "list_vehicle_consumptions": (
        "Consommations annuelles de la flotte de véhicules d'un organisme "
        "(`opId` obligatoire, `annee` optionnelle) : pour chaque énergie "
        "(`essence`, `diesel`, `gaz`, `electrique`) la valeur, l'unité (`litre` "
        "ou `kwh`) et le nombre de véhicules. Une ligne au plus par année. Point "
        "d'entrée pour l'identifiant d'une ligne avant "
        "modifier_consommation_vehicules."
    ),
    "get_vehicle_consumption": (
        "Une ligne annuelle de consommations véhicules par son identifiant."
    ),
    "update_vehicle_consumption": (
        "Modifie les énergies fournies d'une ligne annuelle véhicules existante "
        "(identifiant obtenu par consommations_vehicules) ; les énergies absentes "
        "de l'appel restent inchangées. Pour une année sans ligne, ou sans "
        "identifiant en main, utiliser saisir_consommation_vehicules."
    ),
    "delete_vehicle_consumption": (
        "Supprime la ligne annuelle véhicules (les quatre énergies) par son "
        "identifiant. Irréversible : récapituler (organisme, année) et obtenir "
        "l'accord explicite du membre avant d'appeler."
    ),
}

# Routes of the included routers that make no sense as tools for the internal
# team: file uploads, the Excel export of the PDLs (a binary file, the list
# tool returns the same data), the "my own requests" / "my own state" views, the API's
# PDL deletion (replaced by the guarded ``supprimer_pdl`` toolbox route), the
# full replacements (PUT) of a consommation or a livraison (PATCH covers the
# need, and the PUT of a consommation cannot resolve a conflict), the bulk
# deletions of a PDL's consommations or livraisons, and the vehicle POST that
# silently resets to zero every energy left out of the payload.
MCP_EXCLUDED_ROUTES = [
    RouteMap(
        methods=["DELETE"], pattern=r"^/pdls/\{pdl_id\}$", mcp_type=MCPType.EXCLUDE
    ),
    RouteMap(methods=["GET"], pattern=r"^/pdls/export$", mcp_type=MCPType.EXCLUDE),
    RouteMap(pattern=r".*/controle-fichier$", mcp_type=MCPType.EXCLUDE),
    RouteMap(pattern=r".*/mine$", mcp_type=MCPType.EXCLUDE),
    RouteMap(pattern=r".*/state$", mcp_type=MCPType.EXCLUDE),
    RouteMap(methods=["POST"], pattern=r"^/demandes-acces$", mcp_type=MCPType.EXCLUDE),
    RouteMap(
        methods=["POST"], pattern=r"^/demandes-creation-op$", mcp_type=MCPType.EXCLUDE
    ),
    RouteMap(
        methods=["PUT"],
        pattern=r"^/consommations-pdl/\{consommation_pdl_id\}$",
        mcp_type=MCPType.EXCLUDE,
    ),
    RouteMap(
        methods=["PUT"],
        pattern=r"^/livraisons-pdl/\{livraison_id\}$",
        mcp_type=MCPType.EXCLUDE,
    ),
    RouteMap(
        methods=["DELETE"], pattern=r"^/consommations-pdl$", mcp_type=MCPType.EXCLUDE
    ),
    RouteMap(
        methods=["POST"], pattern=r"^/consommations-eau$", mcp_type=MCPType.EXCLUDE
    ),
    RouteMap(
        methods=["DELETE"], pattern=r"^/livraisons-pdl$", mcp_type=MCPType.EXCLUDE
    ),
    RouteMap(
        methods=["POST"],
        pattern=r"^/consommations-vehicules$",
        mcp_type=MCPType.EXCLUDE,
    ),
]

# POST routes that replace the existing record of the same key instead of
# adding one ("create or replace"): destructive and replayable, like a PUT,
# whatever their method says. Keyed by operationId (handler name).
MCP_REPLACING_POST_OPERATIONS = frozenset({"create_public_lighting_consumption"})
# POST routes that converge on the same state when replayed without destroying
# anything: the correction of a month sets its value, a confirmed bulk entry
# replayed finds its months already entered, and a vehicle entry only overwrites
# the energies it is given. Non-destructive and idempotent.
MCP_IDEMPOTENT_POST_OPERATIONS = frozenset(
    {
        "corriger_consommation_pdl",
        "saisir_consommations_pdl",
        "saisir_consommations_eau",
        "saisir_consommation_vehicules",
    }
)


def _tag_tool_from_route(
    route: HTTPRoute,
    component: OpenAPITool | OpenAPIResource | OpenAPIResourceTemplate,
) -> None:
    """Describe, tag and annotate every tool from its route.

    Included API routes get the model-facing description of
    :data:`MCP_TOOL_DESCRIPTIONS` when they have one.

    A non-GET route modifies data: it gets the :data:`MCP_WRITE_TAG` the write
    mode middleware relies on, and MCP annotations derived from the method so
    the client only warns for what can destroy or overwrite.
    """
    if not isinstance(component, OpenAPITool):
        return
    if route.operation_id in MCP_TOOL_DESCRIPTIONS:
        component.description = MCP_TOOL_DESCRIPTIONS[route.operation_id]
    method = route.method.upper()
    if method == "GET":
        component.annotations = ToolAnnotations(
            read_only_hint=True, open_world_hint=False
        )
        return
    component.tags.add(MCP_WRITE_TAG)
    # POST creates or moves a state forward (additive, not replayable),
    # PATCH overwrites fields (same result when replayed), DELETE removes.
    # A replacing POST (see MCP_REPLACING_POST_OPERATIONS) behaves like a PUT,
    # an idempotent one (MCP_IDEMPOTENT_POST_OPERATIONS) is replayable only.
    replaces = method != "POST" or route.operation_id in MCP_REPLACING_POST_OPERATIONS
    component.annotations = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=replaces,
        idempotent_hint=replaces
        or route.operation_id in MCP_IDEMPOTENT_POST_OPERATIONS,
        open_world_hint=False,
    )


def _request_state_security() -> RequestStateSecurity:
    """Key sealing the elicitation state between rounds, shared by every worker.

    Derived from ``SECRET_KEY`` so a round answered on another Gunicorn worker
    (or replica) still verifies; the default ephemeral key is per process.
    """
    secret = get_cryptography_settings().secret_key
    return RequestStateSecurity(keys=[derive_secret("mcp-request-state", secret)])


def _build_auth() -> AuthProvider:
    """Personal keys alone, or behind the OAuth server when enabled.

    ``MultiAuth`` tries the OAuth server first (its own JWTs), then the key
    verifier, so the team's keys keep working next to the end users' OAuth
    connections. The OAuth routes and metadata come from the server only.
    """
    mcp_settings = get_mcp_settings()
    scopes = offered_scopes(mcp_settings.write_mode)
    key_verifier = McpKeyVerifier(scopes=scopes)
    if not mcp_settings.oauth_enabled:
        return key_verifier
    return MultiAuth(
        server=build_oauth_proxy(MCP_PATH, scopes), verifiers=[key_verifier]
    )


def _server_icon() -> Icon:
    """The IPPER logo as the icon of the server, for the OAuth consent page."""
    encoded = base64.b64encode(MCP_LOGO_PATH.read_bytes()).decode("ascii")
    return Icon(src=f"data:image/svg+xml;base64,{encoded}", mime_type="image/svg+xml")


def build_mcp_server() -> FastMCP:
    """Build the FastMCP server: toolbox tools, authentication, middlewares."""
    settings = get_settings()
    mcp = FastMCP.from_fastapi(
        create_mcp_toolbox_app(),
        name=mcp_server_name(settings.environment),
        instructions=MCP_INSTRUCTIONS,
        # Shown by the OAuth consent page: the server name links to the app.
        website_url=settings.front_url,
        icons=[_server_icon()],
        route_maps=MCP_EXCLUDED_ROUTES,
        mcp_names=MCP_TOOL_NAMES,
        mcp_component_fn=_tag_tool_from_route,
        auth=_build_auth(),
        # Outermost first: the audit journals every round, confirmation included.
        middleware=[
            McpAuditMiddleware(),
            McpWriteModeMiddleware(get_mcp_settings().write_mode, settings.environment),
        ],
        request_state_security=_request_state_security(),
    )

    # Native tool, outside the route hook: annotated by hand.
    @mcp.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def ping(ctx: Context) -> str:
        """Check the connection to the IPPER MCP server.

        Returns the MCP protocol version negotiated with the client.
        """
        return f"pong (protocol={ctx.request_context.protocol_version})"

    register_resources(mcp)
    register_prompts(mcp)
    return mcp


@lru_cache
def get_mcp_http_app() -> StarletteWithLifespan:
    """ASGI application of the MCP server, served at ``MCP_PATH`` by the API.

    Stateless mode: the backend runs several Gunicorn workers and the FastMCP
    sessions live in a worker's memory, so each request must be self-contained.
    """
    return build_mcp_server().http_app(path=MCP_PATH, stateless_http=True)


def mount_mcp(app: FastAPI) -> None:
    """Serve the MCP application from the API: protocol endpoint and OAuth routes.

    The protocol endpoint is a plain route at ``MCP_PATH`` (see its comment).
    With OAuth enabled, the FastMCP application also carries the authorization
    server: its RFC 8414/9728 metadata routes are absolute (``/.well-known/...``
    at the host root, as the clients expect them) and are added one by one;
    everything else (``/authorize``, ``/token``, ``/register``, ``/consent``,
    the identity provider callback) is mounted under ``MCP_PATH``, where the OAuth
    base URL points.
    """
    mcp_app = get_mcp_http_app()
    app.add_route(
        MCP_PATH,
        mcp_app,
        methods=MCP_HTTP_METHODS,
        include_in_schema=False,
    )
    if not get_mcp_settings().oauth_enabled:
        return
    for route in mcp_app.routes:
        if not isinstance(route, Route) or not route.path.startswith("/.well-known/"):
            continue
        methods = sorted(route.methods or {"GET"})
        app.add_route(route.path, mcp_app, methods=methods, include_in_schema=False)
        if route.path == AUTHORIZATION_SERVER_METADATA_PATH:
            # The issuer has a path (``<origin>/api/mcp``): RFC 8414 clients look
            # for its metadata with the path appended to the well-known URL,
            # and others under the issuer itself (served by the mount below).
            app.add_route(
                f"{route.path}{MCP_PATH}",
                route.endpoint,
                methods=methods,
                include_in_schema=False,
            )
    app.mount(MCP_PATH, mcp_app)
