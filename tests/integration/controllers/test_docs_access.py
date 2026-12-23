"""Integration tests for the documentation surface.

The main-app Swagger UI and OpenAPI schema are served by
app/controllers/documentation.py: public pages (restricting who may load them
is deferred to a dedicated ticket) enriched with the same-origin Authorize
pre-fill and the bijective logout bridge. The partner documentation is
untouched.
"""

from app.core.settings import get_settings


class TestMainDocsServed:
    """GET /api/docs and /api/openapi.json — public, with the session bridge."""

    async def test_docs_page_is_served_with_session_bridge(
        self, async_integration_client
    ):
        """
        GIVEN no authentication
        WHEN requesting the Swagger UI page
        THEN it is served and embeds the pre-fill and logout bridge script
        """
        response = await async_integration_client.get("/api/docs")

        assert response.status_code == 200
        assert "swagger" in response.text.lower()
        assert "preauthorizeApiKey" in response.text
        assert 'localStorage.getItem("app_token")' in response.text
        assert "/api/v1/auth/logout" in response.text
        # The pre-fill must wait for the loaded spec: preauthorizeApiKey is a
        # silent no-op while the security definitions are not resolved yet.
        assert "securityDefinitions()" in response.text

    async def test_docs_page_links_back_to_the_application(
        self, async_integration_client
    ):
        """
        GIVEN the served Swagger UI page
        WHEN inspecting the injected bridge script
        THEN it appends same-origin links back to the front and its backoffice
        """
        response = await async_integration_client.get("/api/docs")

        assert response.status_code == 200
        assert 'id="ipper-nav-links"' in response.text
        assert 'href="/"' in response.text
        assert 'href="/admin"' in response.text

    async def test_docs_page_persists_authorization(self, async_integration_client):
        """
        GIVEN the served Swagger UI page
        WHEN inspecting its configuration
        THEN persistAuthorization keeps the Authorize value across reloads
        """
        response = await async_integration_client.get("/api/docs")

        assert response.status_code == 200
        assert '"persistAuthorization": true' in response.text

    async def test_openapi_schema_is_served(self, async_integration_client):
        """
        GIVEN no authentication
        WHEN requesting the OpenAPI schema
        THEN the schema is served
        """
        response = await async_integration_client.get("/api/openapi.json")

        assert response.status_code == 200
        assert "openapi" in response.json()


