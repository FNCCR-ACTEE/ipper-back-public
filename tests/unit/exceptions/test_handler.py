"""Unit tests of the shared exception handlers (BaseError, request validation)."""

import json
from unittest.mock import MagicMock
import uuid

from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
import pytest
from starlette.status import (
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_429_TOO_MANY_REQUESTS,
)

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import BaseError
from app.exceptions.handler import (
    base_error_handler,
    request_validation_error_handler,
)
from app.exceptions.validation import field_error
from app.mcp.toolbox import create_mcp_toolbox_app
from app.partner_api import create_partner_app


class _PlainError(BaseError):
    def __init__(self):
        super().__init__(
            name="PlainError", message="Conflit.", status_code=HTTP_409_CONFLICT
        )


class _RetryAfterError(BaseError):
    def __init__(self):
        self.headers = {"Retry-After": "42"}
        super().__init__(
            name="RateLimitedError",
            message="Trop de requêtes.",
            status_code=HTTP_429_TOO_MANY_REQUESTS,
        )


class TestBaseErrorHandler:
    async def test_renders_the_standard_payload(self):
        """
        GIVEN a BaseError without extra attributes
        WHEN the handler renders it
        THEN the body carries name, message and status_code and no extra header
        """
        response = await base_error_handler(MagicMock(), _PlainError())

        assert response.status_code == HTTP_409_CONFLICT
        assert json.loads(response.body) == {
            "message": "Conflit.",
            "name": "PlainError",
            "status_code": HTTP_409_CONFLICT,
        }
        assert "retry-after" not in response.headers

    async def test_forwards_the_error_headers(self):
        """
        GIVEN a BaseError carrying a headers attribute
        WHEN the handler renders it
        THEN the headers are set on the HTTP response
        """
        response = await base_error_handler(MagicMock(), _RetryAfterError())

        assert response.status_code == HTTP_429_TOO_MANY_REQUESTS
        assert response.headers["retry-after"] == "42"


class _LocatedError(BaseError):
    def __init__(self):
        super().__init__(
            name="LocatedError",
            message="Le SIREN 999999998 est introuvable.",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=[
                {
                    "type": "value_error.siren_not_found",
                    "loc": ("body", "sirenOccupant"),
                    "msg": "Le SIREN 999999998 est introuvable.",
                    "input": "999999998",
                }
            ],
        )


class _UnsafeInputError(BaseError):
    """A field error echoing a value ``json.dumps`` refuses."""

    def __init__(self, rejected):
        super().__init__(
            name="UnsafeInputError",
            message="Ce bâtiment est introuvable.",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=[
                field_error(
                    ValidationErrorCodeEnum.batiment_not_on_site,
                    ("body", "batiments", 1, "id"),
                    "Ce bâtiment est introuvable.",
                    rejected,
                )
            ],
        )


class TestBaseErrorHandlerFieldErrors:
    """A BaseError raised for a request field also renders a ``detail[]``."""

    async def test_renders_the_field_detail_next_to_the_standard_payload(self):
        """
        GIVEN a BaseError carrying field errors
        WHEN the handler renders it
        THEN the body keeps message/name/status_code and adds detail[]
        """
        response = await base_error_handler(MagicMock(), _LocatedError())

        assert response.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        assert json.loads(response.body) == {
            "message": "Le SIREN 999999998 est introuvable.",
            "name": "LocatedError",
            "status_code": HTTP_422_UNPROCESSABLE_CONTENT,
            "detail": [
                {
                    "type": "value_error.siren_not_found",
                    "loc": ["body", "sirenOccupant"],
                    "msg": "Le SIREN 999999998 est introuvable.",
                    "input": "999999998",
                }
            ],
        }

    async def test_no_detail_key_without_field_errors(self):
        """
        GIVEN a BaseError without field errors
        WHEN the handler renders it
        THEN the historical payload is unchanged (no detail key at all)
        """
        response = await base_error_handler(MagicMock(), _PlainError())

        assert "detail" not in json.loads(response.body)

    @pytest.mark.parametrize(
        ("rejected", "echoed"),
        [
            pytest.param(
                uuid.UUID("7c9e6679-7425-40de-944b-e07fc1f90ae7"),
                "7c9e6679-7425-40de-944b-e07fc1f90ae7",
                id="uuid",
            ),
            pytest.param(float("inf"), "inf", id="inf"),
        ],
    )
    async def test_renders_an_input_json_dumps_cannot_serialise(self, rejected, echoed):
        """
        GIVEN a field error echoing a UUID or an infinite float, which the
              ``JSONResponse`` refuses
        WHEN the handler renders it
        THEN the response is the 422 payload, with the value echoed as a string,
             instead of a 500 raised while serialising the body
        """
        response = await base_error_handler(MagicMock(), _UnsafeInputError(rejected))

        assert response.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        assert json.loads(response.body)["detail"][0]["input"] == echoed


