"""Custom exceptions for the site service."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.exceptions.base import BaseError
from app.ressources.string import (
    AUCUN_SITE_TROUVE,
    AUCUN_SITE_TROUVE_PAR_SITE_ID,
    PDL_MULTI_SITE_SUPPRESSION_IMPOSSIBLE,
    SITE_CLIMAT_SITE_INTROUVABLE,
    SITE_NOM_NE_CORRESPOND_PAS,
)


class SiteClimatSiteNotFoundError(LookupError):
    """Raised by the worker job refreshing the climatic data of a site when
    the site does not exist yet: the transaction that queued the job has not
    committed. The job is retried instead of succeeding with nothing done."""

    def __init__(self, site_id: UUID | str):
        super().__init__(SITE_CLIMAT_SITE_INTROUVABLE.format(site_id=site_id))


class SiteNomMismatchError(BaseError):
    """Raised by the MCP ``supprimer_site`` tool when the name passed as a
    safeguard is not the name of the site being deleted: the model copied
    the wrong identifier, or the site changed since it was looked up."""

    def __init__(self, site_id: UUID, nom: str, nom_site: str):
        super().__init__(
            name="SiteNomMismatchError",
            message=SITE_NOM_NE_CORRESPOND_PAS.format(
                nom=nom, site_id=site_id, nom_site=nom_site
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class SiteNotFoundError(BaseError):
    def __init__(self, site_id: UUID):
        self.site_id = site_id
        super().__init__(
            name="SiteNotFoundError",
            message=AUCUN_SITE_TROUVE_PAR_SITE_ID.format(site_id=site_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class SiteNotFoundUnderOpError(BaseError):
    def __init__(self, op_id: UUID):
        self.op_id = op_id
        super().__init__(
            name="SiteNotFoundUnderOpError",
            message=AUCUN_SITE_TROUVE.format(op_id=op_id),
            status_code=HTTP_404_NOT_FOUND,
        )


class SiteDeletionPDLConflictError(BaseError):
    def __init__(self, pdl_identifier: str):
        super().__init__(
            name="SiteDeletionPDLConflictError",
            message=PDL_MULTI_SITE_SUPPRESSION_IMPOSSIBLE.format(
                pdl_identifier=pdl_identifier
            ),
            status_code=HTTP_409_CONFLICT,
        )
