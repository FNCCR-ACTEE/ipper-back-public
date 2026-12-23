"""Tests de la configuration Sentry (``app/core/sentry.py``).

Vérifie que ``setup_sentry()`` propage l'option ``debug`` du SDK
(``SENTRY_DEBUG``) et que les logs de debug du SDK ressortent sur stdout —
c'est ce qui les rend visibles dans ``docker logs``.

Contexte technique (SDK 3.x) :
- le SDK écrit ses messages internes sur le logger ``sentry_sdk.errors`` ;
- à l'``import sentry_sdk``, il s'attache son propre handler stderr brut,
  filtré par ``client.options["debug"]`` ;
- ``logging.conf`` déclare ce logger sur le handler console (stdout) :
  ``fileConfig`` remplace le handler du SDK, et ``setup_sentry()`` passe le
  logger en DEBUG quand ``SENTRY_DEBUG=true``.

Capture des logs applicatifs :
- les options SDK ``enable_logs`` et ``send_default_pii`` n'existent plus
  (``init`` lève ``Unknown option``) ;
- l'intégration logging stdlib n'est plus activée par défaut: ``setup_sentry``
  passe une ``LoggingIntegration`` explicite à ``init`` ;
- le réglage applicatif garde son nom historique ``SENTRY_ENABLE_LOGS``: sa
  valeur pilote l'option ``level`` de l'intégration (INFO, ou ``None`` pour
  ne capturer aucun log) ;
- ``event_level=ERROR`` reste nécessaire pour qu'un ``logger.error`` crée une
  issue (ce n'est plus le défaut du SDK).
"""

import json
import logging
import sys

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.transport import HttpTransportCore

from app.core.sentry import SENTRY_SDK_LOGGER, setup_sentry
from app.core.settings import SentrySettings


class TestSentryDebugSetting:
    def test_sentry_debug_defaults_to_false(self):
        """GIVEN aucune configuration
        WHEN SentrySettings est instancié
        THEN sentry_debug vaut False par défaut (pas de spam en prod)."""
        assert SentrySettings.model_fields["sentry_debug"].default is False

    def test_sentry_enable_logs_defaults_to_true(self):
        """GIVEN aucune configuration
        WHEN SentrySettings est instancié
        THEN sentry_enable_logs vaut True par défaut (les logs applicatifs
        partent vers Sentry)."""
        assert SentrySettings.model_fields["sentry_enable_logs"].default is True


class TestSetupSentryDebug:
    def test_init_is_called_with_debug_false(self, monkeypatch, sentry_env):
        """GIVEN SENTRY_DEBUG=false
        WHEN setup_sentry() est appelé
        THEN sentry_sdk.init reçoit debug=False."""
        monkeypatch.setenv("SENTRY_DEBUG", "false")
        recorded = {}
        monkeypatch.setattr(
            sentry_sdk, "init", lambda **kwargs: recorded.update(kwargs)
        )

        setup_sentry()

        assert recorded["debug"] is False

    def test_init_is_called_with_debug_true(self, monkeypatch, sentry_env):
        """GIVEN SENTRY_DEBUG=true
        WHEN setup_sentry() est appelé
        THEN sentry_sdk.init reçoit debug=True."""
        monkeypatch.setenv("SENTRY_DEBUG", "true")
        recorded = {}
        monkeypatch.setattr(
            sentry_sdk, "init", lambda **kwargs: recorded.update(kwargs)
        )

        setup_sentry()

        assert recorded["debug"] is True

    def test_sdk_logger_level_is_debug_before_init(self, monkeypatch, sentry_env):
        """GIVEN SENTRY_DEBUG=true
        WHEN setup_sentry() est appelé
        THEN le logger du SDK est déjà en DEBUG (messages émis pendant
        l'initialisation du SDK eux aussi capturés)."""
        monkeypatch.setenv("SENTRY_DEBUG", "true")
        init_calls = []
        monkeypatch.setattr(
            sentry_sdk,
            "init",
            lambda **kwargs: init_calls.append(
                logging.getLogger(SENTRY_SDK_LOGGER).getEffectiveLevel()
            ),
        )

        setup_sentry()

        assert init_calls == [logging.DEBUG]
        assert logging.getLogger(SENTRY_SDK_LOGGER).getEffectiveLevel() == logging.DEBUG

    def test_sdk_logger_level_stays_info_when_debug_disabled(
        self, monkeypatch, sentry_env
    ):
        """GIVEN SENTRY_DEBUG=false
        WHEN setup_sentry() est appelé
        THEN le logger du SDK reste au niveau par défaut (pas de bruit)."""
        monkeypatch.setenv("SENTRY_DEBUG", "false")

        setup_sentry()

        assert logging.getLogger(SENTRY_SDK_LOGGER).getEffectiveLevel() != (
            logging.DEBUG
        )


class TestSentryTestsStayOffline:
    def test_setup_sentry_never_builds_a_network_transport(self, sentry_env):
        """GIVEN the test DSN of the Sentry fixtures
        WHEN setup_sentry() runs for real
        THEN the client holds the in-memory transport: an HTTP transport would
        keep sending envelopes from its worker thread after the test, and its
        urllib3 retries would land in the caplog of unrelated tests."""
        setup_sentry()

        transport = sentry_sdk.get_client().transport
        assert transport is not None
        assert not isinstance(transport, HttpTransportCore)


