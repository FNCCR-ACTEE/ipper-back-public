"""
Mock objects pour les tests du service email.
"""

from app.core.settings import EmailSettings
from app.utils.email import apply_email_recipient_override


class FakeBrevoEmailService:
    """Captures send_template() calls without hitting the Brevo API."""

    def __init__(
        self,
        should_fail: bool = False,
        email_settings: EmailSettings | None = None,
    ):
        self.should_fail = should_fail
        self.email_settings = email_settings
        self.sent_templates: list[dict] = []

    async def send_template(
        self,
        to_email: str,
        template_id: int,
        params: dict,
    ) -> bool:
        if self.should_fail:
            return False

        final_to_email = (
            apply_email_recipient_override(to_email, self.email_settings)
            if self.email_settings
            else to_email
        )
        self.sent_templates.append(
            {"to_email": final_to_email, "template_id": template_id, "params": params}
        )
        return True

    def reset(self) -> None:
        """Réinitialise la liste des templates envoyés."""
        self.sent_templates = []
