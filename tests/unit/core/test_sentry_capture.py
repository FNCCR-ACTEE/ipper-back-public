"""Tests de non-régression: Sentry doit capter les erreurs 500 de l'API.

Vérifie la chaîne complète de capture (init Sentry + intégration
Starlette/FastAPI + middlewares + handler BaseError) avec les MÊMES options
que ``setup_sentry()`` en production: toute réponse 500 doit produire un
événement d'erreur dans Sentry.

Sémantique attendue (comportement SDK 3.x) :
- exception non gérée (ex: ValueError) -> événement ``handled=False``
- BaseError avec status_code 500 -> événement (``handled=True``: l'erreur est
  convertie en réponse JSON par ``base_error_handler``, Sentry la reporte donc
  comme "handled" — elle apparaît tout de même dans les Issues)
- ``logger.error`` hors requête (worker, tâches) -> événement: dépend de
  ``LoggingIntegration(event_level=ERROR)``, que le SDK 3.x n'active plus par
  défaut et que ``setup_sentry()`` déclare explicitement
- BaseError 4xx -> aucun événement (bruit attendu, loggué en WARNING)

Nettoyage du wrapper ExceptionGroup (``before_send``) :
- une exception non gérée traverse les middlewares ``BaseHTTPMiddleware`` et
  arrive au SDK sous la forme ``[ExceptionGroup("unhandled errors in a
  TaskGroup"), <vraie erreur>]``: le hook ``_unwrap_task_group_exceptions``
  retire ce wrapper générique pour que l'issue Sentry affiche l'exception
  racine (ex: ``ValueError``, ``IntegrityError``) et pas un titre identique
  pour tous les 500.
"""

import json
import logging

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import sentry_sdk
from sqlalchemy.exc import IntegrityError
from starlette.status import HTTP_500_INTERNAL_SERVER_ERROR

from app.core.sentry import (
    _MAX_EVENT_PAYLOAD_BYTES,
    _prepare_sentry_event,
    _restore_stringified_list_values,
    _trim_oversized_event,
    _unwrap_task_group_exceptions,
)
from app.exceptions.base import BaseError
from app.exceptions.pdl import PDLNotFoundError


class _Repro500Error(BaseError):
    """Any BaseError mapped to a 5xx: the handler must forward it to Sentry."""

    def __init__(self) -> None:
        super().__init__(
            name="_Repro500Error",
            message="repro",
            status_code=HTTP_500_INTERNAL_SERVER_ERROR,
        )


# Valeurs des locales de la route ``/repro-sentry/secrets``.
_FRAME_SECRET = "s3cr3t-frame-value-do-not-leak"  # nosec B105 - valeur de test
_FRAME_HARMLESS = "pdl-ref-visible"


@pytest.fixture
def sentry_recorder(sentry_env):
    """Initialise Sentry comme en production et enregistre les événements."""
    from app.core.sentry import setup_sentry

    setup_sentry()

    return sentry_env


def _exception_types(event: dict) -> list[str]:
    values = (event.get("exception") or {}).get("values") or []
    return [e.get("type") for e in values]


def _is_unhandled(event: dict) -> bool:
    values = (event.get("exception") or {}).get("values") or []
    return any(not (e.get("mechanism") or {}).get("handled", False) for e in values)


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    """App réelle (middlewares + handler BaseError) avec des routes de test."""

    @app.get("/repro-sentry/boom")
    async def boom():
        raise ValueError("unhandled boom")

    @app.get("/repro-sentry/base-500")
    async def base_500():
        raise _Repro500Error()

    @app.get("/repro-sentry/base-404")
    async def base_404():
        raise PDLNotFoundError(pdl_id="00000000-0000-0000-0000-000000000000")

    @app.get("/repro-sentry/secrets")
    async def leaky_route():
        # Locales nommées comme dans handle_login, le proxy OAuth MCP et les
        # clients GRDF/Enedis. La valeur vient d'une constante de module pour
        # ne pas apparaître dans le contexte source de la frame.
        password = _FRAME_SECRET
        access_token = _FRAME_SECRET
        client_secret = _FRAME_SECRET
        id_token_hint = _FRAME_SECRET
        pdl_ref = _FRAME_HARMLESS
        raise ValueError(
            f"boom {len(password + access_token + client_secret + id_token_hint)}"
            f" {pdl_ref}"
        )

    return TestClient(app, raise_server_exceptions=False)


