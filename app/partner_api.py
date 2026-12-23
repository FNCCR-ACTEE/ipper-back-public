"""Public partner sub-application.

A dedicated FastAPI app, mounted at ``/api/partner`` by :func:`app.api.create_app`,
that exposes **only** the partner data surface
(``app/controllers/v1/partner_routes``) authenticated by **API key** — never the
JWT routes. It carries its own OpenAPI schema and Swagger UI so a partner can:

- read the doc at ``/api/partner/docs`` (no VPN / no JWT required once the
  reverse proxy routes it publicly — an infra concern, prod only);
- paste the API key created by an IPPER admin into the Swagger *Authorize*
  button (the ``PartnerApiKey`` scheme, named on the router's ``HTTPBearer``
  dependency — see ``app/controllers/dependencies/partner_auth.py``);
- call ``/api/partner/v1/sites`` and the other read endpoints, and
  ``/api/partner/v1/sites/import`` (the one write endpoint).

The contract is versioned: ``PARTNER_API_PATH_VERSION`` is the path version
(``v1``), only changed by a breaking change, and ``PARTNER_API_VERSION`` the
contract version shown in the Swagger header, bumped by every pull request that
changes the committed contract (``docs/api/partner-openapi-v1.json``, see
``scripts/export_partner_openapi.py``). The compatibility rule and the version
log are part of the Swagger description below.

Network exposure (opening ``/api/partner/*`` without VPN) is handled at the
reverse proxy / infra layer, not here.
"""

import logging
import re

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute

from app.controllers.v1.partner_routes import partner
from app.core.constants import APP_CONTACT, APP_LICENSE_INFO
from app.core.settings import get_settings
from app.exceptions.base import BaseError
from app.exceptions.handler import (
    base_error_handler,
    request_validation_error_handler,
)
from app.middlewares.logging import LoggingMiddleware


logger = logging.getLogger(__name__)

PARTNER_APP_NAME = "IPPER — API Partenaire"

