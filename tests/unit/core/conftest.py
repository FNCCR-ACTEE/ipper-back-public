"""Shared Sentry fixtures: the real ``setup_sentry()`` with no network.

``setup_sentry()`` is run for real by these tests, with a DSN. Left alone, the
SDK builds an HTTP transport whose worker thread keeps sending envelopes after
the test is over; its urllib3 retries (WARNING) then land in the caplog of
whichever test runs next on the same xdist worker. The transport is therefore
replaced at the factory, before ``init`` builds anything, and the client is
closed on teardown so that no SDK thread outlives the test.
"""

from collections.abc import Iterator
import logging

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from app.core.sentry import SENTRY_SDK_LOGGER


SENTRY_TEST_DSN = "https://public@sentry.example.com/1"


class RecordingTransport(Transport):
    """In-memory transport recording the error events and the Sentry logs."""

    def __init__(self):
        super().__init__()
        self.events = []
        self.logs = []

    def capture_envelope(self, envelope):
        # SDK 3.x: everything travels in envelopes; errors are the items of
        # type "event", application logs the items of type "log".
        for item in envelope.items:
            item_type = item.headers.get("type")
            if item_type == "event":
                self.events.append(item.payload.json)
            elif item_type == "log":
                self.logs.append(item.payload.json)

    def is_healthy(self):
        return True


@pytest.fixture
def sentry_transport(monkeypatch) -> Iterator[RecordingTransport]:
    """Make every ``sentry_sdk.init`` of the test use an in-memory transport."""
    recorder = RecordingTransport()
    monkeypatch.setattr(
        "sentry_sdk.client.make_transport",
        # Like the SDK: no transport without a DSN.
        lambda options: recorder if options["dsn"] else None,
    )

    yield recorder

    # Stop the batcher and flusher threads of the client, then put the no-op
    # client back so that the next tests are not captured.
    sentry_sdk.get_client().close()
    sentry_sdk.init(dsn=None)
    # Default level of the SDK logger (INFO through logging.conf).
    logging.getLogger(SENTRY_SDK_LOGGER).setLevel(logging.INFO)


@pytest.fixture
def sentry_env(monkeypatch, sentry_transport) -> RecordingTransport:
    """Minimal Sentry configuration, as in production, without network."""
    monkeypatch.setenv("SENTRY_DSN", SENTRY_TEST_DSN)
    monkeypatch.setenv("SENTRY_ENABLE_LOGS", "true")
    monkeypatch.setenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    monkeypatch.setenv("SENTRY_PROFILES_SAMPLE_RATE", "1.0")
    return sentry_transport
