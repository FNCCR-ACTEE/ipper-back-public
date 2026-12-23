"""Referentiel error classes.

Three families live here:

- the read-path errors raised while serving an API request
  (``ReferentielParcelleNotFoundError``, ``ParcelleNotFoundError``, ...): they
  inherit from :class:`app.exceptions.base.BaseError` so a route can return
  them as HTTP responses;
- the write-path errors of the referentiels applier
  (``ReferentielWriteError`` and its two siblings): internal worker errors
  (Procrastinate tasks), never returned to an API client. Like
  ``EmailSendError``, they inherit from :class:`RuntimeError` rather than
  ``BaseError``: raising one must never be translated into an HTTP response,
  it selects the applier's recovery (isolate the row / retry / alert);
- the sync errors of the reference datasets (``ReferentielSync*Error``): the
  same worker-only family, raised when a full reload of a dataset cannot run
  or is refused.

Every worker-path error class is deliberately a sibling of the others, never
their parent: each one demands a different reaction, so catching
``ReferentielWriteError`` must never swallow a transient or a configuration
failure, and a circuit breaker of the sync must never be mistaken for a
transient network error.

On the read path there is no upstream to blame: every infrastructure failure
of a referentiel query — connection loss, statement timeout, missing table,
permission denied — collapses into :class:`ReferentielUnavailableError` (503),
whatever the driver raised. Data semantics are separate: an unknown key stays
a 400 / 404 / 422, raised by the facade.
"""

