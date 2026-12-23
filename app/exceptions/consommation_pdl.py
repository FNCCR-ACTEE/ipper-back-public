"""Custom exceptions for the PDL consumption service and its Enedis fetch jobs."""

from uuid import UUID

from starlette.status import (
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
)

from app.constants.date import FRENCH_MONTHS
from app.exceptions.base import BaseError
from app.ressources.string import (
    CONSOMMATION_PDL_API_NON_SUPPRIMABLE,
    CONSOMMATION_PDL_DEJA_SAISIE,
    CONSOMMATION_PDL_MOIS_INVALIDE,
    CONSOMMATION_PDL_MOTIF_REQUIS,
    CONSOMMATION_PDL_SOURCE_INVALIDE,
    SAISIE_MASSE_INVALIDE,
)


class ConsommationPDLNotFoundError(BaseError):
    """Raised when a PDL consumption record is not found."""

    def __init__(self, consommation_pdl_id: UUID):
        self.consommation_pdl_id = consommation_pdl_id
        super().__init__(
            name="ConsommationPDLNotFoundError",
            message=f"Consommation PDL non trouvée avec l'ID: {consommation_pdl_id}",
            status_code=HTTP_404_NOT_FOUND,
        )


class ConsommationPDLDuplicateError(BaseError):
    """Raised when a consumption already exists for the same PDL, year and month."""

    def __init__(self):
        super().__init__(
            name="ConsommationPDLDuplicateError",
            message=CONSOMMATION_PDL_DEJA_SAISIE,
            status_code=HTTP_409_CONFLICT,
        )


class ConsommationPDLApiNonSupprimableError(BaseError):
    """Raised when deleting a row that holds an API-retrieved value.

    A telemetered (Enedis/GRDF) value is never deleted by users: only the
    manual correction can be edited, or the API value restored through
    arbitration.
    """

    def __init__(self):
        super().__init__(
            name="ConsommationPDLApiNonSupprimableError",
            message=CONSOMMATION_PDL_API_NON_SUPPRIMABLE,
            status_code=HTTP_409_CONFLICT,
        )


class ConsommationPDLMoisInvalideError(BaseError):
    """Raised when the entered year/month is beyond the previous month."""

    def __init__(self, annee_max: int, mois_max: int):
        self.annee_max = annee_max
        self.mois_max = mois_max
        super().__init__(
            name="ConsommationPDLMoisInvalideError",
            message=CONSOMMATION_PDL_MOIS_INVALIDE.format(
                mois_precedent=f"{FRENCH_MONTHS[mois_max]} {annee_max}"
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ConsommationPDLSourceInvalideError(BaseError):
    """Raised when the selected source has no corresponding value on the row."""

    def __init__(self, source: str):
        self.source = source
        source_label = "API" if source == "api" else "manuelle"
        super().__init__(
            name="ConsommationPDLSourceInvalideError",
            message=CONSOMMATION_PDL_SOURCE_INVALIDE.format(source_label=source_label),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ConsommationPDLMotifRequisError(BaseError):
    """Raised when a source is selected without a replacement reason."""

    def __init__(self):
        super().__init__(
            name="ConsommationPDLMotifRequisError",
            message=CONSOMMATION_PDL_MOTIF_REQUIS,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class SaisieMasseInvalideError(BaseError):
    """Raised when a confirmed bulk entry still holds invalid items.

    A confirmed bulk entry is all or nothing: nothing is written while one
    item breaks a business rule (consumptions and deliveries alike).
    """

    def __init__(self, nombre: int):
        self.nombre = nombre
        super().__init__(
            name="SaisieMasseInvalideError",
            message=SAISIE_MASSE_INVALIDE.format(nombre=nombre),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class ConsommationFetchEnCoursError(BaseError):
    """Raised when a consumption fetch job is already queued or running for the PDL."""

    def __init__(self, pdl_id: UUID):
        self.pdl_id = pdl_id
        super().__init__(
            name="ConsommationFetchEnCoursError",
            message=(
                f"Une récupération des consommations est déjà en cours pour "
                f"le PDL {pdl_id}. Réessayez dans quelques instants."
            ),
            status_code=HTTP_409_CONFLICT,
        )


class ConsommationFetchJobNotFoundError(BaseError):
    """Raised when a consumption fetch job does not exist for the given PDL."""

    def __init__(self, job_id: int, pdl_id: UUID):
        self.job_id = job_id
        self.pdl_id = pdl_id
        super().__init__(
            name="ConsommationFetchJobNotFoundError",
            message=(
                f"Aucune récupération de consommations n° {job_id} trouvée "
                f"pour le PDL {pdl_id}."
            ),
            status_code=HTTP_404_NOT_FOUND,
        )
