"""Authorization service — Casbin-inspired unified permission system.

This module replaces the legacy authorization.py with a single, unified
approach to permission checking. It provides two FastAPI dependencies:

- authorize(permission, module, op_from): OP/module permission check
- authorize_authenticated(): just verify the user is logged in
"""

from collections.abc import Awaitable, Callable
import json
import logging
from typing import TypeVar
from uuid import UUID

from fastapi import Depends, Path
from fastapi.exceptions import RequestValidationError
from pydantic.alias_generators import to_camel
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.armoire_eclairage import ArmoireEclairageNotFoundError
from app.exceptions.authorization import (
    InsufficientPermissionsError,
    ResourceAccessDeniedError,
)
from app.exceptions.batiment import BatimentNotFoundError
from app.exceptions.consentement import ConsentementCollecteNotFoundError
from app.exceptions.consommation_eau import ConsommationEauNotFoundError
from app.exceptions.consommation_eclairage_public import (
    ConsommationEclairagePublicNotFoundByIdError,
)
from app.exceptions.consommation_pdl import ConsommationPDLNotFoundError
from app.exceptions.consommation_vehicule import ConsommationVehiculeNotFoundByIdError
from app.exceptions.demande_acces import DemandeAccesNotFoundError
from app.exceptions.livraison_pdl import LivraisonNotFoundError
from app.exceptions.organisme_public import OrganismePublicNotFoundError
from app.exceptions.pdl import PDLNotFoundError
from app.exceptions.site import SiteNotFoundError
from app.schemas.user import UserResponse
from app.services import (
    armoire_eclairage as armoire_eclairage_service,
    batiment as batiment_service,
    consentement as consentement_service,
    consommation_eau as consommation_eau_service,
    consommation_eclairage_public as consommation_eclairage_service,
    consommation_pdl as consommation_pdl_service,
    consommation_vehicule as consommation_vehicule_service,
    demande_acces as demande_acces_service,
    livraison_pdl as livraison_pdl_service,
    organisme_public as organisme_public_service,
    pdl as pdl_service,
    site as site_service,
)
from app.services.permission import is_allowed


logger = logging.getLogger(__name__)

R = TypeVar("R")


# ---------------------------------------------------------------------------
# Model registry: maps model name → (getter, not_found_exception)
# Each getter returns (resource, op_id) or None.
# ---------------------------------------------------------------------------

_MODEL_REGISTRY: dict[
    str,
    tuple[
        Callable[[AsyncSession, any], Awaitable[tuple[any, str] | None]],
        Callable[[any], Exception],
    ],
] = {
    "OrganismePublic": (
        organisme_public_service.get_organisme_public_and_op_id,
        OrganismePublicNotFoundError,
    ),
    "Site": (site_service.get_site_and_op_id, SiteNotFoundError),
    "Batiment": (batiment_service.get_batiment_and_op_id, BatimentNotFoundError),
    "PDL": (pdl_service.get_pdl_and_op_id, PDLNotFoundError),
    "ArmoireEclairage": (
        armoire_eclairage_service.get_armoire_and_op_id,
        ArmoireEclairageNotFoundError,
    ),
    "ConsommationPDL": (
        consommation_pdl_service.get_consommation_pdl_and_op_id,
        ConsommationPDLNotFoundError,
    ),
    "ConsommationEau": (
        consommation_eau_service.get_consommation_eau_and_op_id,
        ConsommationEauNotFoundError,
    ),
    "LivraisonPDL": (
        livraison_pdl_service.get_livraison_pdl_and_op_id,
        LivraisonNotFoundError,
    ),
    "ConsommationEclairagePublic": (
        consommation_eclairage_service.get_consommation_eclairage_public_and_op_id,
        ConsommationEclairagePublicNotFoundByIdError,
    ),
    "ConsommationVehicule": (
        consommation_vehicule_service.get_consommation_vehicule_and_op_id,
        ConsommationVehiculeNotFoundByIdError,
    ),
    "DemandeAcces": (
        demande_acces_service.get_demande_acces_and_op_id,
        DemandeAccesNotFoundError,
    ),
    "ConsentementCollecte": (
        consentement_service.get_consentement_and_op_id,
        ConsentementCollecteNotFoundError,
    ),
}

