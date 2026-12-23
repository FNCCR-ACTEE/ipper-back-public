"""Contract tests of the business exception layer.

Covers :class:`app.exceptions.base.BaseError`, the shared
:func:`app.exceptions.handler.base_error_handler` and the structure of the
``app.exceptions`` package (one module per domain, every module importable,
no legacy ``app.models.error`` left behind).
"""

import importlib
import importlib.util
import inspect
import json
import logging
import pkgutil
from unittest.mock import MagicMock
from uuid import uuid4

from fastapi import Request
import pytest
from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_418_IM_A_TEAPOT,
    HTTP_500_INTERNAL_SERVER_ERROR,
)

import app.exceptions
from app.exceptions.base import BaseError
from app.exceptions.handler import base_error_handler
from app.exceptions.pdl import PDLNotFoundError


HANDLER_LOGGER = "app.exceptions.handler"

# Pre-existing mismatch between the serialized ``name`` and the class name.
# ``UserRoleNotFoundError`` (name ``UserRoleNotFound``) needs arguments, so it
# is out of reach of the no-argument structural check below; none is left
# among the no-argument errors.
KNOWN_NAME_MISMATCHES: set[str] = set()


class _ServerError(BaseError):
    """Local 5xx error used to exercise the handler's error branch."""

    def __init__(self) -> None:
        super().__init__(
            name="_ServerError",
            message="server exploded",
            status_code=HTTP_500_INTERNAL_SERVER_ERROR,
        )


def _base_error_subclasses() -> list[type[BaseError]]:
    """Import every module of ``app.exceptions`` and collect its BaseError subclasses."""
    found: list[type[BaseError]] = []
    for module_info in pkgutil.iter_modules(app.exceptions.__path__):
        module = importlib.import_module(f"app.exceptions.{module_info.name}")
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if (
                cls.__module__ == module.__name__
                and issubclass(cls, BaseError)
                and cls is not BaseError
            ):
                found.append(cls)
    return found


def _has_only_optional_parameters(cls: type) -> bool:
    signature = inspect.signature(cls.__init__)
    return all(
        parameter.default is not inspect.Parameter.empty
        for name, parameter in signature.parameters.items()
        if name != "self"
    )


class TestBaseError:
    def test_str_includes_name_message_and_status(self):
        """GIVEN a BaseError built with a name, a message and a status code
        WHEN it is rendered as a string
        THEN the three pieces of information are present in a fixed layout."""
        # GIVEN
        error = BaseError(
            name="TeapotError",
            message="short and stout",
            status_code=HTTP_418_IM_A_TEAPOT,
        )

        # WHEN
        rendered = str(error)

        # THEN
        assert rendered == "[TeapotError] short and stout (HTTP 418)"

    def test_repr_uses_the_concrete_class_name(self):
        """GIVEN a subclass instance
        WHEN repr() is called
        THEN it starts with the subclass name and lists the three attributes."""
        # GIVEN
        error = _ServerError()

        # WHEN
        rendered = repr(error)

        # THEN
        assert rendered.startswith("_ServerError(")
        assert "name='_ServerError'" in rendered
        assert "message='server exploded'" in rendered
        assert "status_code=500" in rendered

    def test_exception_args_carry_the_message(self):
        """GIVEN a BaseError
        WHEN the standard Exception API is used (args)
        THEN only the human message is exposed, as Sentry and logging expect."""
        # GIVEN
        error = BaseError(name="X", message="msg", status_code=HTTP_404_NOT_FOUND)

        # WHEN / THEN
        assert error.args == ("msg",)
        assert error.name == "X"
        assert error.message == "msg"
        assert error.status_code == HTTP_404_NOT_FOUND


