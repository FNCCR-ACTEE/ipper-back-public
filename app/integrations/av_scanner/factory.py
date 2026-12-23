"""Construction of the av-scanner client from the settings."""

from app.core.settings import AvScannerSettings, get_av_scanner_settings
from app.exceptions.av_scanner import AvScannerNotConfiguredError
from app.integrations.av_scanner.client import AvScannerClient


def require_connection_settings(settings: AvScannerSettings) -> None:
    """Raise :class:`AvScannerNotConfiguredError` naming the missing settings."""
    missing = [
        env_name
        for env_name, value in (
            ("AV_SCANNER_URL", settings.url),
            ("AV_SCANNER_APPLICATION", settings.application),
        )
        if not value
    ]
    if missing:
        raise AvScannerNotConfiguredError(missing)


def get_av_scanner_client() -> AvScannerClient:
    """A new client (one pooled connection set); callers use ``async with``."""
    settings = get_av_scanner_settings()
    require_connection_settings(settings)
    return AvScannerClient(
        base_url=settings.url,
        application=settings.application,
        timeout=settings.timeout_seconds,
    )