def _frame_vars(event: dict, function: str) -> dict:
    """Vars de la frame ``function`` dans les stacktraces d'exception."""
    for value in (event.get("exception") or {}).get("values") or []:
        for frame in (value.get("stacktrace") or {}).get("frames") or []:
            if frame.get("function") == function:
                return frame.get("vars") or {}
    return {}


class TestSentryFrameVariablesScrubbing:
    """Le SDK 3.x n'a plus d'``EventScrubber``: sans
    ``data_collection.stack_frame_variables`` en mode ``denylist``, les
    variables locales des frames partent en clair (mots de passe, tokens,
    secrets OAuth)."""

    def test_sensitive_frame_variables_are_filtered(self, client, sentry_recorder):
        """GIVEN une route dont les locales portent des secrets
        WHEN elle lève une exception non gérée
        THEN les variables sensibles valent ``[Filtered]`` dans l'événement,
        la valeur secrète n'y figure nulle part et les variables anodines
        restent disponibles pour le debug."""
        response = client.get("/repro-sentry/secrets")

        assert response.status_code == 500
        events = [
            e for e in sentry_recorder.events if "ValueError" in _exception_types(e)
        ]
        assert events, "aucun événement Sentry pour une exception non gérée"

        for event in events:
            frame_vars = _frame_vars(event, "leaky_route")
            for name in ("password", "access_token", "client_secret", "id_token_hint"):
                # Les vars sont sérialisées par repr(): d'où les quotes.
                assert frame_vars[name] == repr("[Filtered]"), name
            assert _FRAME_HARMLESS in frame_vars["pdl_ref"]
            assert _FRAME_SECRET not in json.dumps(event)


class TestSentryCapture500:
    def test_unhandled_exception_returns_500_and_is_captured_unhandled(
        self, client, sentry_recorder
    ):
        """GIVEN une route qui lève une exception non gérée
        WHEN la route est appelée
        THEN la réponse est 500 et Sentry reçoit un événement non géré."""
        response = client.get("/repro-sentry/boom")

        assert response.status_code == 500
        events = [
            e for e in sentry_recorder.events if "ValueError" in _exception_types(e)
        ]
        assert events, "aucun événement Sentry pour une exception non gérée"
        assert any(_is_unhandled(e) for e in events)

    def test_base_error_500_is_captured(self, client, sentry_recorder):
        """GIVEN une BaseError avec status_code 500
        WHEN la route est appelée
        THEN Sentry reçoit un événement d'erreur pour cette exception."""
        response = client.get("/repro-sentry/base-500")

        assert response.status_code == 500
        events = [
            e for e in sentry_recorder.events if "_Repro500Error" in _exception_types(e)
        ]
        assert events, "aucun événement Sentry pour une BaseError 500"

    def test_base_error_404_does_not_create_issue(self, client, sentry_recorder):
        """GIVEN une BaseError 4xx (erreur client attendue)
        WHEN la route est appelée
        THEN aucune issue n'est créée (log WARNING uniquement)."""
        response = client.get("/repro-sentry/base-404")

        assert response.status_code == 404
        assert sentry_recorder.events == []

    def test_500_base_errors_are_logged_at_error_level(
        self, client, sentry_recorder, caplog
    ):
        """GIVEN le handler BaseError
        WHEN une BaseError 500 est levée
        THEN elle est logguée en ERROR (avec stacktrace) pour surface dans
        Sentry via l'intégration logging."""
        with caplog.at_level(logging.ERROR, logger="app.exceptions.handler"):
            client.get("/repro-sentry/base-500")

        error_records = [
            r
            for r in caplog.records
            if r.name == "app.exceptions.handler" and r.levelno == logging.ERROR
        ]
        assert error_records, "la BaseError 500 doit être logguée en ERROR"
        assert any(r.exc_info for r in error_records), (
            "le log doit porter la stacktrace"
        )