class TestBaseErrorHandler:
    async def test_client_error_payload_and_warning_log(self, caplog):
        """GIVEN a 4xx BaseError raised by a route
        WHEN the shared handler renders it
        THEN the standard payload is returned and a WARNING without stacktrace is logged."""
        # GIVEN
        pdl_id = uuid4()
        error = PDLNotFoundError(pdl_id=pdl_id)
        request = MagicMock(spec=Request)

        # WHEN
        with caplog.at_level(logging.WARNING, logger=HANDLER_LOGGER):
            response = await base_error_handler(request, error)

        # THEN
        assert response.status_code == HTTP_404_NOT_FOUND
        assert json.loads(response.body) == {
            "message": error.message,
            "name": "PDLNotFoundError",
            "status_code": HTTP_404_NOT_FOUND,
        }
        records = [r for r in caplog.records if r.name == HANDLER_LOGGER]
        assert len(records) == 1
        assert records[0].levelno == logging.WARNING
        assert records[0].exc_info is None
        assert "PDLNotFoundError" in records[0].getMessage()

    async def test_server_error_logged_as_error_with_stacktrace(self, caplog):
        """GIVEN a 5xx BaseError
        WHEN the shared handler renders it
        THEN the payload keeps the status code and an ERROR with exc_info is logged."""
        # GIVEN
        error = _ServerError()
        request = MagicMock(spec=Request)

        # WHEN
        with caplog.at_level(logging.WARNING, logger=HANDLER_LOGGER):
            response = await base_error_handler(request, error)

        # THEN
        assert response.status_code == HTTP_500_INTERNAL_SERVER_ERROR
        assert json.loads(response.body)["name"] == "_ServerError"
        records = [r for r in caplog.records if r.name == HANDLER_LOGGER]
        assert len(records) == 1
        assert records[0].levelno == logging.ERROR
        assert records[0].exc_info is not None
        assert records[0].exc_info[1] is error


class TestExceptionsPackage:
    def test_every_module_is_importable_and_base_only_defines_base_error(self):
        """GIVEN the app.exceptions package
        WHEN every module is imported
        THEN they all load (no import cycle) and only base.py defines BaseError.

        base.py also declares the ``FieldError`` TypedDict — the shape of the
        ``detail[]`` entries a ``BaseError`` carries — but no other
        ``BaseError`` subclass: a domain exception always lives in its own
        module.
        """
        # GIVEN / WHEN
        subclasses = _base_error_subclasses()
        base_module = importlib.import_module("app.exceptions.base")
        base_classes = [
            cls
            for _, cls in inspect.getmembers(base_module, inspect.isclass)
            if cls.__module__ == base_module.__name__
        ]

        # THEN
        assert subclasses, "no BaseError subclass found under app.exceptions"
        assert sorted(cls.__name__ for cls in base_classes) == [
            "BaseError",
            "FieldError",
        ]

    def test_no_argument_errors_use_their_class_name_and_an_http_error_status(self):
        """GIVEN every BaseError subclass that can be instantiated without argument
        WHEN it is instantiated
        THEN its serialized name is its class name (or the one of a parent error it
        specialises) and its status is an HTTP error."""
        # GIVEN
        candidates = [
            cls
            for cls in _base_error_subclasses()
            if _has_only_optional_parameters(cls)
            and cls.__name__ not in KNOWN_NAME_MISMATCHES
        ]
        assert candidates

        for cls in candidates:
            # WHEN
            error = cls()

            # THEN
            accepted_names = {
                parent.__name__
                for parent in cls.__mro__
                if issubclass(parent, BaseError) and parent is not BaseError
            }
            assert error.name in accepted_names, cls
            assert 400 <= error.status_code < 600, cls

    def test_legacy_module_is_gone(self):
        """GIVEN the migration of app/models/error.py to app/exceptions
        WHEN the legacy module path is looked up
        THEN it no longer exists, so no re-export shim can silently come back."""
        # GIVEN / WHEN
        spec = importlib.util.find_spec("app.models.error")

        # THEN
        assert spec is None

    @pytest.mark.parametrize(
        "module_name",
        ["api", "partner_api", "mcp.toolbox"],
    )
    def test_applications_register_the_shared_handler_for_base_error(self, module_name):
        """GIVEN one of the three FastAPI applications
        WHEN its module is imported
        THEN the module references the shared BaseError handler (single BaseError identity)."""
        # GIVEN / WHEN
        module = importlib.import_module(f"app.{module_name}")

        # THEN
        assert module.BaseError is BaseError
        assert module.base_error_handler is base_error_handler
