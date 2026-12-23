"""Enedis error classes (local validations and SGE calls)."""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from app.exceptions.base import BaseError


class PDLNotElectriciteError(BaseError):
    """Raised when an Enedis-only operation targets a non-electricity PDL."""

    def __init__(self, pdl_id: UUID, energy_class: str):
        self.pdl_id = pdl_id
        self.energy_class = energy_class
        super().__init__(
            name="PDLNotElectriciteError",
            message=(
                f"Le PDL {pdl_id} n'est pas un PDL électricité "
                f"(type actuel: {energy_class}). "
                "La récupération des consommations Enedis n'est possible que "
                "pour les PDL électricité."
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class EnedisConsentRequiredError(BaseError):
    """Raised when no active Enedis collection consent exists for the OP."""

    def __init__(self, op_id: str):
        super().__init__(
            name="EnedisConsentRequiredError",
            message=(
                f"Aucun consentement Enedis actif pour l'OP {op_id}. "
                "La validation auprès de SGE ne peut pas être effectuée."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )


class EnedisSyncDisabledError(BaseError):
    """Raised when an Enedis collection is requested while the global kill
    switch (``ENEDIS_SGE_SYNC_ENABLED``) is off.

    Deliberately kept out of ``ENEDIS_TRANSIENT_ERRORS``: a disabled sync is
    an operator decision, never a transient failure to retry.
    """

    def __init__(self):
        super().__init__(
            name="EnedisSyncDisabledError",
            message=(
                "La collecte des données Enedis est temporairement suspendue "
                "(ENEDIS_SGE_SYNC_ENABLED désactivé)."
            ),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class EnedisSgeTimeoutError(BaseError):
    """Raised when the Enedis SGE call times out."""

    def __init__(self):
        super().__init__(
            name="EnedisSgeTimeoutError",
            message="Le service Enedis SGE n'a pas répondu dans les temps.",
            status_code=HTTP_504_GATEWAY_TIMEOUT,
        )


class EnedisSgeApiError(BaseError):
    """Raised when the Enedis SGE call fails with a non-business error."""

    def __init__(self, detail: str):
        super().__init__(
            name="EnedisSgeApiError",
            message=f"Erreur lors de l'appel au service Enedis SGE : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
        )


class EnedisSgeConsentRefusedError(BaseError):
    """Raised when SGE refuses the consultation for lack of client consent (SGT4G2).

    Distinct from ``EnedisConsentRequiredError``: here the refusal comes from
    SGE itself for a given PDL, not from a missing consent record in our DB.
    """

    def __init__(self, pdl_identifier: str):
        super().__init__(
            name="EnedisSgeConsentRefusedError",
            message=(
                f"Consultation des mesures refusée par Enedis pour le PDL "
                f"{pdl_identifier} : accord client absent ou expiré côté SGE "
                "(SGT4G2)."
            ),
            status_code=HTTP_403_FORBIDDEN,
        )


class EnedisSgeHistoryDepthError(BaseError):
    """Raised when the requested history depth or duration exceeds the SGE
    limits (SGT4L8, SGT5O9, or the code-less production fault « La durée
    demandée n'est pas compatible avec le type de mesure demandé. »)."""

    def __init__(self, code: str | None = None, libelle: str | None = None):
        super().__init__(
            name="EnedisSgeHistoryDepthError",
            message=(
                f"Profondeur d'historique refusée par Enedis SGE "
                f"({code or 'sans code SGT'}) : "
                f"{libelle or 'durée ou ancienneté maximale dépassée'}."
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class EnedisSgeInvalidPeriodError(BaseError):
    """Raised when the requested period is inconsistent (SGT4K4 or local
    validation such as ``date_debut >= date_fin``)."""

    def __init__(self, detail: str):
        super().__init__(
            name="EnedisSgeInvalidPeriodError",
            message=f"Période de mesures invalide : {detail}",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class EnedisSgeInvalidRequestError(BaseError):
    """Raised when SGE rejects the request parameters themselves, e.g.
    « Les pas de puissances demandés sont incorrects. » when ``mesuresPas``
    is sent for ENERGIE (fault without SGT code).

    Not a subclass of ``EnedisSgeApiError`` on purpose: the worker retry
    strategy retries ``EnedisSgeApiError`` while a malformed request is
    permanent and must fail immediately.
    """

    #: No SGT code on this fault; read uniformly with the coded errors.
    code: str | None = None

    def __init__(self, detail: str):
        super().__init__(
            name="EnedisSgeInvalidRequestError",
            message=f"Requête refusée par Enedis SGE : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
        )


class EnedisSgeMeasureUnavailableError(BaseError):
    """Raised when SGE has no measure of the requested type for this point
    (SGT4G3 « Aucune mesure trouvée sur ce point. », SGT4M9, SGT4N8, SGT4Q1).

    Typical of C1-C4 meters asked for daily ENERGIE data: the readings sync
    then falls back on INDEX readings. Final by design (not an
    ``EnedisSgeApiError`` subclass): retrying the same request cannot help.
    """

    def __init__(self, code: str, libelle: str | None = None):
        self.code = code
        super().__init__(
            name="EnedisSgeMeasureUnavailableError",
            message=(
                f"Aucune mesure disponible côté Enedis SGE ({code}) : "
                f"{libelle or 'type de mesure indisponible sur ce point'}."
            ),
            status_code=HTTP_404_NOT_FOUND,
        )


class EnedisSgePointNotFoundError(BaseError):
    """Raised when the point is unknown to the Enedis SI (SGT4F6)."""

    def __init__(self, pdl_identifier: str):
        super().__init__(
            name="EnedisSgePointNotFoundError",
            message=f"Le point {pdl_identifier} est inconnu du SI Enedis (SGT4F6).",
            status_code=HTTP_404_NOT_FOUND,
        )


#: Transport-level SGE failures (timeouts, HTTP/protocol errors — the SOAP
#: equivalent of HTTP 5xx). The only errors worth retrying with backoff:
#: every functional SGE code (consent refused, unknown point, history depth,
#: invalid period/request) is permanent and must fail the job at once.
ENEDIS_TRANSIENT_ERRORS: tuple[type[BaseError], ...] = (
    EnedisSgeTimeoutError,
    EnedisSgeApiError,
)

#: ENERGIE outcomes that make the readings sync fall back on INDEX readings
#: (C1-C4 meters): "no measure of this type" answers and the code-less
#: request rejection production returns for those points. Authorization
#: (SGT4G2) and unknown-point (SGT4F6) errors are excluded on purpose: INDEX
#: would fail identically.
ENEDIS_INDEX_FALLBACK_TRIGGERS: tuple[type[BaseError], ...] = (
    EnedisSgeMeasureUnavailableError,
    EnedisSgeInvalidRequestError,
)
