import ast
import json
import logging

import sentry_sdk
from sentry_sdk.integrations.logging import (
    LoggingIntegration,
    ignore_logger_for_events,
)
from sentry_sdk.utils import safe_str

from app.core.settings import SentrySettings, get_settings


logger = logging.getLogger(__name__)

# Logger interne du SDK Sentry: tous les messages de debug / erreurs internes
# du SDK passent par ce logger. Il est routé vers le handler console (stdout)
# via app/config/logging.conf ([logger_sentry]), ce qui rend les logs de debug
# visibles dans `docker logs`.
SENTRY_SDK_LOGGER = "sentry_sdk.errors"

# ---------------------------------------------------------------------------
# Hook before_send: trois nettoyages appliqués aux événements d'erreur avant
# envoi (voir les docstrings de chaque fonction):
# 1. retire le wrapper ExceptionGroup générique d'anyio (titre d'issue);
# 2. répare les ``value`` écrasés par un str(list) (autoflush SQLAlchemy);
# 3. allège les événements trop volumineux pour ne pas dépasser la limite
#    d'ingestion Sentry (~1 Mo par événement, au-delà: HTTP 413, l'événement
#    est rejeté et n'apparaît pas dans les Issues).
# ---------------------------------------------------------------------------

# Message générique d'anyio: quand une exception traverse un
# ``BaseHTTPMiddleware`` Starlette (nos middlewares logging/audit/auth), elle
# ressort enveloppée dans un ``ExceptionGroup("unhandled errors in a
# TaskGroup")``. C'est CETTE enveloppe générique que le SDK Sentry capture à la
# frontière ASGI: elle devient le titre de l'issue Sentry (identique pour tous
# les 500 de l'app) et masque la vraie erreur (ex: IntegrityError).
_TASK_GROUP_WRAPPER_VALUE = "unhandled errors in a TaskGroup"
_EXCEPTION_GROUP_TYPES = ("ExceptionGroup", "BaseExceptionGroup")

# Limite d'ingestion Sentry: ~1 Mo par événement (au-delà, l'ingest répond
# HTTP 413 « envelope exceeded size limits for type 'event' » et l'événement
# est perdu — il est compté comme rejeté dans les stats, sans trace côté
# Issues). On vise une marge de sécurité sous cette limite.
_MAX_EVENT_PAYLOAD_BYTES = 800_000
_BREADCRUMBS_KEEP = 30
_BREADCRUMB_MESSAGE_MAX = 300


def _is_generic_task_group_wrapper(exception: dict) -> bool:
    """True si l'entrée d'exception est le wrapper anyio générique."""
    mechanism = exception.get("mechanism")
    if not isinstance(mechanism, dict) or not mechanism.get("is_exception_group"):
        return False
    if exception.get("type") not in _EXCEPTION_GROUP_TYPES:
        return False
    return exception.get("value") == _TASK_GROUP_WRAPPER_VALUE


def _unwrap_task_group_exceptions(event, hint):
    """Étape before_send n°1: retire le wrapper ExceptionGroup générique.

    Les exceptions non gérées traversent la pile de middlewares
    ``BaseHTTPMiddleware`` et arrivent au SDK sous la forme aplatie
    ``[ExceptionGroup("unhandled errors in a TaskGroup"), <vraie erreur>]``.
    Sans nettoyage, le titre de l'issue Sentry est ce message générique,
    identique pour toutes les erreurs 500 de l'application.

    On ne supprime QUE ce wrapper reconnu (message anyio), jamais un
    ExceptionGroup métier. En cas de moindre doute, l'événement est renvoyé
    tel quel: un hook ``before_send`` qui lève fait perdre l'événement (le SDK
    considère ``None`` comme un drop).
    """
    try:
        exception = event.get("exception") if isinstance(event, dict) else None
        values = exception.get("values") if isinstance(exception, dict) else None
        if not isinstance(values, list) or len(values) < 2:
            return event

        unwrapped = False
        while len(values) >= 2 and _is_generic_task_group_wrapper(values[0]):
            values.pop(0)
            unwrapped = True

        if not unwrapped:
            return event

        # Les parent_id du SDK référencent les positions dans la liste
        # d'origine (le groupe racine en tête): après retrait du wrapper ils
        # pointent sur des entrées déplacées ou supprimées. Les liens de
        # cause réels (``raise ... from ...``) ne passent pas par parent_id,
        # on peut donc les retirer sans perte.
        for value in values:
            mechanism = value.get("mechanism")
            if not isinstance(mechanism, dict):
                continue
            if (
                mechanism.pop("parent_id", None) is not None
                and mechanism.get("type") == "chained"
            ):
                mechanism["type"] = "generic"

        return event
    except Exception:  # nosec B110 - ne jamais perdre l'événement à cause du hook
        logger.debug(
            "Impossible de retirer le wrapper ExceptionGroup de l'événement Sentry",
            exc_info=True,
        )
        return event


def _event_payload_size(event: dict) -> int:
    """Taille du payload JSON tel qu'il sera envoyé (même mesure que Relay)."""
    return len(json.dumps(event).encode())


