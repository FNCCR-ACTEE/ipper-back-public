"""Construction of the S3 client from the settings."""

from app.core.settings import ObjectStorageSettings, get_object_storage_settings
from app.exceptions.object_storage import ObjectStorageNotConfiguredError
from app.integrations.object_storage.client import ObjectStorageClient


def require_connection_settings(settings: ObjectStorageSettings) -> None:
    """Raise :class:`ObjectStorageNotConfiguredError` naming the missing settings."""
    missing = [
        env_name
        for env_name, value in (
            ("S3_ENDPOINT_URL", settings.endpoint_url),
            ("S3_BUCKET", settings.bucket),
            ("S3_ACCESS_KEY", settings.access_key),
            ("S3_SECRET_KEY", settings.secret_key.get_secret_value()),
        )
        if not value
    ]
    if missing:
        raise ObjectStorageNotConfiguredError(missing)


def get_object_storage_client() -> ObjectStorageClient:
    """A new client on the configured bucket; callers use ``async with``."""
    settings = get_object_storage_settings()
    require_connection_settings(settings)
    return ObjectStorageClient(
        endpoint_url=settings.endpoint_url,
        region=settings.region,
        bucket=settings.bucket,
        access_key=settings.access_key,
        secret_key=settings.secret_key.get_secret_value(),
        timeout=settings.timeout_seconds,
    )
