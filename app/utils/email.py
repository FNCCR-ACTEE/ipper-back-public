import logging

from app.core.settings import EmailSettings


logger = logging.getLogger(__name__)


def apply_email_recipient_override(to_email: str, email_settings: EmailSettings) -> str:
    """
    Applique la logique d'écrasement des destinataires selon la configuration.

    Comportement selon l'environnement:
    - Local / Production (override_email_to=""): Envoie aux vrais destinataires
    - Dev/Staging (override_email_to="dev@ipper.fr"): Redirige vers override_email_to (protection)

    Args:
        to_email: Adresse email originale du destinataire
        email_settings: Configuration email contenant override_email_to

    Returns:
        str: Adresse email finale à utiliser (peut être écrasée ou originale)
    """
    if email_settings.override_email_to:
        # Mode dev/staging : écrase avec l'email de dev pour éviter d'envoyer à de vrais users
        logger.info(
            f"[OVERRIDE_EMAIL_TO={email_settings.override_email_to}] Destinataire écrasé : {to_email} → {email_settings.override_email_to}"
        )
        return email_settings.override_email_to
    else:
        # Mode local ou production : conserve le destinataire réel
        logger.info(
            f"[OVERRIDE_EMAIL_TO vide] Envoi email à {to_email} (destinataire réel)"
        )
        return to_email