class TestSentryCaptureErrorLogs:
    def test_error_log_creates_an_event(self, sentry_recorder):
        """GIVEN Sentry initialisé comme en production
        WHEN le code applicatif émet un ``logger.error`` (sans exception)
        THEN Sentry reçoit un événement: le SDK 3.x ne le fait plus par
        défaut, c'est ``event_level=ERROR`` de ``setup_sentry()`` qui le
        garantit."""
        logging.getLogger("app.core.test_error_log").error("alerte applicative")

        messages = [
            (e.get("logentry") or {}).get("message") for e in sentry_recorder.events
        ]
        assert "alerte applicative" in messages

    def test_error_log_creates_an_event_when_sentry_logs_are_disabled(
        self, monkeypatch, sentry_recorder
    ):
        """GIVEN SENTRY_ENABLE_LOGS=false (aucun log Sentry)
        WHEN le code applicatif émet un ``logger.error``
        THEN Sentry reçoit quand même un événement: ``event_level`` ne dépend
        pas du réglage qui pilote les logs."""
        from app.core.sentry import setup_sentry

        monkeypatch.setenv("SENTRY_ENABLE_LOGS", "false")
        # Stop the threads of the client of the fixture before replacing it.
        sentry_sdk.get_client().close()
        setup_sentry()

        logging.getLogger("app.core.test_error_log").error("alerte sans logs")

        messages = [
            (e.get("logentry") or {}).get("message") for e in sentry_recorder.events
        ]
        assert "alerte sans logs" in messages


def _task_group_wrapper() -> dict:
    """Entrée d'exception telle que produite par le SDK pour le wrapper anyio
    (forme constatée en captant les événements réels de l'API)."""
    return {
        "type": "ExceptionGroup",
        "value": "unhandled errors in a TaskGroup",
        "mechanism": {
            "type": "starlette",
            "handled": False,
            "is_exception_group": True,
        },
    }


def _exception_entry(type_: str, value: str, **mechanism_extra) -> dict:
    return {
        "type": type_,
        "value": value,
        "mechanism": {"type": "starlette", "handled": False, **mechanism_extra},
    }


def _error_event(values: list) -> dict:
    return {"exception": {"values": values}}