from starlette.status import (
    HTTP_400_BAD_REQUEST,
    HTTP_404_NOT_FOUND,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from app.enums.validation_error import ValidationErrorCodeEnum
from app.exceptions.base import BaseError, Loc
from app.exceptions.validation import field_error
from app.ressources.string import (
    ADRESSE_SUGGESTION_AUCUNE_GEOMETRIE,
    ADRESSE_SUGGESTION_EMPRISE_INVALIDE,
    ADRESSE_SUGGESTION_EMPRISE_TROP_GRANDE,
    ADRESSE_SUGGESTION_PARCELLES_INTROUVABLES,
    ADRESSE_SUGGESTION_PARCELLES_SANS_EMPRISE,
    ADRESSE_SUGGESTION_RNB_INTROUVABLES,
    PARCELLES_INTROUVABLES,
    REFERENTIEL_FAMILLE_REQUISE,
    REFERENTIEL_INDISPONIBLE,
    REFERENTIEL_PARCELLE_AUCUNE_REFERENCE,
    REFERENTIEL_PARCELLE_INTROUVABLE,
    REFERENTIEL_PLUSIEURS_FAMILLES,
    SIREN_EXTERNAL_LOOKUP_UNAVAILABLE,
    SIREN_INTROUVABLE,
)


class SingleFamilyRequiredError(BaseError):
    """Raised when none of the mutually exclusive input families is provided."""

    def __init__(self, families: list[str]):
        self.families = list(families)
        super().__init__(
            name="SingleFamilyRequiredError",
            message=REFERENTIEL_FAMILLE_REQUISE.format(
                families=", ".join(self.families)
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class MultipleFamiliesError(BaseError):
    """Raised when more than one mutually exclusive input family is provided."""

    def __init__(self, families: list[str]):
        self.families = list(families)
        super().__init__(
            name="MultipleFamiliesError",
            message=REFERENTIEL_PLUSIEURS_FAMILLES.format(
                families=", ".join(sorted(self.families))
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class ReferentielRnbNoIdsProvidedError(BaseError):
    """Raised when no rnbId query parameter is provided."""

    def __init__(self):
        super().__init__(
            name="ReferentielRnbNoIdsProvidedError",
            message="Aucun rnbId fourni dans la requ\u00eate.",
            status_code=HTTP_400_BAD_REQUEST,
        )


class ReferentielParcelleNoReferencesProvidedError(BaseError):
    """Raised when no reference query parameter is provided."""

    def __init__(self):
        super().__init__(
            name="ReferentielParcelleNoReferencesProvidedError",
            message=REFERENTIEL_PARCELLE_AUCUNE_REFERENCE,
            status_code=HTTP_400_BAD_REQUEST,
        )


class SirenNotFoundError(BaseError):
    """Raised when a SIREN is not found in DB nor via the external API.

    ``loc`` names the payload field that carried the SIREN, so a client can
    point at the edited cell instead of relying on the message wording.
    """

    def __init__(self, siren: str, *, loc: Loc | None = None):
        message = SIREN_INTROUVABLE.format(siren=siren)
        super().__init__(
            name="SirenNotFoundError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=(
                None
                if loc is None
                else [
                    field_error(
                        ValidationErrorCodeEnum.siren_not_found, loc, message, siren
                    )
                ]
            ),
        )


class ParcelleNotFoundError(BaseError):
    """Raised when parcelle references are unknown to the referentiel.

    Unlike :class:`ReferentielUnavailableError` (the tables could not be
    read), this is a client input error: the query answered but does not know
    the provided reference_cadastrale values. ``loc`` names the field that
    carried them (body field or query parameter).
    """

    def __init__(self, references: list[str], *, loc: Loc | None = None):
        message = PARCELLES_INTROUVABLES.format(
            references=", ".join(sorted(references))
        )
        super().__init__(
            name="ParcelleNotFoundError",
            message=message,
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            errors=(
                None
                if loc is None
                else [
                    field_error(
                        ValidationErrorCodeEnum.parcelle_not_found,
                        loc,
                        message,
                        sorted(references),
                    )
                ]
            ),
        )


class ReferentielParcelleNotFoundError(BaseError):
    """Raised when ``GET /referentiel/parcelles/{reference}`` has nothing to return.

    Unlike :class:`ParcelleNotFoundError` (422: one or more unknown references
    in a *write* payload), this is the detail-resource 404: the referentiel
    does not know the requested reference, or knows it without a usable
    emprise, so there is no footprint to display.
    """

    def __init__(self, reference: str):
        super().__init__(
            name="ReferentielParcelleNotFoundError",
            message=REFERENTIEL_PARCELLE_INTROUVABLE.format(reference=reference),
            status_code=HTTP_404_NOT_FOUND,
        )


class RnbNotFoundError(BaseError):
    """Raised when RNB ids of a write payload are unknown to the referentiel.

    The RNB analogue of :class:`ParcelleNotFoundError`: the API answered but
    has no emprise for the provided ``rnb_id`` values.
    """

    def __init__(self, rnb_ids: list[str]):
        super().__init__(
            name="RnbNotFoundError",
            message=(
                "Bâtiments RNB inconnus du référentiel ou sans emprise : "
                + ", ".join(sorted(rnb_ids))
            ),
            status_code=HTTP_422_UNPROCESSABLE_CONTENT,
        )


class SirenExternalLookupUnavailableError(BaseError):
    """Raised when the external SIREN lookup API is unreachable."""

    def __init__(self, siren: str):
        super().__init__(
            name="SirenExternalLookupUnavailableError",
            message=SIREN_EXTERNAL_LOOKUP_UNAVAILABLE.format(siren=siren),
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )


class ReferentielWriteError(RuntimeError):
    """Permanent failure applying a diff to the referentiel write target.

    The statement — or the row it carried — cannot be replayed successfully.
    ``code`` keeps the SQLSTATE, which is what tells the three situations
    apart:

    - a row-level SQLSTATE (``23502`` NOT NULL, ``22001`` value too long,
      ``22023`` invalid parameter value, ``22P02`` invalid text
      representation, ``XX000`` unparsable geometry): the row is the problem —
      isolate it and skip it with the matching ``skip_reason``;
    - a bug of ours (``21000`` duplicate keys in one statement, a delete that
      returns a key nobody asked for): fix the request or raise, never skip the
      data team's event;
    - anything else, SQLSTATE or not: the target is at fault, raise.

    ``target_not_found`` is never produced here: an absent row is an empty
    answer, not an error.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = code
        super().__init__(message)


class ReferentielWriteTransientError(RuntimeError):
    """Infrastructure failure: a statement timeout, a deadlock, a lost
    connection, a server restarting, resources exhausted.

    Nothing is known about the state of the target rows: the applier gives the
    batch back to the queue (``pending``), stops the table and lets
    Procrastinate retry the task — the next tick resumes where this one
    stopped. ``code`` carries the SQLSTATE when there is one.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = code
        super().__init__(message)


class ReferentielWriteForbiddenError(RuntimeError):
    """Configuration failure: the applier must raise and alert, not skip rows.

    Covers the SQLSTATEs that prove the target itself is unusable — ``42P01``
    missing table, ``42703`` missing column, ``42501`` missing privilege. No
    row of the batch is responsible, so marking rows ``skipped`` would silently
    lose data the data team sent; the applier raises, the job fails and Sentry
    alerts.
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = code
        super().__init__(message)


class ReferentielSyncCircuitBreakerError(RuntimeError):
    """The dataset failed the sanity checks; nothing was written.

    A row count under the configured floor, or a mass deletion above the
    allowed share of the table: the source file is truncated, replaced by a
    wrong dataset, or the merge is wrong. The circuit opens *before* any write
    on the target, so the current dataset is still in place and the operator
    decides — the job is not retried.
    """


class ReferentielSyncSourceError(RuntimeError):
    """The upstream dataset cannot be used as it stands.

    The dataset API lists no expected resource, the archive holds no address
    file, a required CSV column is missing, the archive is not a tar, or too
    many lines could not be parsed. Distinct from a transient failure of the
    transfer — a download the server cut or a corrupt gzip body, raised as
    ``httpx.TransportError`` / ``zlib.error`` — which the task retries:
    retrying a malformed source would only fail again.
    """


class ReferentielSyncTransientError(RuntimeError):
    """A refusal of the source server that a later attempt may succeed on.

    Raised for the HTTP statuses worth retrying — a 5xx and a 429 — which the
    periodic task retries. Any other status — a 404/410 on a stale archive
    URL, a 403 — stays an ``httpx.HTTPStatusError`` and fails the job at
    once: the next attempt would ask the same URL.
    """


class ReferentielSyncEnvironmentError(RuntimeError):
    """This environment cannot hold the dataset the sync would write.

    The address table of a sample environment (``review``, ``e2e``, a local
    database) holds a few thousand rows, while the national BAN file carries
    twenty-odd million: a sync that ran there would replace the sample with the
    whole dataset. Raised *before* the download, and never retried — the
    environment's configuration is what has to change, not the attempt.
    """


# --- Address suggestions -----------------------------------------------------


class AdresseSuggestionRnbNotFoundError(BaseError):
    """Raised when requested rnbId values are unknown to the referentiel."""

    def __init__(self, rnb_ids: list[str]):
        super().__init__(
            name="AdresseSuggestionRnbNotFoundError",
            message=ADRESSE_SUGGESTION_RNB_INTROUVABLES.format(
                rnb_ids=", ".join(sorted(rnb_ids))
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class AdresseSuggestionParcelleNotFoundError(BaseError):
    """Raised when requested references are unknown to the referentiel."""

    def __init__(self, references: list[str]):
        super().__init__(
            name="AdresseSuggestionParcelleNotFoundError",
            message=ADRESSE_SUGGESTION_PARCELLES_INTROUVABLES.format(
                references=", ".join(sorted(references))
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class AdresseSuggestionNoGeometryError(BaseError):
    """Raised when the input has no usable geometry at all."""

    def __init__(self):
        super().__init__(
            name="AdresseSuggestionNoGeometryError",
            message=ADRESSE_SUGGESTION_AUCUNE_GEOMETRIE,
            status_code=HTTP_400_BAD_REQUEST,
        )


class AdresseSuggestionParcelleNoGeometryError(AdresseSuggestionNoGeometryError):
    """Raised when none of the input parcelles has an emprise.

    A parcelle known to the referentiel but without emprise is skipped with a
    log; the request is only refused when *none* of them has one.
    """

    def __init__(self, references: list[str]):
        super().__init__()
        self.name = "AdresseSuggestionParcelleNoGeometryError"
        self.message = ADRESSE_SUGGESTION_PARCELLES_SANS_EMPRISE.format(
            references=", ".join(sorted(references))
        )


class AdresseSuggestionInvalidEmpriseError(BaseError):
    """Raised when the provided emprise is not a valid WGS84 polygon.

    The GeoJSON schema only validates the shape of the document: a two-point
    ring, a NaN coordinate or a self-intersecting polygon all pass it, then
    blow up in shapely (500) or in PostGIS' ``ST_Intersection`` (503). They
    are client input errors and must be answered 400.
    """

    def __init__(self, reason: str):
        super().__init__(
            name="AdresseSuggestionInvalidEmpriseError",
            message=ADRESSE_SUGGESTION_EMPRISE_INVALIDE.format(reason=reason),
            status_code=HTTP_400_BAD_REQUEST,
        )


class AdresseSuggestionEmpriseTooLargeError(BaseError):
    """Raised when the query geometry is wider than the accepted extent."""

    def __init__(self, extent_m: float, max_extent_m: int):
        super().__init__(
            name="AdresseSuggestionEmpriseTooLargeError",
            message=ADRESSE_SUGGESTION_EMPRISE_TROP_GRANDE.format(
                extent_m=round(extent_m), max_extent_m=max_extent_m
            ),
            status_code=HTTP_400_BAD_REQUEST,
        )


class ReferentielUnavailableError(BaseError):
    """Raised when the referentiel tables cannot be read.

    The single infrastructure failure of the read path: connection loss,
    statement timeout, cancelled query, missing table or column, permission
    denied. The driver's exception is logged and chained, never returned to
    the caller (it carries SQL internals); the client sees a retryable 503.

    This is deliberately *not* a 502: nothing is upstream, the failure is
    ours. Data semantics are separate: an unknown id or reference still
    answers 400 / 404 / 422, raised by the facade from the rows the query
    returned.
    """

    def __init__(self, operation: str):
        super().__init__(
            name="ReferentielUnavailableError",
            message=REFERENTIEL_INDISPONIBLE,
            status_code=HTTP_503_SERVICE_UNAVAILABLE,
        )
        # Kept out of the message (it is not shown to the client) but handy in
        # a log or a test: which query failed.
        self.operation = operation