class _Payload(BaseModel):
    annee: int


def _native_error(value) -> RequestValidationError:
    """The error FastAPI raises when Pydantic refuses ``value`` for an integer."""
    with pytest.raises(ValidationError) as caught:
        _Payload.model_validate({"annee": value})
    return RequestValidationError(caught.value.errors())


class TestRequestValidationErrorHandler:
    """A Pydantic 422 keeps FastAPI's shape, whatever the rejected value."""

    @pytest.mark.parametrize(
        ("rejected", "echoed"),
        [
            pytest.param(float("inf"), "inf", id="inf"),
            pytest.param(float("-inf"), "-inf", id="negative-inf"),
            pytest.param(float("nan"), "nan", id="nan"),
        ],
    )
    async def test_echoes_a_non_finite_input_as_a_string(self, rejected, echoed):
        """
        GIVEN a native Pydantic error whose input is an infinite or NaN float,
              which the ``JSONResponse`` refuses
        WHEN the handler renders it
        THEN the response is the 422 payload, with the value echoed as a string,
             instead of a 500 raised while serialising the body
        """
        response = await request_validation_error_handler(
            MagicMock(), _native_error(rejected)
        )

        assert response.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        (entry,) = json.loads(response.body)["detail"]
        assert entry["input"] == echoed
        assert entry["loc"] == ["annee"]
        assert list(entry) == ["type", "loc", "msg", "input", "url"]

    async def test_a_finite_input_keeps_the_fastapi_payload(self):
        """
        GIVEN a native Pydantic error whose input is a finite float
        WHEN the handler renders it
        THEN the body is exactly the one of FastAPI's default handler
        """
        exc = _native_error(1.5)

        response = await request_validation_error_handler(MagicMock(), exc)

        assert response.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        body = json.loads(response.body)
        assert body == {"detail": jsonable_encoder(exc.errors())}
        assert body["detail"][0]["input"] == 1.5
        assert list(body["detail"][0]) == ["type", "loc", "msg", "input", "url"]

    async def test_a_message_raised_by_hand_stays_a_string(self):
        """
        GIVEN a RequestValidationError raised with a plain message
        WHEN the handler renders it
        THEN ``detail`` is that message, as with FastAPI's default handler
        """
        response = await request_validation_error_handler(
            MagicMock(), RequestValidationError("Type d'énergie inconnu: x")
        )

        assert response.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        assert json.loads(response.body) == {"detail": "Type d'énergie inconnu: x"}

    async def test_an_entry_without_input_is_rendered_as_raised(self):
        """
        GIVEN an error list raised by hand, without ``input``
        WHEN the handler renders it
        THEN the entry is rendered as it was raised
        """
        response = await request_validation_error_handler(
            MagicMock(),
            RequestValidationError(
                [
                    {
                        "loc": ("body", "organismePublicId"),
                        "msg": "Accès refusé.",
                        "type": "value_error.authorization",
                    }
                ]
            ),
        )

        assert json.loads(response.body) == {
            "detail": [
                {
                    "loc": ["body", "organismePublicId"],
                    "msg": "Accès refusé.",
                    "type": "value_error.authorization",
                }
            ]
        }


class TestRequestValidationErrorHandlerRegistration:
    """Each FastAPI application has its own registry of exception handlers."""

    @pytest.mark.parametrize(
        "build_app",
        [
            pytest.param(lambda app: app, id="main"),
            pytest.param(lambda app: create_partner_app(), id="partner"),
            pytest.param(lambda app: create_mcp_toolbox_app(), id="mcp-toolbox"),
        ],
    )
    def test_registered_on_every_application(self, app, build_app):
        """
        GIVEN one of the FastAPI applications (main, partner, MCP toolbox)
        WHEN its exception handlers are read
        THEN request validation errors go through the shared handler, not
             through FastAPI's default one
        """
        handlers = build_app(app).exception_handlers

        assert handlers[RequestValidationError] is request_validation_error_handler
