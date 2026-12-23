"""Unit tests for the feature flag service."""

from unittest.mock import AsyncMock, MagicMock

from app.models.feature_flag import FeatureFlag
import app.services.feature_flag as feature_flag_service


def _db_returning_scalars(values):
    """AsyncMock session whose execute() returns the given scalars."""
    db = AsyncMock()
    result = MagicMock()
    result.scalars.return_value.all.return_value = values
    db.execute.return_value = result
    return db


class TestGetFeatureFlags:
    async def test_returns_every_stored_flag(self):
        """GIVEN two stored flags
        WHEN get_feature_flags is called
        THEN both rows are returned as a list."""
        flags = [
            FeatureFlag(name="a", is_enabled=True),
            FeatureFlag(name="b", is_enabled=False),
        ]
        db = _db_returning_scalars(flags)

        result = await feature_flag_service.get_feature_flags(db)

        assert result == flags
        db.execute.assert_awaited_once()


class TestGetEnabledFeatureFlagNames:
    async def test_returns_names_only(self):
        """GIVEN the query yields the enabled names
        WHEN get_enabled_feature_flag_names is called
        THEN a plain list of names is returned."""
        db = _db_returning_scalars(["siteTableInlineEdit"])

        result = await feature_flag_service.get_enabled_feature_flag_names(db)

        assert result == ["siteTableInlineEdit"]


class TestUpdateFeatureFlag:
    async def test_creates_the_row_on_first_switch(self):
        """GIVEN a flag with no row yet
        WHEN update_feature_flag switches it on
        THEN a new row is added, enabled, attributed and flushed."""
        db = AsyncMock()
        db.get.return_value = None

        flag = await feature_flag_service.update_feature_flag(
            db, "siteTableInlineEdit", is_enabled=True, updated_by_name="Admin User"
        )

        db.add.assert_called_once()
        db.flush.assert_awaited_once()
        assert flag.name == "siteTableInlineEdit"
        assert flag.is_enabled is True
        assert flag.updated_by_name == "Admin User"

    async def test_updates_the_existing_row(self):
        """GIVEN a flag already stored as enabled
        WHEN update_feature_flag switches it off
        THEN the same row is updated, nothing is added."""
        existing = FeatureFlag(
            name="siteTableInlineEdit", is_enabled=True, updated_by_name="Someone"
        )
        db = AsyncMock()
        db.get.return_value = existing

        flag = await feature_flag_service.update_feature_flag(
            db, "siteTableInlineEdit", is_enabled=False, updated_by_name="Admin User"
        )

        db.add.assert_not_called()
        db.flush.assert_awaited_once()
        assert flag is existing
        assert flag.is_enabled is False
        assert flag.updated_by_name == "Admin User"


class TestDeleteFeatureFlag:
    async def test_deletes_the_existing_row(self):
        """GIVEN a stored flag
        WHEN delete_feature_flag is called
        THEN the row is deleted, flushed, and True is returned."""
        existing = FeatureFlag(name="oldFlag", is_enabled=True)
        db = AsyncMock()
        db.get.return_value = existing

        deleted = await feature_flag_service.delete_feature_flag(db, "oldFlag")

        assert deleted is True
        db.delete.assert_awaited_once_with(existing)
        db.flush.assert_awaited_once()

    async def test_returns_false_for_an_unknown_flag(self):
        """GIVEN no row for the flag
        WHEN delete_feature_flag is called
        THEN nothing is deleted and False is returned."""
        db = AsyncMock()
        db.get.return_value = None

        deleted = await feature_flag_service.delete_feature_flag(db, "oldFlag")

        assert deleted is False
        db.delete.assert_not_called()
