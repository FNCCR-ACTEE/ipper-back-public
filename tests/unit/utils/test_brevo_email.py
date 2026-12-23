"""Unit tests for BrevoEmailService and FakeBrevoEmailService."""

import json
import logging

import httpx
import pytest

from app.core.settings import EmailSettings
from app.utils.brevo_email import BrevoEmailService

from tests.mocks.email_mock import FakeBrevoEmailService


@pytest.fixture
def email_settings_no_override():
    return EmailSettings(
        override_email_to="",
        brevo_api_key="test-api-key",
    )


@pytest.fixture
def email_settings_with_override():
    return EmailSettings(
        override_email_to="dev@ipper.fr",
        brevo_api_key="test-api-key",
    )


@pytest.fixture
def email_settings_empty_api_key():
    return EmailSettings(
        override_email_to="",
        brevo_api_key="",
    )


# ── BrevoEmailService ──────────────────────────────────────────────────────────


def _service(settings, handler):
    """Build the service on an httpx.MockTransport recording every request."""
    requests: list[httpx.Request] = []

    def recorder(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    service = BrevoEmailService(settings, transport=httpx.MockTransport(recorder))
    return service, requests


def _created(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(201, json={"messageId": "<id@smtp-relay.brevo.com>"})


@pytest.mark.asyncio
async def test_send_template_success(email_settings_no_override):
    """GIVEN a valid API key WHEN send_template is called
    THEN it posts the template to the Brevo API and returns True."""
    service, requests = _service(email_settings_no_override, _created)
    result = await service.send_template(
        to_email="user@example.com",
        template_id=7,
        params={"prenom": "Alice"},
    )
    assert result is True
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.brevo.com/v3/smtp/email"
    assert request.headers["api-key"] == "test-api-key"
    assert json.loads(request.content) == {
        "to": [{"email": "user@example.com"}],
        "templateId": 7,
        "params": {"prenom": "Alice"},
    }


@pytest.mark.asyncio
async def test_send_template_api_error(email_settings_no_override, caplog):
    """GIVEN the Brevo API answers an error status WHEN send_template is called
    THEN it logs the status and body and returns False."""
    service, _ = _service(
        email_settings_no_override,
        lambda _r: httpx.Response(400, json={"code": "invalid_parameter"}),
    )
    with caplog.at_level(logging.ERROR):
        result = await service.send_template(
            to_email="user@example.com",
            template_id=7,
            params={"prenom": "Alice"},
        )
    assert result is False
    assert any(
        "status=400" in r.message and "invalid_parameter" in r.message
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_send_template_unexpected_exception(email_settings_no_override):
    """GIVEN a network error WHEN send_template is called THEN returns False."""

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    service, _ = _service(email_settings_no_override, fail)
    result = await service.send_template(
        to_email="user@example.com",
        template_id=7,
        params={"prenom": "Alice"},
    )
    assert result is False


@pytest.mark.asyncio
async def test_send_template_applies_override(email_settings_with_override):
    """GIVEN override_email_to is set WHEN send_template is called THEN sends to override address."""
    service, requests = _service(email_settings_with_override, _created)
    await service.send_template(
        to_email="real@user.com",
        template_id=7,
        params={"prenom": "Bob"},
    )
    assert json.loads(requests[0].content)["to"] == [{"email": "dev@ipper.fr"}]


@pytest.mark.asyncio
async def test_send_template_no_override(email_settings_no_override):
    """GIVEN override_email_to is empty WHEN send_template is called THEN sends to real address."""
    service, requests = _service(email_settings_no_override, _created)
    await service.send_template(
        to_email="real@user.com",
        template_id=7,
        params={"prenom": "Bob"},
    )
    assert json.loads(requests[0].content)["to"] == [{"email": "real@user.com"}]


def test_brevo_service_disabled_when_api_key_empty(
    email_settings_empty_api_key, caplog
):
    """GIVEN an empty brevo_api_key WHEN BrevoEmailService is instantiated
    THEN it is marked disabled and logs a warning."""
    with caplog.at_level(logging.WARNING):
        service = BrevoEmailService(email_settings_empty_api_key)

    assert service._enabled is False
    assert any("BREVO_API_KEY is empty" in record.message for record in caplog.records)


@pytest.mark.asyncio
async def test_send_template_skipped_when_service_disabled(
    email_settings_empty_api_key,
):
    """GIVEN a disabled service WHEN send_template is called
    THEN it returns False without attempting any HTTP call."""
    service, requests = _service(email_settings_empty_api_key, _created)
    result = await service.send_template(
        to_email="user@example.com",
        template_id=7,
        params={"prenom": "Alice"},
    )
    assert result is False
    assert requests == []


# ── FakeBrevoEmailService ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fake_service_captures_call():
    """GIVEN FakeBrevoEmailService WHEN send_template is called THEN call is captured."""
    fake = FakeBrevoEmailService()
    result = await fake.send_template(
        to_email="user@example.com",
        template_id=7,
        params={"prenom": "Claire"},
    )
    assert result is True
    assert len(fake.sent_templates) == 1
    assert fake.sent_templates[0] == {
        "to_email": "user@example.com",
        "template_id": 7,
        "params": {"prenom": "Claire"},
    }


@pytest.mark.asyncio
async def test_fake_service_should_fail():
    """GIVEN should_fail=True WHEN send_template is called THEN returns False and records nothing."""
    fake = FakeBrevoEmailService(should_fail=True)
    result = await fake.send_template(
        to_email="user@example.com",
        template_id=7,
        params={"prenom": "Claire"},
    )
    assert result is False
    assert fake.sent_templates == []


@pytest.mark.asyncio
async def test_fake_service_reset():
    """GIVEN sent_templates is populated WHEN reset() is called THEN list is cleared."""
    fake = FakeBrevoEmailService()
    await fake.send_template("a@b.com", 7, {"prenom": "X"})
    assert len(fake.sent_templates) == 1
    fake.reset()
    assert fake.sent_templates == []
