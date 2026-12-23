"""Swagger UI and OpenAPI schema routes with same-origin session comfort.

The FastAPI auto-generated documentation routes are disabled on the main app
(see ``app/api.py``): this router serves them instead. Who may load them is
restricted at the reverse proxy, not here. On OVH, a dedicated Traefik router
limits both paths to the VPN ranges (``DOCS_IP_ALLOWLIST``, see
``deployment/docker-compose.yml``). On ADEME, both paths are refused on the
public (Cloudflare) hosts and only served on the direct
``*.direct.*.ademe-scw.fr`` hosts, which only the ADEME VPN reaches. The
served Swagger UI adds two same-origin behaviours the auto-generated page
cannot provide:

- **Authorize pre-fill**: the page shares the front's origin (Traefik
  ``PathPrefix(/api)``), so it reads ``localStorage.app_token`` and
  pre-authorizes the Bearer scheme. The token never transits through a URL
  or the server; an anonymous visitor simply gets an empty Authorize.
- **Bijective logout**: the Authorize-dialog Logout also ends the front
  session (server-side revocation + localStorage purge), and the front's
  logout purges Swagger's persisted authorization in return.
"""

import logging

from fastapi import APIRouter, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse

from app.core.constants import APP_NAME


logger = logging.getLogger(__name__)

router = APIRouter()

DOCS_URL = "/api/docs"
OPENAPI_URL = "/api/openapi.json"
# persistAuthorization keeps the Authorize value across page reloads.
SWAGGER_UI_PARAMETERS = {"persistAuthorization": True}

# Same-origin session bridge, injected into the served Swagger page:
# - pre-fills Authorize from localStorage.app_token (static script, no
#   server-side interpolation);
# - wraps Swagger's Logout so it also revokes the API session and purges the
#   front's tokens — including Swagger's own persisted "authorized" entry, so
#   nothing outlives the session in browser storage;
# - appends same-origin links back to the application and its backoffice at
#   the bottom of the rendered info block.
_SESSION_BRIDGE_SCRIPT = """
<script>
(function () {
  var STORAGE_KEYS = [
    "app_token",
    "app_token_expires_at",
    "app_refresh_token",
    "authorized",
  ];

  function frontLogout() {
    var token = window.localStorage.getItem("app_token");
    var purge = function () {
      STORAGE_KEYS.forEach(function (key) {
        window.localStorage.removeItem(key);
      });
    };
    if (!token) {
      purge();
      return;
    }
    fetch("/api/v1/auth/logout", {
      method: "POST",
      headers: { Authorization: "Bearer " + token },
    })
      .catch(function () {})
      .finally(purge);
  }

  var NAV_HTML =
    '<div id="ipper-nav-links" style="margin-top:1.5em">' +
    '<div><a href="/">\\u2190 Retour \\u00e0 IPPER</a></div>' +
    '<div><a href="/admin">\\u2190 Retour \\u00e0 IPPER ADMIN</a></div></div>';

  // The info block is rendered once the spec is loaded: append the
  // same-origin navigation links below its contact/license entries.
  var navAttempts = 0;
  var navTimer = setInterval(function () {
    if (++navAttempts > 200) {
      clearInterval(navTimer);
      return;
    }
    var info = document.querySelector(".information-container .info");
    if (!info) return;
    clearInterval(navTimer);
    if (!document.getElementById("ipper-nav-links")) {
      info.insertAdjacentHTML("beforeend", NAV_HTML);
    }
  }, 50);

  // FastAPI's template declares `const ui = SwaggerUIBundle(...)`: a
  // top-level const is a global lexical binding visible from this script,
  // but NOT a window.ui property — reference the binding itself, guarded by
  // typeof. preauthorizeApiKey is also a silent no-op until the OpenAPI
  // spec is loaded (the scheme must exist in the resolved security
  // definitions), so wait for them too.
  var attempts = 0;
  var timer = setInterval(function () {
    if (++attempts > 200) {
      clearInterval(timer);
      return;
    }
    var swagger = typeof ui !== "undefined" ? ui : window.ui;
    if (
      !swagger ||
      !swagger.specSelectors ||
      !swagger.specSelectors.securityDefinitions()
    ) {
      return;
    }
    clearInterval(timer);
    var token = window.localStorage.getItem("app_token");
    if (token) {
      swagger.preauthorizeApiKey("HTTPBearer", token);
    }
    var swaggerLogout = swagger.authActions.logout;
    swagger.authActions.logout = function (payload) {
      frontLogout();
      return swaggerLogout(payload);
    };
  }, 50);
})();
</script>
"""


@router.get(DOCS_URL, include_in_schema=False)
async def get_docs_page() -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url=OPENAPI_URL,
        title=f"{APP_NAME} - Swagger UI",
        swagger_ui_parameters=SWAGGER_UI_PARAMETERS,
    )
    html = page.body.decode("utf-8").replace(
        "</body>", f"{_SESSION_BRIDGE_SCRIPT}</body>"
    )
    return HTMLResponse(content=html)


@router.get(OPENAPI_URL, include_in_schema=False)
async def get_openapi_schema(request: Request) -> JSONResponse:
    return JSONResponse(request.app.openapi())
