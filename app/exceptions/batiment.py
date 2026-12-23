"""Custom exceptions for the batiment service."""

from typing import Literal
from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import BaseError, Loc
from app.exceptions.validation import field_error
from app.ressources.string import (
    AUCUN_BATIMENT_TROUVE,
    BATIMENT_ID_EN_DOUBLE,
    BATIMENT_NON_TROUVE_PAR_SITE_ID,
    PDL_PARTAGE_SUPPRESSION_BATIMENT_IMPOSSIBLE,
    SURFACE_PLANCHER_INFERIEURE_A_LA_CHAUFFEE,
    SURFACE_PLANCHER_INFERIEURE_A_LA_REFROIDIE,
    SURFACE_SUPERIEURE_AU_PLANCHER,
)


class BatimentDeletionPDLConflictError(BaseError):
    """Raised when a PDL listed in ``deletePdlIds`` is also attached to other
    batiments or sites: a PDL is only deleted with a batiment when that batiment
    carried its only distribution row."""

    def __init__(self, pdl_identifier: str):
        super().__init__(
            name="BatimentDeletionPDLConflictError",
            message=PDL_PARTAGE_SUPPRESSION_BATIMENT_IMPOSSIBLE.format(
                pdl_identifier=pdl_identifier
            ),
            status_code=HTTP_409_CONFLICT,
        )


class BatimentNotOnSiteError(BaseError):
    """Raised by ``PATCH /sites/{id}`` when a ``batiments`` item references an
    ``id`` that is unknown or belongs to another site: the target list may
    only name batiments of the site being reconfigured."""

    def __init__(self, bat_id: UUID, site_id: UUID, *, loc: Loc | None = None):
        message = BATIMENT_NON_TROUVE_PAR_SITE_ID.format(bat_id=bat_id, site_id=site_id)
        super().__init__(
            name="BatimentNotOnSiteError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=(
                None
                if loc is None
                else [
                    field_error(
                        ValidationErrorCodeEnum.batiment_not_on_site,
                        loc,
                        message,
                        str(bat_id),
                    )
                ]
            ),
        )


class DuplicateBatimentIdError(BaseError):
    """Raised by ``PATCH /sites/{id}`` when the ``batiments`` target list names
    the same existing batiment twice: an item updates one building, so a
    duplicate would apply two partial payloads to it."""

    def __init__(self, bat_id: UUID, *, loc: Loc | None = None):
        super().__init__(
            name="DuplicateBatimentIdError",
            message=BATIMENT_ID_EN_DOUBLE,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=(
                None
                if loc is None
                else [
                    field_error(
                        ValidationErrorCodeEnum.duplicate_batiment_id,
                        loc,
                        BATIMENT_ID_EN_DOUBLE,
                        str(bat_id),
                    )
                ]
            ),
        )


class BatimentNotFoundError(BaseError):
    def __init__(self, bat_id: UUID):
        super().__init__(
            name="BatimentNotFoundError",
            message=AUCUN_BATIMENT_TROUVE.format(bat_id=bat_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class SurfaceChauffeeValidationError(BaseError):
    """Raised when ``surface_chauffee`` exceeds ``surface_plancher``."""

    def __init__(self, *, loc: Loc, value: float | None = None):
        super().__init__(
            name="SurfaceChauffeeValidationError",
            message=SURFACE_SUPERIEURE_AU_PLANCHER,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=[
                field_error(
                    ValidationErrorCodeEnum.surface_chauffee_gt_surface_plancher,
                    loc,
                    SURFACE_SUPERIEURE_AU_PLANCHER,
                    value,
                )
            ],
        )


class SurfaceRefroidieValidationError(BaseError):
    """Raised when ``surface_refroidie`` exceeds ``surface_plancher``."""

    def __init__(self, *, loc: Loc, value: float | None = None):
        super().__init__(
            name="SurfaceRefroidieValidationError",
            message=SURFACE_SUPERIEURE_AU_PLANCHER,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=[
                field_error(
                    ValidationErrorCodeEnum.surface_refroidie_gt_surface_plancher,
                    loc,
                    SURFACE_SUPERIEURE_AU_PLANCHER,
                    value,
                )
            ],
        )


SurfaceChamp = Literal["surface_chauffee", "surface_refroidie"]
"""A surface of the building a floor surface can be too small for."""

SURFACE_PLANCHER_ERRORS: dict[SurfaceChamp, tuple[ValidationErrorCodeEnum, str]] = {
    "surface_chauffee": (
        ValidationErrorCodeEnum.surface_plancher_lt_surface_chauffee,
        SURFACE_PLANCHER_INFERIEURE_A_LA_CHAUFFEE,
    ),
    "surface_refroidie": (
        ValidationErrorCodeEnum.surface_plancher_lt_surface_refroidie,
        SURFACE_PLANCHER_INFERIEURE_A_LA_REFROIDIE,
    ),
}
"""Code and message of a lowered floor surface, per surface it falls below."""


class SurfacePlancherValidationError(BaseError):
    """Raised when ``surface_plancher`` is lowered below a surface already
    recorded on the building: the field to correct is the floor surface."""

    def __init__(self, *, champ: SurfaceChamp, loc: Loc, value: float | None = None):
        code, message = SURFACE_PLANCHER_ERRORS[champ]
        super().__init__(
            name="SurfacePlancherValidationError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=[field_error(code, loc, message, value)],
        )
