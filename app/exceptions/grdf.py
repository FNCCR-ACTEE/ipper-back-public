"""GRDF ADICT error classes (local validations and ADICT calls).

Every ADICT failure is a ``GrdfError`` carrying the HTTP status GRDF answered
(``upstream_status``), the GRDF code (``code`` of a ``statut_restitution`` or
``code_statut_traitement``) and the GRDF message (``detail``). The HTTP status
IPPER itself returns (``status_code``) follows the Enedis classes.
"""

from uuid import UUID

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_502_BAD_GATEWAY,
    HTTP_503_SERVICE_UNAVAILABLE,
    HTTP_504_GATEWAY_TIMEOUT,
)

from app.constants.grdf import (
    GRDF_ADICT_CALLS_PER_DAY,
    GRDF_ADICT_HISTORY_YEARS_INFORMATIVES,
    GRDF_ADICT_HISTORY_YEARS_PUBLIEES,
    GRDF_ADICT_RATE_PER_SECOND,
)
from app.exceptions.base import BaseError


class GrdfError(BaseError):
    """Base class of the GRDF ADICT errors.

    ``upstream_status`` is the HTTP status answered by GRDF (``None`` for a
    transport failure), ``code`` the GRDF code and ``detail`` the GRDF message.
    """

    def __init__(
        self,
        *,
        name: str,
        message: str,
        status_code: int,
        upstream_status: int | None = None,
        code: str | None = None,
        detail: str | None = None,
    ) -> None:
        self.upstream_status = upstream_status
        self.code = code
        self.detail = detail
        super().__init__(name=name, message=message, status_code=status_code)


