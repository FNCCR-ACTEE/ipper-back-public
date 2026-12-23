"""The identifier safeguard of the MCP PDL deletion tools."""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.exceptions.pdl import PdlIdentifiantMismatchError
from app.mcp.routes.pdl import _ensure_identifier_matches


def _pdl(identifier: str | None) -> SimpleNamespace:
    return SimpleNamespace(id=uuid4(), pdl_identifier=identifier)


def test_matching_identifier_is_accepted_whatever_the_surrounding_spaces():
    # GIVEN a PDL and its identifier repeated with surrounding spaces
    pdl = _pdl("12345678901234")

    # WHEN checking the safeguard
    # THEN the deletion may proceed
    _ensure_identifier_matches(pdl, " 12345678901234 ")


@pytest.mark.parametrize(
    ("stored", "given"),
    [
        pytest.param("12345678901234", "12345678901235", id="other identifier"),
        pytest.param(None, "12345678901234", id="PDL without identifier"),
    ],
)
def test_other_identifier_is_refused(stored, given):
    # GIVEN a PDL and an identifier that is not its own
    pdl = _pdl(stored)

    # WHEN checking the safeguard
    # THEN the deletion is refused before anything is deleted
    with pytest.raises(PdlIdentifiantMismatchError):
        _ensure_identifier_matches(pdl, given)