def _iter_stacktraces(event: dict):
    """Yield les dicts stacktrace des interfaces exception et threads."""
    for value in (event.get("exception") or {}).get("values") or []:
        stacktrace = (value or {}).get("stacktrace")
        if isinstance(stacktrace, dict):
            yield stacktrace
    for thread in (event.get("threads") or {}).get("values") or []:
        stacktrace = (thread or {}).get("stacktrace")
        if isinstance(stacktrace, dict):
            yield stacktrace


def _trim_breadcrumbs(event: dict) -> None:
    """Garde les derniers breadcrumbs, tronqués (les plus récents sont les
    plus proches de l'erreur)."""
    breadcrumbs = event.get("breadcrumbs")
    if not isinstance(breadcrumbs, dict):
        return
    values = breadcrumbs.get("values")
    if not isinstance(values, list):
        return
    kept = values[-_BREADCRUMBS_KEEP:]
    for crumb in kept:
        if not isinstance(crumb, dict):
            continue
        crumb.pop("data", None)
        message = crumb.get("message")
        if isinstance(message, str) and len(message) > _BREADCRUMB_MESSAGE_MAX:
            crumb["message"] = message[:_BREADCRUMB_MESSAGE_MAX] + "…[trunc]"
    breadcrumbs["values"] = kept


def _trim_oversized_event(event, hint):
    """Étape before_send n°2: allège les événements au-delà de la limite
    d'ingestion Sentry (~1 Mo), sinon ils sont rejetés en HTTP 413 et
    n'apparaissent jamais dans les Issues.

    Constat mesuré sur un 500 réel (IntegrityError SQLAlchemy): 3,4 Mo, dont
    99,8 % constitués des ``vars`` des frames *système* (objets internes
    SQLAlchemy/psycopg sérialisés). Les passes, de la moins destructive à la
    plus aggressive:

    1. retire les ``vars`` des frames hors application (``in_app != true``):
       ce sont des internes de bibliothèques; les variables locales des
       frames de l'app, utiles au debug, sont conservées ;
    2. réduit les breadcrumbs (les plus anciens d'abord) ;
    3. retire toutes les ``vars`` restantes et les contextes de source.

    Défensif: en cas d'erreur inattendue, l'événement part tel quel.
    """
    try:
        if not isinstance(event, dict):
            return event

        size = _event_payload_size(event)
        if size <= _MAX_EVENT_PAYLOAD_BYTES:
            return event
        original_size = size

        # Passe 1: vars des frames système (in_app != True)
        for stacktrace in _iter_stacktraces(event):
            for frame in stacktrace.get("frames") or []:
                if isinstance(frame, dict) and frame.get("in_app") is not True:
                    frame.pop("vars", None)
        size = _event_payload_size(event)

        # Passe 2: breadcrumbs
        if size > _MAX_EVENT_PAYLOAD_BYTES:
            _trim_breadcrumbs(event)
            size = _event_payload_size(event)

        # Passe 3: toutes les vars restantes + contextes de source
        if size > _MAX_EVENT_PAYLOAD_BYTES:
            for stacktrace in _iter_stacktraces(event):
                for frame in stacktrace.get("frames") or []:
                    if isinstance(frame, dict):
                        frame.pop("vars", None)
                        frame.pop("pre_context", None)
                        frame.pop("post_context", None)
            size = _event_payload_size(event)

        logger.warning(
            "Sentry: événement trop volumineux (%d octets) allégé à %d octets "
            "(limite d'ingestion ~1 Mo, sinon rejet HTTP 413)",
            original_size,
            size,
        )
        return event
    except Exception:  # nosec B110 - ne jamais perdre l'événement à cause du hook
        logger.debug(
            "Impossible d'alléger l'événement Sentry trop volumineux",
            exc_info=True,
        )
        return event


def _unwrap_stringified_list(message) -> str | None:
    """Si ``message`` est la représentation ``str()`` d'une liste de chaînes
    (ex: ``"['...']"``), renvoie la chaîne déballée; sinon ``None``."""
    if not isinstance(message, str) or not (
        message.startswith("[") and message.endswith("]")
    ):
        return None
    try:
        parsed = ast.literal_eval(message)
    except ValueError, SyntaxError:
        return None
    if isinstance(parsed, list) and parsed and all(isinstance(x, str) for x in parsed):
        return "\n".join(parsed)
    return None