class TestUnwrapTaskGroupExceptions:
    """Tests unitaires du hook ``before_send`` de ``setup_sentry``."""

    def test_single_wrapper_is_removed(self):
        """GIVEN l'événement réel produit par l'API (wrapper anyio + erreur)
        WHEN le hook before_send est appliqué
        THEN le wrapper est retiré et l'erreur racine devient le sommet."""
        event = _error_event(
            [_task_group_wrapper(), _exception_entry("ValueError", "unhandled boom")]
        )

        result = _unwrap_task_group_exceptions(event, {})

        values = result["exception"]["values"]
        assert [v["type"] for v in values] == ["ValueError"]
        assert values[0]["value"] == "unhandled boom"

    def test_nested_wrappers_are_all_removed(self):
        """GIVEN des groupes anyio imbriqués (collapse qui échoue à chaque
        couche de BaseHTTPMiddleware)
        WHEN le hook est appliqué
        THEN tous les wrappers génériques sont retirés."""
        event = _error_event(
            [
                _task_group_wrapper(),
                _task_group_wrapper(),
                _exception_entry("IntegrityError", "duplicate key"),
            ]
        )

        result = _unwrap_task_group_exceptions(event, {})

        values = result["exception"]["values"]
        assert [v["type"] for v in values] == ["IntegrityError"]

    def test_multi_child_group_keeps_all_children(self):
        """GIVEN un groupe contenant plusieurs exceptions (tâches parallèles)
        WHEN le hook est appliqué
        THEN le wrapper est retiré et les deux erreurs sont conservées."""
        event = _error_event(
            [
                _task_group_wrapper(),
                _exception_entry("ValueError", "first"),
                _exception_entry("KeyError", "second"),
            ]
        )

        result = _unwrap_task_group_exceptions(event, {})

        values = result["exception"]["values"]
        assert [v["type"] for v in values] == ["ValueError", "KeyError"]

    def test_bespoke_exception_group_is_kept(self):
        """GIVEN un ExceptionGroup métier (message quelconque)
        WHEN le hook est appliqué
        THEN il est conservé: seul le wrapper générique anyio est retiré."""
        bespoke = {
            "type": "ExceptionGroup",
            "value": "custom batch failure",
            "mechanism": {"type": "generic", "is_exception_group": True},
        }
        event = _error_event(
            [bespoke, _exception_entry("ValueError", "unhandled boom")]
        )

        result = _unwrap_task_group_exceptions(event, {})

        values = result["exception"]["values"]
        assert values[0]["value"] == "custom batch failure"

    def test_lone_group_is_kept(self):
        """GIVEN un événement ne contenant QUE le wrapper (cas dégénéré)
        WHEN le hook est appliqué
        THEN rien n'est retiré: un événement sans exception serait invalide."""
        event = _error_event([_task_group_wrapper()])

        result = _unwrap_task_group_exceptions(event, {})

        assert len(result["exception"]["values"]) == 1

    def test_plain_chained_exception_is_untouched(self):
        """GIVEN une chaîne ``raise ... from ...`` classique (pas de groupe)
        WHEN le hook est appliqué
        THEN l'événement est renvoyé inchangé (y compris parent_id)."""
        cause = _exception_entry("OperationalError", "connection reset")
        cause["mechanism"] = {"type": "chained", "parent_id": 0}
        event = _error_event([_exception_entry("IntegrityError", "dup"), cause])

        result = _unwrap_task_group_exceptions(event, {})

        assert result is event
        assert result["exception"]["values"][1]["mechanism"]["parent_id"] == 0

    def test_promoted_children_lose_stale_parent_reference(self):
        """GIVEN un événement logging dont les enfants portent un parent_id
        référençant le groupe racine
        WHEN le hook est appliqué
        THEN le parent_id obsolète est retiré et ``chained`` devient
        ``generic`` (l'entrée promue devient une exception racine valide)."""
        child = _exception_entry("ValueError", "unhandled boom")
        child["mechanism"] = {"type": "chained", "handled": False, "parent_id": 0}
        event = _error_event([_task_group_wrapper(), child])

        result = _unwrap_task_group_exceptions(event, {})

        mechanism = result["exception"]["values"][0]["mechanism"]
        assert "parent_id" not in mechanism
        assert mechanism["type"] == "generic"
        assert mechanism["handled"] is False

    def test_non_exception_event_is_untouched(self):
        """GIVEN un événement sans exception (capture_message, etc.)
        WHEN le hook est appliqué
        THEN il est renvoyé inchangé."""
        event = {"message": "hello", "level": "info"}

        result = _unwrap_task_group_exceptions(event, {})

        assert result is event

    def test_malformed_event_is_returned_unchanged(self):
        """GIVEN des structures inattendues (l'événement est déjà sérialisé,
        le scrubber peut avoir remplacé des champs par AnnotatedValue)
        WHEN le hook est appliqué
        THEN aucune exception ne fuit: un hook qui lève fait perdre
        l'événement côté SDK."""
        assert _unwrap_task_group_exceptions(
            {"exception": {"values": "not-a-list"}}, {}
        )
        assert _unwrap_task_group_exceptions({"exception": "annotated"}, {})
        assert _unwrap_task_group_exceptions(None, {}) is None
        assert _unwrap_task_group_exceptions("event", {}) == "event"

    def test_hook_is_registered_by_setup_sentry(self, sentry_recorder):
        """GIVEN setup_sentry() tel qu'exécuté en production
        WHEN un client est initialisé
        THEN le hook before_send composé (unwrap + trim) est enregistré."""
        client = sentry_sdk.get_client()
        from app.core.sentry import _prepare_sentry_event as hook

        assert client.options["before_send"] is hook


class TestSentryIssueTitle:
    def test_unhandled_exception_issue_is_the_real_error(self, client, sentry_recorder):
        """GIVEN une route qui lève une exception non gérée
        WHEN la route est appelée
        THEN le sommet de la chaîne d'exceptions est la VRAIE erreur et pas le
        wrapper générique anyio: c'est ce qui détermine le titre et le
        groupement de l'issue Sentry."""
        response = client.get("/repro-sentry/boom")

        assert response.status_code == 500
        events = [
            e for e in sentry_recorder.events if "ValueError" in _exception_types(e)
        ]
        assert events, "aucun événement Sentry pour une exception non gérée"

        for event in events:
            values = event["exception"]["values"]
            assert values[0]["type"] != "ExceptionGroup", (
                "le wrapper anyio ne doit pas devenir le titre de l'issue"
            )
            assert values[0]["type"] == "ValueError"
            assert values[0]["mechanism"]["handled"] is False


def _frame(filename: str, in_app: bool, vars_: dict | None) -> dict:
    frame = {
        "filename": filename,
        "abs_path": f"/code/{filename}",
        "function": "func",
        "lineno": 1,
        "in_app": in_app,
    }
    if vars_ is not None:
        frame["vars"] = vars_
    return frame