# Models that use string IDs (SIREN) instead of UUIDs
_MODELS_WITH_STRING_ID = {"OrganismePublic"}


# ---------------------------------------------------------------------------
# op_from parser
# ---------------------------------------------------------------------------


def _parse_single_op_from(op_from: str) -> tuple[str, str | None, str | None]:
    """Parse a single op_from segment into (source, field, model_name)."""
    parts = op_from.split(":")
    if len(parts) == 1:
        if parts[0] != "global":
            raise ValueError(
                f"Invalid op_from keyword: '{parts[0]}'. Must be 'global'."
            )
        return (parts[0], None, None)
    if len(parts) == 3:
        source, field, model_name = parts
        if source not in ("body", "query", "path"):
            raise ValueError(
                f"Invalid op_from source: '{source}'. Must be 'body', 'query', or 'path'."
            )
        if model_name not in _MODEL_REGISTRY:
            raise ValueError(
                f"Unknown model in op_from: '{model_name}'. "
                f"Registered models: {list(_MODEL_REGISTRY.keys())}"
            )
        return (source, field, model_name)
    raise ValueError(
        f"Invalid op_from format: '{op_from}'. "
        "Expected 'global', 'resource', or '{{source}}:{{field}}:{{Model}}'."
    )


def _parse_op_from(op_from: str) -> list[tuple[str, str | None, str | None]]:
    """Parse op_from string into a list of (source, field, model_name) tuples.

    Supports pipe-separated alternatives for OR cases:
        "query:op_id:OrganismePublic|query:site_id:Site"
        → [("query", "op_id", "OrganismePublic"), ("query", "site_id", "Site")]

    The first alternative whose field is present in the request will be used.

    Single formats (no pipe):
        "global"                          → [("global", None, None)]
        "resource"                        → [("resource", None, None)]
        "body:op_id:OrganismePublic"      → [("body", "op_id", "OrganismePublic")]
    """
    return [_parse_single_op_from(segment) for segment in op_from.split("|")]


# ---------------------------------------------------------------------------
# Error helpers
# ---------------------------------------------------------------------------


def _raise_422(source: str, field: str | None, message: str):
    """Raise a 422 validation error for body/query sources."""
    # Use camelCase alias in loc to match Pydantic API conventions
    field_loc = to_camel(field) if field else field
    raise RequestValidationError(
        [
            {
                "loc": (source, field_loc),
                "msg": message,
                "type": "value_error.authorization",
            }
        ]
    )


def _raise_for_source(source: str, field: str | None, not_found_exc_class, resource_id):
    """Raise the appropriate error based on source type.

    - body/query → 422 (validation error)
    - path/resource → 404 (not found, hides existence)
    - global → 403 (forbidden)
    """
    if source in ("body", "query"):
        _raise_422(source, field, not_found_exc_class(resource_id).message)
    elif source in ("path", "resource"):
        raise not_found_exc_class(resource_id)
    else:
        raise InsufficientPermissionsError()


# ---------------------------------------------------------------------------
# Main dependency: authorize()
# ---------------------------------------------------------------------------


