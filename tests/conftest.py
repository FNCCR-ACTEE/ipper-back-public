"""Root conftest for all tests - shared configuration."""

from collections.abc import Iterator
import os

import pytest


# Disable OpenTelemetry for tests to avoid connection errors to LGTM service
# Tests run on host machine while LGTM runs in Docker
os.environ["OTEL_ENABLE"] = "false"

# Disable audit for tests to avoid unnecessary DB writes and improve test speed
os.environ["AUDIT_SQL_HTTP_LOGS"] = "false"
os.environ["AUDIT_ACTIVITY_LOGS"] = "false"


@pytest.fixture(autouse=True)
def isolate_rnb_referentiel_settings() -> Iterator[None]:
    """Drop the ``lru_cache`` of ``get_rnb_referentiel_settings`` around each test.

    The cached instance lives for the whole process, while the tests override
    the referentiels configuration in different ways: some patch the
    ``RnbReferentielSettings`` class (which only takes effect while nothing is
    cached), others inject a stub on one module's getter. As soon as
    any test of the same worker makes a real call, the instance it cached —
    built from the local ``.env``, dev URL and JWT included — shadows every
    later class patch.

    Whether that happened depended on the xdist distribution, so adding or
    moving a single test could turn the suite red (that is how
    ``TestGetParcelleByReference`` started hitting the dev API, and it fails
    at random at ``HEAD``). Clearing before *and* after makes every test see
    the configuration it set up, whatever runs next to it.

    The import is local: this conftest is loaded before ``tests/unit``/
    ``tests/integration`` set the environment variables the settings read.
    """
    from app.core.settings import get_rnb_referentiel_settings

    get_rnb_referentiel_settings.cache_clear()
    yield
    get_rnb_referentiel_settings.cache_clear()


@pytest.fixture(autouse=True)
def isolate_grdf_adict_settings() -> Iterator[None]:
    """Drop the process-wide GRDF ADICT state around each test.

    Same reasoning as ``isolate_rnb_referentiel_settings``: the settings
    (``lru_cache``), the token provider built from them (``lru_cache``), the
    shared rate limiter and the mock fixtures cache would otherwise leak the
    configuration of one test into the next, depending on the xdist
    distribution. Imports are local for the same reason as above.
    """
    from app.core.settings import get_grdf_adict_settings
    from app.integrations.grdf.factory import get_token_provider
    from app.integrations.grdf.mock.mock_grdf_service import reset_fixtures_cache
    from app.integrations.grdf.ratelimit import reset_rate_limiter_for_tests

    def _reset() -> None:
        get_grdf_adict_settings.cache_clear()
        get_token_provider.cache_clear()
        reset_rate_limiter_for_tests()
        reset_fixtures_cache()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def isolate_object_storage_and_av_scanner_settings() -> Iterator[None]:
    """Drop the cached S3 and av-scanner settings around each test.

    Same reasoning as ``isolate_rnb_referentiel_settings``: a test that builds
    them from the local ``.env`` must not leak its values into the next one.
    Imports are local for the same reason as above.
    """
    from app.core.settings import get_av_scanner_settings, get_object_storage_settings

    get_object_storage_settings.cache_clear()
    get_av_scanner_settings.cache_clear()
    yield
    get_object_storage_settings.cache_clear()
    get_av_scanner_settings.cache_clear()
