"""Brevo Transactional Email service for template-based email sending.

Calls the Brevo REST API directly with httpx: the official brevo-python SDK is
published without a licence, which rules it out of an open-source codebase.
API reference: https://developers.brevo.com/reference/sendtransacemail
"""

from functools import lru_cache
import logging
from typing import Any

import httpx

from app.core.settings import EmailSettings, get_email_settings
from app.utils.email import apply_email_recipient_override


logger = logging.getLogger(__name__)

BREVO_API_URL = "https://api.brevo.com/v3"
BREVO_TIMEOUT_SECONDS = 60.0


class BrevoEmailService:
    def __init__(
        self,
        email_settings: EmailSettings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.email_settings = email_settings
        self._transport = transport
        self._enabled = bool(email_settings.brevo_api_key)
        if not self._enabled:
            logger.warning(
                "BrevoEmailService disabled: BREVO_API_KEY is empty. "
                "Transactional emails will be skipped."
            )

    async def send_template(
        self,
        to_email: str,
        template_id: int,
        params: dict[str, Any],
    ) -> bool:
        final_to_email = apply_email_recipient_override(to_email, self.email_settings)
        if not self._enabled:
            logger.info(
                f"Skipping Brevo template {template_id} to {final_to_email}: "
                "service disabled (empty BREVO_API_KEY)."
            )
            return False
        try:
            # One client per send: the service is a process-wide singleton and
            # the worker runs tasks on more than one event loop.
            async with httpx.AsyncClient(
                base_url=BREVO_API_URL,
                headers={"api-key": self.email_settings.brevo_api_key},
                timeout=BREVO_TIMEOUT_SECONDS,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    "/smtp/email",
                    json={
                        "to": [{"email": final_to_email}],
                        "templateId": template_id,
                        "params": params,
                    },
                )
                response.raise_for_status()
            logger.info(f"Brevo template {template_id} sent to {final_to_email}")
            return True
        except httpx.HTTPStatusError as e:
            logger.error(
                f"Brevo API error sending template {template_id} to {final_to_email}: "
                f"status={e.response.status_code} body={e.response.text}"
            )
            return False
        except Exception:
            logger.exception(
                f"Unexpected error sending Brevo template {template_id} to {final_to_email}"
            )
            return False


@lru_cache
def get_brevo_email_service() -> BrevoEmailService:
    return BrevoEmailService(get_email_settings())