# Path version of the partner API (``/api/partner/v1/...``). Only a breaking
# change opens a new one, served next to this one during a transition period.
PARTNER_API_PATH_VERSION = "v1"
# Version of the partner contract, shown in the Swagger header. Independent of
# ``settings.version`` (the internal API): bumped by the pull request that
# changes the committed contract (docs/api/partner-openapi-v1.json), minor for
# an addition, patch for a wording change. Never a major bump here: a breaking
# change is a new ``PARTNER_API_PATH_VERSION``.
PARTNER_API_VERSION = "1.6.0"
# Version log rendered at the end of the Swagger description, the announcement
# channel of the contract. Newest first; the head entry is PARTNER_API_VERSION.
PARTNER_API_CHANGELOG: tuple[tuple[str, str], ...] = (
    (
        "1.6.0",
        "stats/activite : bloc `retention` (26 cohortes hebdomadaires de comptes, "
        "actifs et revenus à S+1, S+4 et S+12, null tant que la semaine n'est pas "
        "écoulée, 0 pour une cohorte vide) avec le paramètre `segmenterPar` (segment ou origine) ; "
        "`comptes.liste` (un élément par compte créé sur la période : segment, "
        "origine, première connexion, premier site, première saisie, premier "
        "mandat) ; `actions.parSource` et `parSource` par utilisateur (canal ui "
        "ou mcp des actions des comptes ; les actions partenaires et système "
        "restent dans `actions.systeme`) ; `connexions` compté sur le journal des connexions et non "
        "plus sur les sessions, donc sans purge à 30 jours.",
    ),
    (
        "1.5.0",
        "sites : `motifAjustement` sur chaque site de `GET /sites`, le motif "
        "d'absence d'ajustement climatique au dernier recalcul (site_non_localise, "
        "site_sans_station, usage_non_renseigne, usage_sans_categorie, "
        "normale_insuffisante, site_sans_surface_chauffee), null quand le site est "
        "ajusté ou n'a rien à corriger.",
    ),
    (
        "1.4.0",
        "ajustement climatique : `recalculEnCours` sur le bloc `ajustement` (un "
        "recalcul des facteurs du site est en attente, le facteur ou le motif "
        "peuvent être périmés) et motif `recalcul_en_cours` à la place d'un motif "
        "périmé tant qu'il n'y a pas de facteur ; `partAjustee` (0 à 1) et "
        "`sitesNonAjustes` (site, taux, motif) sur les vues PDL quand un PDL réparti "
        "sur plusieurs sites n'est ajusté qu'en partie, null sur les vues par site.",
    ),
    (
        "1.3.1",
        "bâtiments : `estChauffeRefroidi` a trois valeurs, true = oui, false = non, "
        "null = non renseigné (valeur par défaut). Les « non » hérités de l'import "
        "initial ont été repris en non renseigné : attendez-vous à beaucoup plus de "
        "null et presque plus de false.",
    ),
    (
        "1.3.0",
        "ajustement climatique : motif `usage_non_renseigne` (site sans usage, "
        "distinct de `usage_sans_categorie`) ; un bâtiment au statut "
        "chauffé/refroidi non précisé compte toute sa surface plancher comme "
        "chauffée ; `estApproximatif` sur le bloc `ajustement` quand la part "
        "chauffée est estimée faute de surface déclarée (bâtiment sans surface "
        "plancher, ou bâtiment chauffé ou non précisé sans surface chauffée) ; "
        "motif `site_sans_surface_chauffee` dès que tous les bâtiments sont "
        "déclarés non chauffés, avec ou sans surface plancher.",
    ),
    (
        "1.2.0",
        "points de livraison : nouveau type « Eau » (`typeEnergie` = `eau`, "
        "unité m³, champ `distributeurEau`), compteur sans consentement "
        "(`mandatStatus` = `not_applicable`). `GET /pdl` et `GET /pdl/{id}` "
        "peuvent désormais renvoyer une variante supplémentaire, le compteur "
        "d'eau : les variantes existantes gardent leur forme, mais un client "
        "doit tolérer une variante qu'il ne connaît pas. Filtre `typeEnergie` "
        "sur `GET /pdl`.",
    ),
    (
        "1.1.0",
        "points de livraison : compteurs d'éclairage public, champs "
        "`typeRattachement` et `armoire` (nom et adresse BAN), filtre "
        "`typeRattachement` sur `GET /pdl` ; `estOrphelin` vaut toujours `false` "
        "pour un compteur d'éclairage public.",
    ),
    (
        "1.0.0",
        "version initiale : sites et bâtiments, points de livraison et énergies, "
        "flotte de véhicules, éclairage public, statistiques, import de sites, "
        "`GET /me`.",
    ),
)

# Markdown, rendered by Swagger UI. ``{front_url}`` and ``{changelog}`` are
# filled at app creation.
PARTNER_APP_DESCRIPTION_TEMPLATE = """\
API publique d'IPPER (Inventaire du Patrimoine Public, de l'Énergie et de la \
Rénovation), authentifiée par **clé d'API** : en-tête `Authorization: Bearer <clé>`, \
à coller dans le bouton *Authorize* ci-dessous pour essayer les routes.

Chaque clé porte une **portée** (tous les organismes publics, ou une liste \
d'organismes choisis) et des **données accessibles** (scopes). Chaque route \
indique le droit qu'elle exige :

- `sites_batiments:read` : sites et bâtiments ;
- `energies_pdl:read` : points de livraison (énergies et compteurs d'eau), \
consommations et livraisons \
(sans ce droit, le champ `pdls` des sites est vide) ;
- `flotte_vehicules:read` : consommations de la flotte de véhicules ;
- `eclairage_public:read` : consommations de l'éclairage public ;
- `stats:read` : statistiques d'usage de la plateforme (clés internes, tous les \
organismes) ;
- `administration:write` : import de sites et bâtiments (clés internes, tous les \
organismes).

Deux usages : une **clé interne**, créée par l'équipe IPPER pour un partenaire \
national ou un outil interne ; une **clé de collectivité**, créée par un \
administrateur d'organisme public pour ses propres outils, confinée à son \
organisme et limitée aux données en lecture. Les statistiques et l'import sont \
réservés aux clés internes. Les clés expirent à la date fixée à leur création et \
peuvent être révoquées à tout moment ; `GET /me` décrit la clé utilisée (portée, \
organismes, droits, expiration).

**Erreurs** : `401` clé absente, inconnue, révoquée ou expirée ; `403` droit \
manquant sur la donnée ou l'organisme demandé ; `404` ressource inconnue ; \
`422` paramètres invalides ; `429` limite de requêtes par minute de la clé \
dépassée, réessayer après le nombre de secondes de l'en-tête `Retry-After`.

**Versionnement** : l'API est publiée sous `/api/partner/v1/` et la version du \
contrat (`1.x.y`, affichée en tête de cette page) évolue sans changer ce chemin \
tant que la compatibilité est préservée. Peuvent apparaître à tout moment : une \
nouvelle route, un nouveau champ dans une réponse, une nouvelle variante d'une \
réponse polymorphe (un type de point de livraison de plus, à côté des variantes \
existantes qui gardent leur forme), un nouveau paramètre optionnel, un nouveau \
droit, une nouvelle valeur dans une énumération (toujours annoncée ci-dessous). \
Un client doit donc ignorer les champs qu'il ne connaît pas, tolérer une valeur \
d'énumération inconnue et une variante de réponse qu'il ne connaît pas. Ne \
changent jamais en v1 : les routes et champs existants (ni suppression, ni \
renommage), leur type et leur format, le caractère optionnel d'un paramètre, le \
sens des codes d'erreur. Toute évolution qui romprait cette règle est publiée \
sous `/api/partner/v2/` ; la v1 reste disponible pendant une période de \
transition annoncée avec la v2. Les évolutions sont annoncées sur cette page, \
dans le journal des versions ci-dessous.

Les clés se gèrent depuis l'application [IPPER]({front_url}).

**Journal des versions**

{changelog}
"""


