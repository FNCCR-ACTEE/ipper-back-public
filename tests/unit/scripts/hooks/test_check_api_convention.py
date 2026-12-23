"""Unit tests for the IPPER API REST convention hook."""

import ast
import textwrap

from scripts.hooks.check_api_convention import APIConventionsChecker


def _check(source: str) -> list[str]:
    """Run the checker on a Python source snippet and return the messages."""
    checker = APIConventionsChecker("app/controllers/v1/routes/sample.py")
    checker.visit(ast.parse(textwrap.dedent(source)))
    return [message for _lineno, message in checker.errors]


class TestRouterPrefix:
    def test_singleton_health_prefix_is_accepted(self):
        """
        GIVEN a router whose prefix is the singleton /health
        WHEN the checker visits the file
        THEN no plural violation is reported
        """
        errors = _check('router = APIRouter(prefix="/health")\n')

        assert errors == []

    def test_singular_simple_resource_is_rejected(self):
        """
        GIVEN a router whose prefix is a singular simple resource
        WHEN the checker visits the file
        THEN a plural violation is reported
        """
        errors = _check('router = APIRouter(prefix="/batiment")\n')

        assert any("devrait être au pluriel" in error for error in errors)


class TestEndpointFunctionNames:
    def test_sub_collection_get_accepts_list_prefix(self):
        """
        GIVEN a GET route with a path param followed by a plural noun (/{site_id}/adresses)
        WHEN the handler is named list_site_adresses
        THEN no violation is reported
        """
        errors = _check(
            '''
            @router.get("/{site_id}/adresses")
            async def list_site_adresses(site_id: str):
                pass
            '''
        )

        assert errors == []

    def test_sub_collection_get_rejects_get_prefix(self):
        """
        GIVEN a GET route with a path param followed by a plural noun
        WHEN the handler is named with the detail prefix get_
        THEN the checker asks for list_
        """
        errors = _check(
            '''
            @router.get("/{site_id}/adresses")
            async def get_site_adresses(site_id: str):
                pass
            '''
        )

        assert any("devrait commencer par 'list_'" in error for error in errors)

    def test_compound_action_segment_stays_a_detail_route(self):
        """
        GIVEN a GET route with a path param followed by a compound segment
        WHEN the handler is named with the detail prefix get_
        THEN no violation is reported (an action/state is not a sub-collection)
        """
        errors = _check(
            '''
            @router.get("/{pdl_id}/fetch-consommations")
            async def get_fetch_consommations_job(pdl_id: str):
                pass
            '''
        )

        assert errors == []

    def test_detail_get_with_latin_plural_segment_stays_a_detail_route(self):
        """
        GIVEN a GET route ending with a segment in -us (status)
        WHEN the handler is named get_...
        THEN no violation is reported
        """
        errors = _check(
            '''
            @router.get("/{op_id}/status")
            async def get_declaration_status(op_id: str):
                pass
            '''
        )

        assert errors == []

    def test_business_verbs_import_and_verifier_are_accepted(self):
        """
        GIVEN POST routes whose handlers use the business verbs import_ and verifier_
        WHEN the checker visits the file
        THEN no create_ prefix violation is reported
        """
        errors = _check(
            '''
            @router.post("/import")
            async def import_sites(file: bytes):
                pass

            @router.post("/{site_id}/verifier")
            async def verifier_site(site_id: str):
                pass
            '''
        )

        assert errors == []

    def test_generic_post_without_create_prefix_is_rejected(self):
        """
        GIVEN a POST route whose handler uses neither create_ nor a business verb
        WHEN the checker visits the file
        THEN a prefix violation is reported
        """
        errors = _check(
            '''
            @router.post("")
            async def make_site(payload: dict):
                pass
            '''
        )

        assert any("devrait commencer par 'create_'" in error for error in errors)