def _big_system_vars() -> dict:
    """Vars d'une frame système (interne SQLAlchemy/psycopg) volumineuses."""
    filler = "x" * 4000
    return {
        "self": f"<sqlalchemy.engine.base.Connection object at 0x{filler}>",
        "dialect": f"<sqlalchemy.dialects.postgresql.psycopg object {filler}>",
        "context": f"<sqlalchemy PGExecutionContext object {filler}>",
        "statement": f"<sqlalchemy PGCompiler object {filler}>",
        "cursor": f"<psycopg AsyncAdapt_psycopg_cursor object {filler}>",
    }


def _exception_event_with_frames(frames: list) -> dict:
    return {
        "level": "error",
        "exception": {
            "values": [
                {
                    "type": "IntegrityError",
                    "value": "duplicate key",
                    "mechanism": {"type": "starlette", "handled": False},
                    "stacktrace": {"frames": frames},
                }
            ]
        },
    }


class TestTrimOversizedEvent:
    """Tests du garde-fou de taille (limite d'ingestion Sentry ~1 Mo).

    Un 500 réel (IntegrityError SQLAlchemy) produit un événement de 3,4 Mo:
    99,8 % sont les ``vars`` des frames système. Au-delà de la limite, Sentry
    répond HTTP 413 et l'événement ne crée jamais d'issue.
    """

    def test_oversized_event_drops_system_vars_but_keeps_app_vars(self):
        """GIVEN un événement > 1 Mo (vars système énormes, vars app petites)
        WHEN le hook de trim est appliqué
        THEN l'événement repasse sous la limite, les vars système sont
        retirées et les vars des frames app sont conservées."""
        frames = [
            _frame("sqlalchemy/engine/base.py", False, _big_system_vars())
            for _ in range(220)
        ]
        frames.append(_frame("app/services/user_role.py", True, {"user_id": "abc"}))
        event = _exception_event_with_frames(frames)
        assert _MAX_EVENT_PAYLOAD_BYTES < len(json.dumps(event).encode())

        result = _trim_oversized_event(event, {})

        size = len(json.dumps(result).encode())
        assert size <= _MAX_EVENT_PAYLOAD_BYTES
        system_frames = result["exception"]["values"][0]["stacktrace"]["frames"][:-1]
        assert all("vars" not in f for f in system_frames)
        app_frame = result["exception"]["values"][0]["stacktrace"]["frames"][-1]
        assert app_frame["vars"] == {"user_id": "abc"}
        # Le squelette de la stacktrace est conservé
        assert system_frames[0]["filename"] == "sqlalchemy/engine/base.py"
        assert system_frames[0]["lineno"] == 1

    def test_small_event_is_returned_unchanged(self):
        """GIVEN un événement sous la limite
        WHEN le hook de trim est appliqué
        THEN il est renvoyé tel quel (même objet, rien n'est retiré)."""
        event = _exception_event_with_frames(
            [_frame("app/services/user_role.py", True, {"user_id": "abc"})]
        )

        result = _trim_oversized_event(event, {})

        assert result is event
        assert result["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"] == {
            "user_id": "abc"
        }

    def test_breadcrumbs_are_trimmed_when_still_oversized(self):
        """GIVEN un événement trop gros à cause des seuls breadcrumbs
        (nombreux et longs)
        WHEN le hook de trim est appliqué
        THEN les breadcrumbs sont réduits aux plus récents et tronqués."""
        frames = [_frame("sqlalchemy/engine/base.py", False, None) for _ in range(50)]
        event = _exception_event_with_frames(frames)
        event["breadcrumbs"] = {
            "values": [
                {
                    "message": "SELECT " + "q" * 20_000,
                    "data": {"k": "v"},
                    "type": "default",
                }
                for _ in range(100)
            ]
        }
        assert len(json.dumps(event).encode()) > _MAX_EVENT_PAYLOAD_BYTES

        result = _trim_oversized_event(event, {})

        assert len(json.dumps(result).encode()) <= _MAX_EVENT_PAYLOAD_BYTES
        crumbs = result["breadcrumbs"]["values"]
        assert len(crumbs) <= 30
        assert all("data" not in c for c in crumbs)
        assert all(len(c["message"]) <= 320 for c in crumbs)

    def test_final_fallback_drops_all_vars_and_source_context(self):
        """GIVEN un événement trop gros à cause des vars des frames APP
        WHEN le hook de trim est appliqué
        THEN la passe finale retire toutes les vars et les contextes de
        source, et l'événement repasse sous la limite."""
        frames = [
            _frame("app/services/user_role.py", True, _big_system_vars())
            for _ in range(220)
        ]
        for f in frames:
            f["pre_context"] = ["a", "b"]
            f["post_context"] = ["c", "d"]
        event = _exception_event_with_frames(frames)

        result = _trim_oversized_event(event, {})

        assert len(json.dumps(result).encode()) <= _MAX_EVENT_PAYLOAD_BYTES
        for f in result["exception"]["values"][0]["stacktrace"]["frames"]:
            assert "vars" not in f
            assert "pre_context" not in f
            assert "post_context" not in f

    def test_threads_stacktraces_are_trimmed_too(self):
        """GIVEN un événement dont la grosseur vient de l'interface threads
        WHEN le hook de trim est appliqué
        THEN les frames de threads sont traitées comme celles d'exception."""
        event = _exception_event_with_frames([])
        event["threads"] = {
            "values": [
                {
                    "stacktrace": {
                        "frames": [
                            _frame(
                                "sqlalchemy/engine/base.py",
                                False,
                                _big_system_vars(),
                            )
                            for _ in range(220)
                        ]
                    }
                }
            ]
        }

        result = _trim_oversized_event(event, {})

        assert len(json.dumps(result).encode()) <= _MAX_EVENT_PAYLOAD_BYTES
        frames = result["threads"]["values"][0]["stacktrace"]["frames"]
        assert all("vars" not in f for f in frames)

    def test_malformed_events_pass_through(self):
        """GIVEN des structures inattendues
        WHEN le hook de trim est appliqué
        THEN aucune exception ne fuit et l'événement est renvoyé."""
        assert _trim_oversized_event({"exception": {"values": "not-a-list"}}, {})
        assert _trim_oversized_event({"breadcrumbs": {"values": "nope"}}, {})
        assert _trim_oversized_event(None, {}) is None