def authorize(
    permission: PermissionEnum,
    module: ModuleEnum,
    *,
    op_from: str,
):
    """FastAPI dependency: resolve OP context + check permission.

    This is the single entry point for all authorization checks.
    It handles existence verification and permission checking in one call.

    For resource-level permission checks (path params), use load_and_authorize() instead.

    Args:
        permission: Required permission (read, write, delete)
        module: Target module (energies_pdl, sites_batiments, administration, etc.)
        op_from: How to resolve the OP context. Required. Formats:
            - "global": no OP, only global roles evaluated
            - "{source}:{field}:{Model}": DB lookup from body/query/path
            - Pipe-separated alternatives: "query:op_id:OrganismePublic|query:site_id:Site"

    Usage:
        _auth = authorize(write, energies_pdl, op_from="body:op_id:OrganismePublic")
        _auth = authorize(read, administration, op_from="global")
        _auth = authorize(read, energies_pdl, op_from="query:op_id:OrganismePublic|query:site_id:Site")
    """
    alternatives = _parse_op_from(op_from)

    async def _check(
        request: Request,
        user: UserResponse = Depends(current_user_dependency),
        db: AsyncSession = Depends(get_db),
    ) -> UserResponse:
        # Try each alternative in order. Use the first whose field is present.
        for source, field, model_name in alternatives:
            # --- GLOBAL: no OP, check global roles only ---
            if source == "global":
                if not is_allowed(user, None, permission, module):
                    raise InsufficientPermissionsError()
                return user

            # --- BODY / QUERY / PATH: extract field value ---
            value = await _extract_field_value(request, source, field)

            # If field not present and there are more alternatives, skip to next
            if value is None:
                if len(alternatives) > 1:
                    continue
                # Single op_from with no value → error
                _raise_422(source, field, f"Field '{field}' is required")

            # --- Lookup DB + check permission ---
            await _check_permission_on_values(
                db, user, permission, module, source, field, model_name, value
            )
            return user

        # No alternative matched (all fields absent)
        field_names = [alt[1] for alt in alternatives if alt[1]]
        _raise_422(
            alternatives[0][0],
            field_names[0],
            f"One of {field_names} is required",
        )

    return Depends(_check)


async def _extract_field_value(request: Request, source: str, field: str):
    """Extract a field value from the request, trying camelCase then snake_case.

    Returns None when the field is absent — including when the body cannot be
    parsed or is not a JSON object — so the caller reports a missing field
    (422) instead of failing on the decode error.
    """
    field_alias = to_camel(field)

    if source == "body":
        try:
            body = await request.json()
        except json.JSONDecodeError, UnicodeDecodeError:
            # Empty or non-JSON body (an unauthenticated probe, a client bug):
            # treated as a missing field so the caller gets the usual 422
            # instead of a 500 from the JSON decoder.
            return None
        if not isinstance(body, dict):
            # A JSON array/scalar carries no field to authorize on.
            return None
        return body.get(field_alias) if field_alias in body else body.get(field)
    elif source == "query":
        return (
            request.query_params.get(field_alias)
            if field_alias in request.query_params
            else request.query_params.get(field)
        )
    elif source == "path":
        return request.path_params.get(field)
    return None


def _coerce_lookup_id(model_name: str, value, source, field, not_found_exc_class):
    """Coerce a raw request value into the lookup id type expected by the getter.

    UUID models get a UUID; string-id models (SIREN) pass through unchanged.
    Invalid UUIDs raise via :func:`_raise_for_source`.
    """
    if model_name in _MODELS_WITH_STRING_ID:
        return value
    try:
        return UUID(str(value)) if not isinstance(value, UUID) else value
    except ValueError, AttributeError:
        _raise_for_source(source, field, not_found_exc_class, value)


async def _check_permission_on_values(
    db, user, permission, module, source, field, model_name, value
):
    """Lookup resources by value(s) and check permission for each."""
    getter, not_found_exc_class = _MODEL_REGISTRY[model_name]

    values = value if isinstance(value, list) else [value]

    for v in values:
        lookup_id = _coerce_lookup_id(model_name, v, source, field, not_found_exc_class)

        result = await getter(db, lookup_id)

        if result is None:
            _raise_for_source(source, field, not_found_exc_class, v)

        _resource, op_id = result

        if not is_allowed(user, op_id, permission, module):
            _raise_for_source(source, field, not_found_exc_class, v)