class TestPartnerDocsUntouched:
    """The partner sub-application keeps its own documentation."""

    async def test_partner_docs_page_is_public(self, async_integration_client):
        """
        GIVEN no authentication at all
        WHEN requesting the partner Swagger UI
        THEN the page is served
        """
        response = await async_integration_client.get("/api/partner/docs")

        assert response.status_code == 200
        assert "swagger" in response.text.lower()

    async def test_partner_openapi_schema_is_public(self, async_integration_client):
        """
        GIVEN no authentication at all
        WHEN requesting the partner OpenAPI schema
        THEN the schema is served
        """
        response = await async_integration_client.get("/api/partner/openapi.json")

        assert response.status_code == 200
        assert "openapi" in response.json()

    async def test_partner_description_links_back_to_the_application(
        self, async_integration_client
    ):
        """
        GIVEN the partner OpenAPI schema
        WHEN reading its description
        THEN it explains the scopes and links to the IPPER front of this environment
        """
        response = await async_integration_client.get("/api/partner/openapi.json")

        description = response.json()["info"]["description"]
        assert f"[IPPER]({get_settings().front_url})" in description
        assert "`sites_batiments:read`" in description
        assert "`flotte_vehicules:read`" in description
        assert "`eclairage_public:read`" in description
        assert "clé de collectivité" in description
        assert "administrateur d'organisme public" in description
        assert "réservés aux clés internes" in description
        assert "`GET /me`" in description
        assert "**Erreurs**" in description
        assert "`401`" in description and "`403`" in description

    async def test_partner_operations_are_grouped_by_tag(
        self, async_integration_client
    ):
        """
        GIVEN the partner OpenAPI schema
        WHEN inspecting its operations
        THEN each one carries exactly one tag so the Swagger UI groups them by
             domain instead of piling everything under "default"
        """
        response = await async_integration_client.get("/api/partner/openapi.json")

        tags_by_operation = {
            f"{method.upper()} {path}": operation.get("tags")
            for path, operations in response.json()["paths"].items()
            for method, operation in operations.items()
        }
        assert all(len(tags or []) == 1 for tags in tags_by_operation.values()), (
            tags_by_operation
        )
        assert tags_by_operation["GET /v1/stats"] == ["stats"]
        assert tags_by_operation["POST /v1/sites/import"] == ["sites"]
        assert tags_by_operation["GET /v1/batiments/usages"] == ["batiments"]
        assert tags_by_operation["GET /v1/pdl/{pdl_id}"] == ["pdls"]
        assert tags_by_operation["GET /v1/consommations-pdl"] == [
            "consommations et livraisons"
        ]
        assert tags_by_operation["GET /v1/livraisons-pdl"] == [
            "consommations et livraisons"
        ]
        assert tags_by_operation["GET /v1/consommations-vehicules"] == ["vehicules"]
        assert tags_by_operation["GET /v1/consommations-eclairage-public"] == [
            "eclairage public"
        ]
        assert tags_by_operation["GET /v1/me"] == ["cle"]

    async def test_every_partner_operation_states_its_required_right(
        self, async_integration_client
    ):
        """
        GIVEN the partner OpenAPI schema
        WHEN reading each operation description
        THEN it opens with the right the route demands, derived from its
             authorization dependency, and names the right the route enforces
        """
        response = await async_integration_client.get("/api/partner/openapi.json")

        operations = {
            f"{method.upper()} {path}": operation
            for path, operations in response.json()["paths"].items()
            for method, operation in operations.items()
        }
        assert all(
            op["description"].startswith("Droit requis : ")
            for op in operations.values()
        ), {key: op["description"][:40] for key, op in operations.items()}
        assert operations["GET /v1/sites"]["description"].startswith(
            "Droit requis : `sites_batiments:read` sur chaque organisme"
        )
        assert operations["GET /v1/consommations-vehicules"]["description"].startswith(
            "Droit requis : `flotte_vehicules:read` sur chaque organisme"
        )
        assert operations["GET /v1/consommations-eclairage-public"][
            "description"
        ].startswith("Droit requis : `eclairage_public:read` sur chaque organisme")
        assert operations["GET /v1/batiments/usages"]["description"].startswith(
            "Droit requis : `sites_batiments:read` sur au moins un organisme"
        )
        assert operations["GET /v1/me"]["description"].startswith(
            "Droit requis : aucun, toute clé valide."
        )

    async def test_statistics_and_import_are_flagged_internal_only(
        self, async_integration_client
    ):
        """
        GIVEN the partner OpenAPI schema
        WHEN reading the statistics and import operations
        THEN each is flagged as reserved to internal keys in its summary and
             description, and no data route carries the flag
        """
        response = await async_integration_client.get("/api/partner/openapi.json")

        operations = {
            f"{method.upper()} {path}": operation
            for path, operations in response.json()["paths"].items()
            for method, operation in operations.items()
        }
        internal_only = {
            key
            for key, op in operations.items()
            if op["summary"].endswith("— réservé aux clés internes")
        }
        assert internal_only == {
            key for key in operations if key.startswith("GET /v1/stats")
        } | {"POST /v1/sites/import"}
        assert all(
            "**Réservé aux clés internes**" in operations[key]["description"]
            for key in internal_only
        )
        assert "GET /v1/batiments/usages" not in internal_only


class TestRootRedirect:
    """GET / leads to the front, not the documentation."""

    async def test_root_redirects_to_front(self, async_integration_client):
        """
        GIVEN a visitor on the app root
        WHEN following no redirect
        THEN they are sent to the front URL
        """
        response = await async_integration_client.get("/", follow_redirects=False)

        assert response.status_code in (302, 307)
        assert response.headers["location"] == get_settings().front_url