def _render_changelog() -> str:
    """One Markdown bullet per entry of ``PARTNER_API_CHANGELOG``."""
    return "\n".join(
        f"- `{version}` — {entry}" for version, entry in PARTNER_API_CHANGELOG
    )


def partner_operation_id(route: APIRoute) -> str:
    """Operation id derived from the HTTP method and the path, never from the
    handler name (FastAPI's default), so renaming a Python function cannot
    change the contract: generated clients name their methods after it.

    ``GET /v1/sites/{site_id}`` → ``get_v1_sites_site_id``.
    """
    method = sorted(route.methods)[0].lower()
    path = re.sub(r"\W+", "_", route.path_format).strip("_")
    return f"{method}_{path}"


def create_partner_app() -> FastAPI:
    """Build the public partner sub-application (mounted at ``/api/partner``).

    The mount point (``/api/partner``) is provided by the parent app; the docs,
    OpenAPI schema and path version below are relative to it:
    ``/api/partner/docs``, ``/api/partner/openapi.json`` and
    ``/api/partner/v1/*``.
    """
    settings = get_settings()

    partner_app = FastAPI(
        title=PARTNER_APP_NAME,
        description=PARTNER_APP_DESCRIPTION_TEMPLATE.format(
            front_url=settings.front_url, changelog=_render_changelog()
        ),
        version=PARTNER_API_VERSION,
        contact=APP_CONTACT,
        license_info=APP_LICENSE_INFO,
        docs_url="/docs",
        openapi_url="/openapi.json",
        redoc_url=None,
        generate_unique_id_function=partner_operation_id,
    )

    # Logging only (its log lines are duplicated by the parent's instance,
    # which is harmless). The parent app's AuditHttpMiddleware already wraps
    # this mount (it audits *all* partner traffic, reads included — see
    # app/middlewares/audit.py), so registering it again here would write a
    # second audit row for every partner request, write endpoints included.
    # No CORS either: the partner API is key-authenticated (server-to-server);
    # a CORS policy will be defined with infra when/if a browser-based partner
    # front-end appears.
    partner_app.add_middleware(LoggingMiddleware)

    partner_app.include_router(
        partner.router,
        prefix=f"/{PARTNER_API_PATH_VERSION}",
    )

    @partner_app.get("/", include_in_schema=False)
    async def root():
        # /api/partner/ → the partner Swagger UI (mount path + docs_url).
        return RedirectResponse(url=f"{settings.api_prefix}/partner/docs")

    partner_app.add_exception_handler(BaseError, base_error_handler)
    partner_app.add_exception_handler(
        RequestValidationError, request_validation_error_handler
    )

    return partner_app