class PDLNotGazNaturelError(BaseError):
    """Raised when a GRDF-only operation targets a non-gas PDL."""

    def __init__(self, pdl_id: UUID, energy_class: str):
        self.pdl_id = pdl_id
        self.energy_class = energy_class
        super().__init__(
            name="PDLNotGazNaturelError",
            message=(
                f"Le PDL {pdl_id} n'est pas un PDL gaz naturel "
                f"(type actuel: {energy_class}). "
                "La récupération des données GRDF n'est possible que "
                "pour les PDL gaz naturel."
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class PDLGrdfUniteNonKwhError(BaseError):
    """Raised when a GRDF collection targets a gas PDL not counted in kWh.

    GRDF serves kWh and its readings are stored as is: on a PDL counted in
    m3 they would be read as volumes.
    """

    def __init__(self, pdl_id: UUID, unit: str):
        self.pdl_id = pdl_id
        self.unit = unit
        super().__init__(
            name="PDLGrdfUniteNonKwhError",
            message=(
                f"Le PDL {pdl_id} est en {unit} : la collecte GRDF n'est "
                "possible que pour un PDL gaz naturel en kWh."
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class GrdfConsentementRequiredError(BaseError):
    """Raised when an access right is requested for a PDL whose OP has no
    active GRDF consent."""

    def __init__(self, op_id: str):
        super().__init__(
            name="GrdfConsentementRequiredError",
            message=(
                f"L'organisme {op_id} n'a pas de consentement GRDF actif : "
                "aucun droit d'accès ne peut être déclaré."
            ),
            status_code=HTTP_409_CONFLICT,
        )


class GrdfDroitAccesAbsentError(BaseError):
    """Raised when a gas PDL has no GRDF access right (never declared)."""

    def __init__(self, pdl_id: UUID):
        super().__init__(
            name="GrdfDroitAccesAbsentError",
            message=f"Aucun droit d'accès GRDF n'a été déclaré pour le PDL {pdl_id}.",
            status_code=HTTP_404_NOT_FOUND,
        )


class GrdfDroitAccesIntrouvableError(BaseError):
    """Raised when no GRDF access right holds the given IPPER identifier."""

    def __init__(self, droit_id: UUID):
        super().__init__(
            name="GrdfDroitAccesIntrouvableError",
            message=f"Le droit d'accès GRDF {droit_id} est introuvable.",
            status_code=HTTP_404_NOT_FOUND,
        )


class GrdfDroitAccesNonDeclareError(BaseError):
    """Raised when an operation needs a right GRDF knows, on a row whose
    declaration did not go through (no ``id_droit_acces``)."""

    def __init__(self, droit_id: UUID):
        super().__init__(
            name="GrdfDroitAccesNonDeclareError",
            message=(
                f"Le droit d'accès GRDF {droit_id} n'a jamais été déclaré à "
                "GRDF : aucune preuve ne peut lui être transmise."
            ),
            status_code=HTTP_409_CONFLICT,
        )


class GrdfNotConfiguredError(GrdfError):
    """Raised when a real ADICT call is attempted while the connection settings
    (``GRDF_ADICT_API_BASE_URL``, ``TOKEN_URL``, ``CLIENT_ID``, ``CLIENT_SECRET``,
    ``SCOPE``) are missing. Not transient: an operator must fill them."""

    def __init__(self, missing: list[str]):
        self.missing = missing
        super().__init__(
            name="GrdfNotConfiguredError",
            message=(
                "Le service GRDF ADICT n'est pas configuré pour cet environnement "
                f"(variables manquantes : {', '.join(missing)})."
            ),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class GrdfSyncDisabledError(GrdfError):
    """Raised when a GRDF collection is requested while the global kill
    switch (``GRDF_ADICT_SYNC_ENABLED``) is off.

    Kept out of ``GRDF_TRANSIENT_ERRORS``: a disabled sync is an operator
    decision, never a transient failure to retry.
    """

    def __init__(self):
        super().__init__(
            name="GrdfSyncDisabledError",
            message=(
                "La collecte des données GRDF est temporairement suspendue "
                "(GRDF_ADICT_SYNC_ENABLED désactivé)."
            ),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class GrdfTimeoutError(GrdfError):
    """Raised when the GRDF ADICT call (API or token endpoint) times out."""

    def __init__(self):
        super().__init__(
            name="GrdfTimeoutError",
            message="Le service GRDF ADICT n'a pas répondu dans les temps.",
            status_code=HTTP_504_GATEWAY_TIMEOUT,
        )


class GrdfApiError(GrdfError):
    """Raised when the ADICT call fails with a non-business error: transport
    failure, 5xx, 408/502/503/504, unreadable answer. Transient: retried by
    the worker."""

    def __init__(
        self,
        detail: str,
        *,
        upstream_status: int | None = None,
        code: str | None = None,
    ):
        super().__init__(
            name="GrdfApiError",
            message=f"Erreur lors de l'appel au service GRDF ADICT : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
            code=code,
            detail=detail,
        )


class GrdfRateLimitError(GrdfError):
    """Raised when GRDF answers 429: the contractual quota (per second and per
    day, every endpoint included, see :mod:`app.constants.grdf`) is exceeded.
    Transient."""

    def __init__(self, detail: str | None = None):
        super().__init__(
            name="GrdfRateLimitError",
            message=(
                f"Quota d'appels GRDF ADICT dépassé ({GRDF_ADICT_RATE_PER_SECOND:g} "
                f"requête par seconde, {GRDF_ADICT_CALLS_PER_DAY} appels par jour)"
                + (f" : {detail}" if detail else ".")
            ),
            status_code=HTTP_429_TOO_MANY_REQUESTS,
            upstream_status=429,
            detail=detail,
        )


class GrdfAuthError(GrdfError):
    """Raised when the OAuth2 token request fails (``invalid_client``,
    ``invalid_scope``...) or when ADICT still rejects the bearer token after
    one refresh. Definitive: credentials or scope are wrong."""

    def __init__(
        self,
        detail: str,
        *,
        upstream_status: int | None = None,
        code: str | None = None,
    ):
        super().__init__(
            name="GrdfAuthError",
            message=f"Échec de l'authentification auprès de GRDF ADICT : {detail}",
            status_code=HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
            code=code,
            detail=detail,
        )


class GrdfInvalidRequestError(GrdfError):
    """Raised when GRDF rejects the request itself with a definitive 4xx that
    maps to no business error (missing role, malformed field...).

    Not transient on purpose: a malformed request must fail at once, never be
    retried (same reasoning as ``EnedisSgeInvalidRequestError``).
    """

    def __init__(
        self,
        detail: str,
        *,
        upstream_status: int | None = None,
        code: str | None = None,
    ):
        super().__init__(
            name="GrdfInvalidRequestError",
            message=(
                f"Requête refusée par GRDF ADICT ({code or 'sans code'}) : {detail}"
            ),
            status_code=HTTP_502_BAD_GATEWAY,
            upstream_status=upstream_status,
            code=code,
            detail=detail,
        )


class GrdfRestitutionRetryError(GrdfError):
    """Raised when a 200 answer carries a ``statut_restitution`` ``2000100``
    (« Veuillez retenter votre appel ») on at least one period block: GRDF
    could not serve the whole stream. Transient: the call is replayed."""

    def __init__(self, *, pce: str | None = None, message: str | None = None):
        super().__init__(
            name="GrdfRestitutionRetryError",
            message=(
                f"GRDF ADICT demande de rejouer l'appel pour le PCE {pce or '?'} "
                f"(code 2000100) : "
                f"{message or 'erreur lors de l’exécution de la requête'}"
            ),
            status_code=HTTP_502_BAD_GATEWAY,
            upstream_status=200,
            code="2000100",
            detail=message,
        )


class GrdfDroitAccesRequiredError(GrdfError):
    """Raised when GRDF refuses the data for lack of a usable access right on
    the PCE: no right (``1000002``), expired (``1000001``), revoked by the
    holder (``1000003``/``1000014``) or by the third party (``1000005``), or a
    perimeter that does not cover the requested data (``1000009``,
    ``1000010``, ``1000020``, ``1000021`` on HTTP 200). Definitive."""

    def __init__(
        self,
        *,
        pce: str | None = None,
        code: str | None = None,
        message: str | None = None,
        upstream_status: int | None = None,
    ):
        super().__init__(
            name="GrdfDroitAccesRequiredError",
            message=(
                f"Accès aux données du PCE {pce or '?'} refusé par GRDF ADICT "
                f"({code or 'sans code'}) : "
                f"{message or 'aucun droit d’accès actif ou périmètre insuffisant'}"
            ),
            status_code=HTTP_403_FORBIDDEN,
            upstream_status=upstream_status,
            code=code,
            detail=message,
        )


class GrdfDroitAccesConflictError(GrdfError):
    """Raised on a 409 of the access-right endpoints: right already existing
    (``1000000003``), meter without an active contract (``1000000004``),
    postal code mismatch (``1000000005``), proof too big (``2000000005``) or
    with a forbidden format (``2000000002``). Definitive."""

    def __init__(self, *, code: str | None = None, message: str | None = None):
        super().__init__(
            name="GrdfDroitAccesConflictError",
            message=(
                f"Conflit sur le droit d'accès GRDF ADICT ({code or 'sans code'}) : "
                f"{message or 'demande refusée'}"
            ),
            status_code=HTTP_409_CONFLICT,
            upstream_status=409,
            code=code,
            detail=message,
        )


class GrdfPceNotFoundError(GrdfError):
    """Raised when the PCE is unknown to GRDF (PUT droit_acces 404
    ``1000000006``)."""

    def __init__(
        self, pce: str, *, code: str | None = None, message: str | None = None
    ):
        super().__init__(
            name="GrdfPceNotFoundError",
            message=(
                f"Le PCE {pce} est inconnu de GRDF ADICT ({code or 'sans code'})"
                + (f" : {message}" if message else ".")
            ),
            status_code=HTTP_404_NOT_FOUND,
            upstream_status=404,
            code=code,
            detail=message,
        )


class GrdfDroitAccesNotFoundError(GrdfError):
    """Raised when the access right is unknown or no longer active (PATCH
    revocation / PUT preuves 404 ``1000000001``)."""

    def __init__(
        self,
        id_droit_acces: str,
        *,
        code: str | None = None,
        message: str | None = None,
    ):
        super().__init__(
            name="GrdfDroitAccesNotFoundError",
            message=(
                f"Le droit d'accès {id_droit_acces} est inconnu de GRDF ADICT "
                f"({code or 'sans code'})" + (f" : {message}" if message else ".")
            ),
            status_code=HTTP_404_NOT_FOUND,
            upstream_status=404,
            code=code,
            detail=message,
        )


class GrdfHistoryDepthError(GrdfError):
    """Raised when ``date_debut`` is older than the history GRDF keeps (400
    ``1000010`` for the published data, ``1000030`` for the informative data,
    depths in :mod:`app.constants.grdf`). Definitive."""

    def __init__(self, *, code: str | None = None, libelle: str | None = None):
        super().__init__(
            name="GrdfHistoryDepthError",
            message=(
                f"Profondeur d'historique refusée par GRDF ADICT "
                f"({code or 'sans code'}, {GRDF_ADICT_HISTORY_YEARS_PUBLIEES} ans "
                f"pour les données publiées, {GRDF_ADICT_HISTORY_YEARS_INFORMATIVES} "
                f"ans pour les informatives) : "
                f"{libelle or 'ancienneté maximale dépassée'}"
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            upstream_status=400,
            code=code,
            detail=libelle,
        )


class GrdfInvalidPeriodError(GrdfError):
    """Raised when the requested period is inconsistent: ``date_fin`` in the
    future (400 ``1000016``) or a local validation. Definitive."""

    def __init__(self, detail: str, *, code: str | None = None):
        super().__init__(
            name="GrdfInvalidPeriodError",
            message=f"Période GRDF ADICT invalide : {detail}",
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            upstream_status=400 if code else None,
            code=code,
            detail=detail,
        )


#: The only ADICT failures worth retrying with backoff: timeouts, transport
#: errors and 5xx, the 429 quota, and the 200 streams GRDF asks to replay
#: (``2000100``). Every other error (credentials, access rights, history
#: depth, malformed request) is permanent and must fail the job at once.
GRDF_TRANSIENT_ERRORS: tuple[type[BaseError], ...] = (
    GrdfTimeoutError,
    GrdfApiError,
    GrdfRateLimitError,
    GrdfRestitutionRetryError,
)