def _restore_stringified_list_values(event, hint):
    """Étape before_send n°3: répare les ``value`` écrasés par un ``str(list)``.

    Cas concret (SQLAlchemy): quand une erreur de flush survient pendant
    l'autoflush déclenché par une query, ``Session._autoflush`` attache à
    l'exception un ``detail`` — une LISTE de chaînes (cf. ``add_detail``). Le
    SDK, dans ``get_error_message()``, fait
    ``getattr(e, "message", "") or getattr(e, "detail", "") or str(e)``: le
    ``detail`` (véridique) court-circuite ``str(e)`` (le message complet avec
    la clé dupliquée et le SQL) et la liste est sérialisée en l'état, ce qui
    donne le titre d'issue cryptique ``IntegrityError ['raised as a result of
    Query-invoked autoflush; ...']``.

    On remplace ce champ par le vrai message de l'exception (disponible via
    ``hint["exc_info"]``) quand c'est possible, sinon on déballe la liste.
    Défensif: en cas d'erreur inattendue, l'événement part tel quel.
    """
    try:
        if not isinstance(event, dict):
            return event
        exception = event.get("exception")
        values = exception.get("values") if isinstance(exception, dict) else None
        if not isinstance(values, list) or not values:
            return event

        exc_info = (hint or {}).get("exc_info") if isinstance(hint, dict) else None

        for i, value in enumerate(values):
            if not isinstance(value, dict):
                continue
            unwrapped = _unwrap_stringified_list(value.get("value"))
            if unwrapped is None:
                continue

            # Le message complet est disponible pour l'exception propagée
            # (la dernière de la chaîne) via hint["exc_info"].
            is_last = i == len(values) - 1
            if (
                is_last
                and exc_info
                and exc_info[1] is not None
                and type(exc_info[1]).__name__ == value.get("type")
            ):
                value["value"] = safe_str(exc_info[1])
                continue

            value["value"] = unwrapped

        return event
    except Exception:  # nosec B110 - ne jamais perdre l'événement à cause du hook
        logger.debug(
            "Impossible de réparer les value d'exception str(list) de l'événement Sentry",
            exc_info=True,
        )
        return event


def _prepare_sentry_event(event, hint):
    """Hook ``before_send`` enregistré dans ``sentry_sdk.init``."""
    event = _unwrap_task_group_exceptions(event, hint)
    event = _restore_stringified_list_values(event, hint)
    return _trim_oversized_event(event, hint)


def setup_sentry():
    sentry_settings = SentrySettings()

    if sentry_settings.sentry_dsn is None:
        return

    if sentry_settings.sentry_debug:
        # Passe le logger du SDK en DEBUG *avant* ``init`` pour que la
        # séquence d'initialisation elle-même (intégrations, transport…) soit
        # logguée. Les records ressortent ensuite sur stdout (→ docker logs)
        # grâce au handler console déclaré dans app/config/logging.conf.
        logging.getLogger(SENTRY_SDK_LOGGER).setLevel(logging.DEBUG)

    # FastMCP logs every failed tool call in ERROR, including the expected
    # 4xx of the toolbox routes and the refusals of the write-mode middleware;
    # McpAuditMiddleware logs those itself with the right level. SDK 3.x:
    # ``ignore_logger_for_events`` silences events and breadcrumbs (the former
    # ``ignore_logger``, which now only concerns Sentry logs).
    ignore_logger_for_events("fastmcp.server.server")

    sentry_sdk.init(
        dsn=sentry_settings.sentry_dsn,
        debug=sentry_settings.sentry_debug,
        environment=get_settings().environment,
        # SDK 3.x: ``send_default_pii`` n'existe plus, ``data_collection`` le
        # remplace. Ses valeurs par défaut collectent PLUS que l'ancien
        # ``send_default_pii=True``: utilisateur, en-têtes, cookies, query
        # params et corps des requêtes entrantes, mais aussi le corps des
        # requêtes/réponses HTTP sortantes et les entrées/sorties des tools
        # MCP (intégration ``mcp`` auto-activée).
        #
        # Le SDK ne filtre de lui-même que les clés sensibles des cookies,
        # en-têtes et query params. L'``EventScrubber`` de 2.x a disparu: les
        # variables locales des stack frames partent en clair par défaut, or
        # notre ``before_send`` conserve celles des frames applicatives
        # (login, proxy OAuth MCP, clients GRDF/Enedis). Le mode ``denylist``
        # remplace par ``[Filtered]`` toute locale dont le NOM contient un
        # terme sensible (password, token, secret, key, auth, session…).
        # Limite: le contenu d'un dict ou d'un objet n'est pas inspecté
        # (``payload = {"client_secret": ...}`` n'est pas filtré).
        data_collection={"stack_frame_variables": {"mode": "denylist"}},
        #
        # SDK 3.x: l'intégration logging stdlib n'est plus activée par défaut
        # et ne crée plus d'événement à partir des logs sans ``event_level``.
        # On la déclare donc explicitement, à comportement constant:
        # - ``level``: logs Sentry >= INFO, ou aucun si SENTRY_ENABLE_LOGS=false
        #   (remplace ``capture_sentry_logs``, supprimée) ;
        # - ``event_level``: un ``logger.error`` crée toujours une issue ;
        # - ``breadcrumb_level``: breadcrumbs >= INFO.
        integrations=[
            LoggingIntegration(
                level=logging.INFO if sentry_settings.sentry_enable_logs else None,
                event_level=logging.ERROR,
                breadcrumb_level=logging.INFO,
            )
        ],
        traces_sample_rate=sentry_settings.sentry_traces_sample_rate,
        profile_session_sample_rate=sentry_settings.sentry_profiles_sample_rate,
        profile_lifecycle="trace",
        before_send=_prepare_sentry_event,
    )
