"""Unit tests of ``RnbReferentielSettings`` (address sync defaults)."""

from app.core.settings import RnbReferentielSettings


class TestAddressSyncDefaults:
    def test_both_syncs_are_disabled_by_default(self):
        """GIVEN no environment override
        WHEN the settings are read
        THEN both address synchronizations are off: an environment enables
        them itself."""
        # ``_env_file=None``: a developer's local .env must not leak in here.
        settings = RnbReferentielSettings(_env_file=None)

        assert settings.ban_sync_enabled is False
        assert settings.bdnb_sync_enabled is False

    def test_the_two_syncs_run_every_day_on_their_own_hour(self):
        """GIVEN no cron override
        WHEN the settings are read
        THEN the BDNB reload runs at 02:00 UTC and the BAN merge at 03:00 UTC,
        every day: a tick the worker missed is caught the next day instead of
        the month after, and a millésime published mid-month is loaded at
        once."""
        settings = RnbReferentielSettings(_env_file=None)

        assert settings.bdnb_sync_cron == "0 2 * * *"
        assert settings.ban_sync_cron == "0 3 * * *"