class TestSetupSentryLogsCapture:
    """``setup_sentry()`` pilote la capture des logs par les options de la
    ``LoggingIntegration`` passée à ``init`` (SDK 3.x)."""

    def test_init_receives_logging_integration_and_no_enable_logs(
        self, monkeypatch, sentry_env
    ):
        """GIVEN SENTRY_ENABLE_LOGS=true
        WHEN setup_sentry() est appelé
        THEN init reçoit une seule LoggingIntegration et le filtrage des
        variables de frames, sans les options retirées du SDK. Les niveaux de
        l'intégration sont vérifiés par le comportement (TestSentryLogsCapture
        ici, TestSentryCaptureErrorLogs dans test_sentry_capture.py)."""
        monkeypatch.setenv("SENTRY_ENABLE_LOGS", "true")
        recorded = {}
        monkeypatch.setattr(
            sentry_sdk, "init", lambda **kwargs: recorded.update(kwargs)
        )

        setup_sentry()

        # Options retirées du SDK 3.x: init lèverait "Unknown option".
        assert "enable_logs" not in recorded
        assert "send_default_pii" not in recorded
        logging_integrations = [
            i for i in recorded["integrations"] if isinstance(i, LoggingIntegration)
        ]
        assert len(logging_integrations) == 1
        # Sans ce mode, les locales des frames partent en clair (SDK 3.x).
        assert recorded["data_collection"] == {
            "stack_frame_variables": {"mode": "denylist"}
        }


class TestSentryLogsCapture:
    """Capture réelle des logs applicatifs vers Sentry (auto-collect).

    Une régression ici est silencieuse: si l'intégration n'était plus passée
    à ``init`` (elle n'est plus activée par défaut en SDK 3.x), les logs
    applicatifs cesseraient d'arriver dans Sentry sans aucune erreur.
    Ces tests vérifient le comportement de bout en bout avec un vrai init.
    """

    def _emit_info_log_and_flush(self, message):
        """Émet un log INFO puis vide le buffer de logs du client Sentry."""
        logger = logging.getLogger("app.core.test_logs_capture")
        previous_level = logger.level
        logger.setLevel(logging.INFO)
        try:
            logger.info(message)
        finally:
            logger.setLevel(previous_level)
        # Les logs sont batchés (flush toutes les 5 s ou 100 items): on vide
        # le buffer explicitement pour un test déterministe.
        sentry_sdk.get_client().log_batcher.flush()

    def test_info_log_is_captured_as_sentry_log(self, sentry_env):
        """GIVEN SENTRY_ENABLE_LOGS=true (défaut de production)
        WHEN un log applicatif >= INFO est émis
        THEN il part vers Sentry comme item d'envelope de type 'log'."""
        setup_sentry()
        self._emit_info_log_and_flush("log applicatif vers sentry")

        assert any(
            "log applicatif vers sentry" in json.dumps(item) for item in sentry_env.logs
        ), "les logs applicatifs doivent être capturés vers Sentry"

    def test_info_log_is_not_captured_when_disabled(self, monkeypatch, sentry_env):
        """GIVEN SENTRY_ENABLE_LOGS=false
        WHEN un log applicatif >= INFO est émis
        THEN rien ne part vers Sentry (pas d'auto-collect)."""
        monkeypatch.setenv("SENTRY_ENABLE_LOGS", "false")

        setup_sentry()
        self._emit_info_log_and_flush("log qui ne doit pas partir")

        assert sentry_env.logs == []


class TestSentryDebugLogsVisibility:
    def test_debug_logs_are_routed_to_stdout_like_docker_output(
        self, monkeypatch, sentry_env, capfd
    ):
        """GIVEN SENTRY_DEBUG=true avec logging.conf chargé (comme en docker)
        WHEN le logger du SDK émet un message de debug
        THEN il sort sur stdout (visible dans docker logs), une seule fois,
        sans le handler stderr brut du SDK."""
        from app.core.logging_config import setup_logging

        monkeypatch.setenv("SENTRY_DEBUG", "true")
        setup_logging()  # charge app/config/logging.conf comme dans le conteneur
        setup_sentry()

        sdk_logger = logging.getLogger(SENTRY_SDK_LOGGER)

        # Le handler stderr brut ajouté par le SDK à l'import doit avoir été
        # remplacé par le handler console (stdout) de logging.conf.
        stderr_handlers = [
            h
            for h in sdk_logger.handlers
            if isinstance(h, logging.StreamHandler) and h.stream is sys.stderr
        ]
        assert stderr_handlers == [], (
            "le handler stderr du SDK doit être remplacé par le handler console"
        )

        sdk_logger.debug("SENTRY_DEBUG_MARKER_visible_dans_docker_logs")

        captured = capfd.readouterr()
        assert "SENTRY_DEBUG_MARKER_visible_dans_docker_logs" in captured.out
        # Pas de doublon sur stderr (le handler du SDK a été retiré)
        assert "SENTRY_DEBUG_MARKER_visible_dans_docker_logs" not in captured.err
        # Un seul handler émet → une seule occurrence dans la sortie
        assert captured.out.count("SENTRY_DEBUG_MARKER_visible_dans_docker_logs") == 1

    def test_debug_logs_are_silent_without_debug_option(self, monkeypatch, sentry_env):
        """GIVEN SENTRY_DEBUG absent (défaut) et logging.conf chargé
        WHEN le logger du SDK émet un message DEBUG
        THEN rien n'est émis (le logger reste au niveau INFO)."""
        from app.core.logging_config import setup_logging

        monkeypatch.delenv("SENTRY_DEBUG", raising=False)
        setup_logging()
        setup_sentry()

        sdk_logger = logging.getLogger(SENTRY_SDK_LOGGER)
        assert sdk_logger.getEffectiveLevel() == logging.INFO
        assert not sdk_logger.isEnabledFor(logging.DEBUG)