def autoflush_event(value: str) -> dict:
    return {
        "level": "error",
        "exception": {
            "values": [
                {
                    "type": "UniqueViolation",
                    "value": 'duplicate key value violates unique constraint "uq_user_op_role_user_op_role"',
                    "mechanism": {"type": "starlette", "handled": False},
                },
                {
                    "type": "IntegrityError",
                    "value": value,
                    "mechanism": {"type": "starlette", "handled": False},
                },
            ]
        },
    }


class TestRestoreStringifiedListValues:
    """Tests de l'étape « value écrasé par un str(list) ».

    Quand un flush échoue pendant l'autoflush déclenché par une query,
    SQLAlchemy attache à l'IntegrityError un ``detail`` (une LISTE de
    chaînes, cf. ``Session._autoflush`` + ``add_detail``) et le SDK, dans
    ``get_error_message()`` (``message or detail or str(e)``), sérialise la
    liste entière: le titre de l'issue devient
    ``IntegrityError ['raised as a result of ...']``.
    """

    AUTOFUSH_DETAIL = (
        "raised as a result of Query-invoked autoflush; "
        "consider using a session.no_autoflush block if this flush is "
        "occurring prematurely"
    )

    def test_bracketed_list_value_is_unwrapped_without_hint(self):
        """GIVEN un événement dont le value de la dernière exception est un
        str(list) (artefact du SDK)
        WHEN le hook est appliqué sans exc_info dans le hint
        THEN la liste est déballée: plus de crochets dans le titre."""
        event = autoflush_event(f"[{json.dumps(self.AUTOFUSH_DETAIL)}]")

        result = _restore_stringified_list_values(event, {})

        assert result["exception"]["values"][1]["value"] == self.AUTOFUSH_DETAIL
        # La cause (psycopg) n'est pas touchée
        assert "duplicate key" in result["exception"]["values"][0]["value"]

    def test_value_restored_from_hint_exc_info_when_type_matches(self):
        """GIVEN le même événement et un hint portant l'exception d'origine
        WHEN le hook est appliqué
        THEN le value est remplacé par le VRAI message (str de l'exception,
        avec la clé dupliquée et le SQL)."""
        real_exc = IntegrityError(
            "INSERT INTO user_op_role ...",
            {"op_id": "237500079"},
            Exception(
                'duplicate key value violates unique constraint "uq_user_op_role_user_op_role"'
            ),
            code="gkpj",
        )
        real_exc.detail = [self.AUTOFUSH_DETAIL]
        event = autoflush_event(f"[{json.dumps(self.AUTOFUSH_DETAIL)}]")
        hint = {"exc_info": (type(real_exc), real_exc, real_exc.__traceback__)}

        result = _restore_stringified_list_values(event, hint)

        value = result["exception"]["values"][1]["value"]
        assert value.startswith("(raised as a result of")
        assert "duplicate key value violates unique constraint" in value
        assert "[SQL: INSERT INTO user_op_role ...]" in value
        # Pas d'artefact str(list) restant
        assert not value.startswith("['")

    def test_hint_with_different_type_is_ignored(self):
        """GIVEN un hint dont l'exception ne correspond pas au type du value
        WHEN le hook est appliqué
        THEN on retombe sur le déballage simple de la liste."""
        unrelated = ValueError("not the right exception")
        event = autoflush_event(f"[{json.dumps(self.AUTOFUSH_DETAIL)}]")
        hint = {"exc_info": (ValueError, unrelated, unrelated.__traceback__)}

        result = _restore_stringified_list_values(event, hint)

        assert result["exception"]["values"][1]["value"] == self.AUTOFUSH_DETAIL

    def test_plain_values_are_untouched(self):
        """GIVEN un événement aux values normaux (pas d'artefact str(list))
        WHEN le hook est appliqué
        THEN il est renvoyé inchangé."""
        event = autoflush_event("duplicate key value violates unique constraint")

        result = _restore_stringified_list_values(event, {})

        assert result is event

    def test_malformed_events_pass_through(self):
        """GIVEN des structures inattendues
        WHEN le hook est appliqué
        THEN aucune exception ne fuit."""
        assert _restore_stringified_list_values({"exception": {"values": 12}}, {})
        assert _restore_stringified_list_values(None, {}) is None
        assert _restore_stringified_list_values({}, None) == {}