async def resolve_request_op_ids(
    request: Request, db: AsyncSession, op_from: str
) -> list[str]:
    """Resolve the OP id(s) referenced by a request for the given op_from.

    The permission-agnostic counterpart of :func:`authorize`'s inner resolution:
    it returns the list of resolved ``op_id`` strings (one per referenced
    resource) instead of checking a role. A ``"global"`` segment yields an empty
    list (no OP context). Raises the same 422/404 errors as ``authorize`` when a
    required field is missing or a referenced resource does not exist.

    Used by the partner-key engine (``partner_auth.authorize_api``) so both engines
    share one op-resolution implementation.
    """
    alternatives = _parse_op_from(op_from)

    for source, field, model_name in alternatives:
        if source == "global":
            return []

        value = await _extract_field_value(request, source, field)

        if value is None:
            if len(alternatives) > 1:
                continue
            _raise_422(source, field, f"Field '{field}' is required")

        getter, not_found_exc_class = _MODEL_REGISTRY[model_name]
        values = value if isinstance(value, list) else [value]

        op_ids: list[str] = []
        for v in values:
            lookup_id = _coerce_lookup_id(
                model_name, v, source, field, not_found_exc_class
            )
            result = await getter(db, lookup_id)
            if result is None:
                _raise_for_source(source, field, not_found_exc_class, v)
            _resource, op_id = result
            op_ids.append(op_id)
        return op_ids

    field_names = [alt[1] for alt in alternatives if alt[1]]
    _raise_422(
        alternatives[0][0],
        field_names[0],
        f"One of {field_names} is required",
    )


# ---------------------------------------------------------------------------
# Simple authentication dependency: authorize_authenticated()
# ---------------------------------------------------------------------------


def authorize_authenticated():
    """FastAPI dependency: just verify the user is logged in.

    Use for:
    - Self-access routes (/users/me, /user-favorites/mine)
    - Public reference endpoints (/organismes-publics)
    - Endpoints where no OP/module permission is needed
    """
    return Depends(current_user_dependency)


# ---------------------------------------------------------------------------
# Resource loader + authorizer: load_and_authorize()
# ---------------------------------------------------------------------------


def load_and_authorize(
    path_param: str,
    model: type[R],
    permission: PermissionEnum,
    module: ModuleEnum,
):
    """FastAPI dependency: load a resource and check permission in one step.

    Loads the resource from DB via path parameter, extracts the OP,
    and checks the user's permission on that OP. Atomic — no race condition.

    Usage:
        pdl = Depends(load_and_authorize("pdl_id", PDL, read, energies_pdl))

    Args:
        path_param: Name of the path parameter (e.g., "pdl_id")
        model: SQLAlchemy model class (e.g., PDL, Site, Batiment)
        permission: Required permission (read, write, delete)
        module: Target module (energies_pdl, sites_batiments, etc.)

    Returns:
        The loaded resource object (if permission granted).

    Raises:
        404: Resource not found OR permission denied (hides existence).
    """
    model_name = model.__name__
    if model_name not in _MODEL_REGISTRY:
        raise ValueError(
            f"No getter registered for model: {model_name}. "
            f"Registered models: {list(_MODEL_REGISTRY.keys())}"
        )

    getter, not_found_exc_class = _MODEL_REGISTRY[model_name]
    is_string_id = model_name in _MODELS_WITH_STRING_ID

    if is_string_id:

        async def _load_and_check_string(
            resource_id: str = Path(alias=path_param),
            user: UserResponse = Depends(current_user_dependency),
            db: AsyncSession = Depends(get_db),
        ):
            result = await getter(db, resource_id)
            if result is None:
                raise not_found_exc_class(resource_id)
            resource, op_id = result
            if not is_allowed(user, op_id, permission, module):
                raise ResourceAccessDeniedError()
            return resource

        return _load_and_check_string

    async def _load_and_check_uuid(
        resource_id: UUID = Path(alias=path_param),
        user: UserResponse = Depends(current_user_dependency),
        db: AsyncSession = Depends(get_db),
    ):
        result = await getter(db, resource_id)
        if result is None:
            raise not_found_exc_class(resource_id)
        resource, op_id = result
        if not is_allowed(user, op_id, permission, module):
            raise ResourceAccessDeniedError()
        return resource

    return _load_and_check_uuid
