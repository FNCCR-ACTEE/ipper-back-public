"""
Tests for database utility functions.

These tests cover the database utility functions that previously had low test coverage.
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.db.database_util import (
    async_insert_and_commit,
    async_insert_into_db_flush,
    insert_into_db_commit,
    insert_into_db_flush,
)


class TestAsyncInsertAndCommit:
    """Test suite for async_insert_and_commit function."""

    @pytest.mark.asyncio
    async def test_async_insert_and_commit_success(self):
        """Test successful async insert and commit operation."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)
        mock_obj = MagicMock()
        mock_obj.id = uuid4()
        mock_obj.name = "test_object"

        # Act
        result = await async_insert_and_commit(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.commit.assert_awaited_once()
        mock_db.refresh.assert_awaited_once_with(mock_obj)
        assert result == mock_obj

    @pytest.mark.asyncio
    async def test_async_insert_and_commit_with_complex_object(self):
        """Test async insert and commit with a more complex object."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)

        class MockModel:
            def __init__(self):
                self.id = uuid4()
                self.name = "Complex Object"
                self.created_at = None
                self.updated_at = None

        mock_obj = MockModel()

        # Act
        result = await async_insert_and_commit(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.commit.assert_awaited_once()
        mock_db.refresh.assert_awaited_once_with(mock_obj)
        assert result.id == mock_obj.id
        assert result.name == mock_obj.name

    @pytest.mark.asyncio
    async def test_async_insert_and_commit_db_error(self):
        """Test async insert and commit with database error."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)
        mock_obj = MagicMock()
        mock_db.commit.side_effect = Exception("Database connection error")

        # Act & Assert
        with pytest.raises(Exception, match="Database connection error"):
            await async_insert_and_commit(mock_db, mock_obj)

        # Verify that add was called before the error occurred
        mock_db.add.assert_called_once_with(mock_obj)


class TestAsyncInsertIntoDbFlush:
    """Test suite for async_insert_into_db_flush function."""

    @pytest.mark.asyncio
    async def test_async_insert_into_db_flush_success(self):
        """Test successful async insert with flush operation."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)
        mock_obj = MagicMock()
        mock_obj.id = uuid4()
        mock_obj.data = "test_data"

        # Act
        result = await async_insert_into_db_flush(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.flush.assert_awaited_once()
        mock_db.refresh.assert_awaited_once_with(mock_obj)
        assert result == mock_obj

    @pytest.mark.asyncio
    async def test_async_insert_into_db_flush_multiple_objects(self):
        """Test async flush insert with multiple sequential calls."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)

        objects = []
        for i in range(3):
            obj = MagicMock()
            obj.id = uuid4()
            obj.name = f"object_{i}"
            objects.append(obj)

        # Act
        results = []
        for obj in objects:
            result = await async_insert_into_db_flush(mock_db, obj)
            results.append(result)

        # Assert
        assert len(results) == 3
        assert mock_db.add.call_count == 3
        assert mock_db.flush.await_count == 3
        assert mock_db.refresh.await_count == 3

        for i, result in enumerate(results):
            assert result == objects[i]

    @pytest.mark.asyncio
    async def test_async_insert_into_db_flush_error_on_flush(self):
        """Test async flush insert with error on flush operation."""
        # Arrange
        mock_db = AsyncMock(spec=AsyncSession)
        mock_obj = MagicMock()
        mock_db.flush.side_effect = Exception("Flush operation failed")

        # Act & Assert
        with pytest.raises(Exception, match="Flush operation failed"):
            await async_insert_into_db_flush(mock_db, mock_obj)

        # Verify that add was called before the error occurred
        mock_db.add.assert_called_once_with(mock_obj)


class TestInsertIntoDbCommit:
    """Test suite for insert_into_db_commit function (synchronous)."""

    def test_insert_into_db_commit_success(self):
        """Test successful synchronous insert and commit operation."""
        # Arrange
        mock_db = MagicMock(spec=Session)
        mock_obj = MagicMock()
        mock_obj.id = uuid4()
        mock_obj.name = "sync_test_object"

        # Act
        result = insert_into_db_commit(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.commit.assert_called_once()
        mock_db.refresh.assert_called_once_with(mock_obj)
        assert result == mock_obj

    def test_insert_into_db_commit_with_rollback_scenario(self):
        """Test sync insert with potential rollback scenario."""
        # Arrange
        mock_db = MagicMock(spec=Session)
        mock_obj = MagicMock()
        mock_obj.id = uuid4()

        # Simulate a commit error (this would typically trigger rollback in real usage)
        mock_db.commit.side_effect = Exception("Constraint violation")

        # Act & Assert
        with pytest.raises(Exception, match="Constraint violation"):
            insert_into_db_commit(mock_db, mock_obj)

        mock_db.add.assert_called_once_with(mock_obj)

    def test_insert_into_db_commit_with_complex_model(self):
        """Test sync insert with a complex model object."""
        # Arrange
        mock_db = MagicMock(spec=Session)

        class MockComplexModel:
            def __init__(self):
                self.id = uuid4()
                self.name = "Complex Model"
                self.attributes = {"key": "value", "number": 42}
                self.relationships = []

        mock_obj = MockComplexModel()

        # Act
        result = insert_into_db_commit(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.commit.assert_called_once()
        mock_db.refresh.assert_called_once_with(mock_obj)
        assert result.id == mock_obj.id
        assert result.attributes == mock_obj.attributes


class TestInsertIntoDbFlush:
    """Test suite for insert_into_db_flush function (synchronous)."""

    def test_insert_into_db_flush_success(self):
        """Test successful synchronous insert with flush operation."""
        # Arrange
        mock_db = MagicMock(spec=Session)
        mock_obj = MagicMock()
        mock_obj.id = uuid4()
        mock_obj.data = "sync_flush_data"

        # Act
        result = insert_into_db_flush(mock_db, mock_obj)

        # Assert
        mock_db.add.assert_called_once_with(mock_obj)
        mock_db.flush.assert_called_once()
        mock_db.refresh.assert_called_once_with(mock_obj)
        assert result == mock_obj

    def test_insert_into_db_flush_batch_operations(self):
        """Test sync flush insert for batch operations."""
        # Arrange
        mock_db = MagicMock(spec=Session)

        batch_objects = []
        for i in range(5):
            obj = MagicMock()
            obj.id = uuid4()
            obj.batch_index = i
            batch_objects.append(obj)

        # Act
        results = []
        for obj in batch_objects:
            result = insert_into_db_flush(mock_db, obj)
            results.append(result)

        # Assert
        assert len(results) == 5
        assert mock_db.add.call_count == 5
        assert mock_db.flush.call_count == 5
        assert mock_db.refresh.call_count == 5

        for i, result in enumerate(results):
            assert result == batch_objects[i]
            assert result.batch_index == i

    def test_insert_into_db_flush_error_handling(self):
        """Test sync flush insert with error handling."""
        # Arrange
        mock_db = MagicMock(spec=Session)
        mock_obj = MagicMock()
        mock_db.flush.side_effect = Exception("Flush failed in sync mode")

        # Act & Assert
        with pytest.raises(Exception, match="Flush failed in sync mode"):
            insert_into_db_flush(mock_db, mock_obj)

        mock_db.add.assert_called_once_with(mock_obj)


class TestDatabaseUtilsIntegration:
    """Integration tests for database utilities working together."""

    @pytest.mark.asyncio
    async def test_async_vs_sync_behavior_consistency(self):
        """Test that async and sync utilities behave consistently."""
        # Arrange
        mock_async_db = AsyncMock(spec=AsyncSession)
        mock_sync_db = MagicMock(spec=Session)

        async_obj = MagicMock()
        async_obj.id = uuid4()
        async_obj.name = "async_object"

        sync_obj = MagicMock()
        sync_obj.id = uuid4()
        sync_obj.name = "sync_object"

        # Act
        async_result = await async_insert_and_commit(mock_async_db, async_obj)
        sync_result = insert_into_db_commit(mock_sync_db, sync_obj)

        # Assert - Both should follow the same pattern: add, commit/flush, refresh
        mock_async_db.add.assert_called_once_with(async_obj)
        mock_async_db.commit.assert_awaited_once()
        mock_async_db.refresh.assert_awaited_once_with(async_obj)

        mock_sync_db.add.assert_called_once_with(sync_obj)
        mock_sync_db.commit.assert_called_once()
        mock_sync_db.refresh.assert_called_once_with(sync_obj)

        assert async_result == async_obj
        assert sync_result == sync_obj

    def test_type_hints_and_generics(self):
        """Test that the generic type hint T works correctly."""
        # Arrange
        mock_db = MagicMock(spec=Session)

        class SpecificModel:
            def __init__(self, value: str):
                self.id = uuid4()
                self.value = value

        specific_obj = SpecificModel("test_value")

        # Act
        result = insert_into_db_commit(mock_db, specific_obj)

        # Assert
        assert isinstance(result, SpecificModel)
        assert result.value == "test_value"
        mock_db.add.assert_called_once_with(specific_obj)
        mock_db.commit.assert_called_once()
        mock_db.refresh.assert_called_once_with(specific_obj)
