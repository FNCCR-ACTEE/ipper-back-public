"""Generic distributor verification schemas for PDLs.

This module hosts the envelope used by ``GET /pdls/verify-distributor``. The
endpoint dispatches to the right distributor service based on
``type_energie`` (Enedis for ``electricite``, GRDF for ``gaz_naturel``).
The inner ``data`` payload is provider-specific; ``distributeur`` tells which
one it is.
"""

from pydantic import Field

from app.enums.energy_type import EnergyTypeEnum
from app.schemas.base import APIModel
from app.schemas.pdl_enedis import PDLEnedisDataResponse
from app.schemas.pdl_grdf import PDLGrdfDataResponse


class PDLVerifyDistributorParams(APIModel):
    pdl_identifier: str
    type_energie: EnergyTypeEnum
    op_id: str


class PDLVerifyDistributorResponse(APIModel):
    exists: bool | None = Field(
        description=(
            "True si le distributeur connaît le point, false s'il le rejette, "
            "null si l'existence n'a pas pu être vérifiée (GRDF : pas de droit "
            "d'accès actif sur le PCE, délai dépassé ou erreur du service)."
        ),
    )
    consent_given: bool
    code: str | None = None
    libelle: str | None = None
    distributeur: str | None = Field(
        default=None,
        description=(
            "Distributeur interrogé, qui indique la forme de `data` : 'grdf' "
            "pour le gaz naturel, null pour l'électricité (Enedis)."
        ),
    )
    data: PDLEnedisDataResponse | PDLGrdfDataResponse | None = None