class TestPrepareSentryEvent:
    def test_composed_hook_unwraps_group_and_trims_size(self):
        """GIVEN l'événement réel produit en dev: wrapper anyio + 3,4 Mo de
        vars système
        WHEN le hook before_send composé est appliqué
        THEN l'erreur racine devient le sommet ET l'événement tient sous la
        limite d'ingestion."""
        frames = [
            _frame("sqlalchemy/engine/base.py", False, _big_system_vars())
            for _ in range(220)
        ]
        frames.append(_frame("app/services/user_role.py", True, {"user_id": "abc"}))
        event = {
            "level": "error",
            "exception": {
                "values": [
                    {
                        "type": "ExceptionGroup",
                        "value": "unhandled errors in a TaskGroup",
                        "mechanism": {
                            "type": "starlette",
                            "handled": False,
                            "is_exception_group": True,
                        },
                    },
                    {
                        "type": "IntegrityError",
                        "value": "duplicate key",
                        "mechanism": {"type": "starlette", "handled": False},
                        "stacktrace": {"frames": frames},
                    },
                ]
            },
        }

        result = _prepare_sentry_event(event, {})

        values = result["exception"]["values"]
        assert values[0]["type"] == "IntegrityError"
        assert len(json.dumps(result).encode()) <= _MAX_EVENT_PAYLOAD_BYTES
        app_frame = values[0]["stacktrace"]["frames"][-1]
        assert app_frame["vars"] == {"user_id": "abc"}

    def test_composed_hook_repairs_autoflush_title(self):
        """GIVEN l'événement réel d'un 500 autoflush (value str(list))
        WHEN le hook composé est appliqué
        THEN le titre de l'issue est l'IntegrityError avec le vrai message,
        sans artefact str(list)."""
        detail = (
            "raised as a result of Query-invoked autoflush; "
            "consider using a session.no_autoflush block if this flush is "
            "occurring prematurely"
        )
        event = autoflush_event(f"[{json.dumps(detail)}]")
        real_exc = IntegrityError(
            "INSERT INTO user_op_role ...",
            {},
            Exception(
                'duplicate key value violates unique constraint "uq_user_op_role_user_op_role"'
            ),
            code="gkpj",
        )
        real_exc.detail = [detail]  # type: ignore[attr-defined]
        hint = {"exc_info": (type(real_exc), real_exc, real_exc.__traceback__)}

        result = _prepare_sentry_event(event, hint)

        values = result["exception"]["values"]
        assert values[1]["type"] == "IntegrityError"
        assert values[1]["value"].startswith("(raised as a result of")
        assert "duplicate key value violates unique constraint" in values[1]["value"]
