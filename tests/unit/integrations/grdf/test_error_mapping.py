"""Unit tests of the (endpoint, HTTP status, code) → exception mapping."""

from uuid import uuid4

import pytest

from app.exceptions.grdf import (
    GRDF_TRANSIENT_ERRORS,
    GrdfApiError,
    GrdfAuthError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesNotFoundError,
    GrdfDroitAccesRequiredError,
    GrdfError,
    GrdfHistoryDepthError,
    GrdfInvalidPeriodError,
    GrdfInvalidRequestError,
    GrdfPceNotFoundError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
    GrdfSyncDisabledError,
    GrdfTimeoutError,
    PDLNotGazNaturelError,
)
from app.integrations.grdf.error_mapping import (
    is_definitive_restitution_code,
    raise_for_statut_restitution,
)
from app.integrations.grdf.request import Endpoint


def _raised(endpoint, status, code, message="msg", identifiant="09999999900617"):
    with pytest.raises(GrdfError) as exc_info:
        raise_for_statut_restitution(
            endpoint, status, code, message, identifiant=identifiant
        )
    return exc_info.value


CP = Endpoint.CONSOS_PUBLIEES


@pytest.mark.parametrize(
    ("endpoint", "status", "code", "expected"),
    [
        (CP, 429, None, GrdfRateLimitError),
        (CP, 503, None, GrdfApiError),
        (CP, 408, None, GrdfApiError),
        (CP, 500, "2000000", GrdfApiError),
        (Endpoint.DROIT_ACCES, 500, "2000000001", GrdfApiError),
        (CP, 401, None, GrdfAuthError),
        (CP, 200, "2000100", GrdfRestitutionRetryError),
        (CP, 200, "1000001", GrdfDroitAccesRequiredError),
        (CP, 200, "1000014", GrdfDroitAccesRequiredError),
        (CP, 200, "1000012", GrdfDroitAccesRequiredError),
        (CP, 403, "1000002", GrdfDroitAccesRequiredError),
        (CP, 403, None, GrdfDroitAccesRequiredError),
        (Endpoint.CONSOS_INFORMATIVES, 200, "1000010", GrdfDroitAccesRequiredError),
        (Endpoint.DONNEES_CONTRACTUELLES, 200, "1000020", GrdfDroitAccesRequiredError),
        (Endpoint.DONNEES_TECHNIQUES, 200, "1000021", GrdfDroitAccesRequiredError),
        (CP, 400, "1000010", GrdfHistoryDepthError),
        (Endpoint.CONSOS_INFORMATIVES, 400, "1000030", GrdfHistoryDepthError),
        (CP, 400, "1000016", GrdfInvalidPeriodError),
        (Endpoint.DROIT_ACCES, 404, "1000000006", GrdfPceNotFoundError),
        (Endpoint.PREUVES, 404, "1000000001", GrdfDroitAccesNotFoundError),
        (Endpoint.DROIT_ACCES, 409, "1000000003", GrdfDroitAccesConflictError),
        (Endpoint.PREUVES, 409, "2000000005", GrdfDroitAccesConflictError),
        (Endpoint.DROIT_ACCES, 400, "2000000006", GrdfInvalidRequestError),
        (CP, 422, None, GrdfInvalidRequestError),
    ],
)
def test_mapping(endpoint, status, code, expected):
    exc = _raised(endpoint, status, code)

    assert type(exc) is expected
    assert exc.upstream_status in (status, None) or isinstance(
        exc, GrdfHistoryDepthError
    )
    if code is not None and not isinstance(exc, GrdfRateLimitError):
        assert exc.code == code


def test_numeric_codes_are_compared_as_strings():
    exc = _raised(CP, 200, 2000100)

    assert isinstance(exc, GrdfRestitutionRetryError) and exc.code == "2000100"


def test_patch_404_on_an_access_right_id_is_a_droit_not_found():
    exc = _raised(Endpoint.DROIT_ACCES, 404, "1000000001", identifiant="3edbd20d-34aa")

    assert isinstance(exc, GrdfDroitAccesNotFoundError)
    assert "3edbd20d-34aa" in exc.message


def test_messages_carry_the_grdf_detail():
    exc = _raised(CP, 200, "1000002", message="Aucun droit d'accès")

    assert exc.detail == "Aucun droit d'accès"
    assert "Aucun droit d'accès" in exc.message
    assert "09999999900617" in exc.message
    assert exc.status_code == 403


def test_transient_errors_exclude_auth_and_invalid_request():
    assert GrdfTimeoutError in GRDF_TRANSIENT_ERRORS
    assert GrdfRestitutionRetryError in GRDF_TRANSIENT_ERRORS
    assert GrdfAuthError not in GRDF_TRANSIENT_ERRORS
    assert GrdfInvalidRequestError not in GRDF_TRANSIENT_ERRORS
    assert GrdfDroitAccesRequiredError not in GRDF_TRANSIENT_ERRORS


def test_definitive_restitution_codes():
    assert is_definitive_restitution_code("1000002")
    assert is_definitive_restitution_code("1000021")
    assert not is_definitive_restitution_code("1000008")
    assert not is_definitive_restitution_code("2000100")
    assert not is_definitive_restitution_code(None)


def test_local_errors_reserved_for_the_collection_jobs():
    """Raised by IS-2051/IS-2053 (sync kill switch, non-gas PDL); defined here
    with the other GRDF errors so the whole family lives in one module."""
    disabled = GrdfSyncDisabledError()
    pdl_id = uuid4()
    not_gas = PDLNotGazNaturelError(pdl_id, "electricite")

    assert disabled.status_code == 503
    assert "GRDF_ADICT_SYNC_ENABLED" in disabled.message
    assert type(disabled) not in GRDF_TRANSIENT_ERRORS
    assert not_gas.status_code == 400
    assert (not_gas.pdl_id, not_gas.energy_class) == (pdl_id, "electricite")
    assert str(pdl_id) in not_gas.message
