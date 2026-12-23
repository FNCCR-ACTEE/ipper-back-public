"""Unit tests for the partner contract synchronisation hook.

The hook compares ``docs/api/partner-openapi-v1.json`` with the document the
code generates; these tests cover the drift summary it prints, on small
hand-made documents.
"""

from scripts.hooks.check_partner_openapi_sync import summarize_drift


def _document(
    *,
    version: str = "1.0.0",
    paths: dict | None = None,
    schemas: dict | None = None,
) -> dict:
    return {
        "info": {"version": version},
        "paths": paths if paths is not None else {"/v1/sites": {"get": {}}},
        "components": {
            "schemas": schemas if schemas is not None else {"SiteResponse": {}}
        },
    }


class TestSummarizeDrift:
    def test_identical_documents_give_no_line(self):
        """GIVEN two equal documents WHEN summarised THEN nothing is reported."""
        assert summarize_drift(_document(), _document()) == []

    def test_version_change_is_reported(self):
        """GIVEN a bumped version in the code WHEN summarised THEN one line names
        both versions."""
        lines = summarize_drift(_document(), _document(version="1.1.0"))

        assert lines == [
            "Version du contrat : 1.0.0 dans l'instantane, 1.1.0 dans le code"
        ]

    def test_added_and_removed_operations_are_reported(self):
        """GIVEN an operation added and another removed in the code
        WHEN summarised
        THEN each one is listed with its method and path, sorted
        """
        committed = _document(paths={"/v1/sites": {"get": {}}, "/v1/me": {"get": {}}})
        generated = _document(paths={"/v1/sites": {"get": {}, "post": {}}})

        lines = summarize_drift(committed, generated)

        assert lines == [
            "Operation POST /v1/sites : presente dans le code, absente de l'instantane",
            "Operation GET /v1/me : presente dans l'instantane, absente du code",
        ]

    def test_removed_schema_is_reported(self):
        """GIVEN a component schema dropped from the code WHEN summarised THEN it
        is named."""
        lines = summarize_drift(_document(), _document(schemas={}))

        assert lines == [
            "Schema 'SiteResponse' : present dans l'instantane, absent du code"
        ]

    def test_change_inside_an_operation_gives_one_generic_line(self):
        """GIVEN the same operations and schemas but a changed operation body
        WHEN summarised
        THEN one generic line points at the content, not an empty summary
        """
        generated = _document(paths={"/v1/sites": {"get": {"summary": "x"}}})

        lines = summarize_drift(_document(), generated)

        assert len(lines) == 1
        assert lines[0].startswith("Contenu d'une operation ou d'un schema modifie")
