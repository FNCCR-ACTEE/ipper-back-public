"""Tests for user_op_favorite schemas."""

from pydantic import ValidationError
import pytest

from app.schemas.user_op_favorite import ReplaceUserFavoritesBatch


class TestReplaceUserFavoritesBatch:
    """Tests for ReplaceUserFavoritesBatch schema."""

    def test_accepts_empty_list(self):
        """
        GIVEN a ReplaceUserFavoritesBatch schema
        WHEN instantiated with an empty op_ids list
        THEN it should be valid (allows removing all favorites)
        """
        schema = ReplaceUserFavoritesBatch(op_ids=[])
        assert schema.op_ids == []

    def test_accepts_non_empty_list(self):
        """
        GIVEN a ReplaceUserFavoritesBatch schema
        WHEN instantiated with a non-empty op_ids list
        THEN it should be valid
        """
        op_ids = ["123456789", "987654321"]
        schema = ReplaceUserFavoritesBatch(op_ids=op_ids)
        assert schema.op_ids == op_ids

    def test_op_ids_field_is_required(self):
        """
        GIVEN a ReplaceUserFavoritesBatch schema
        WHEN instantiated without the op_ids field
        THEN it should raise a ValidationError
        """
        with pytest.raises(ValidationError) as exc_info:
            ReplaceUserFavoritesBatch()

        errors = exc_info.value.errors()
        assert len(errors) == 1
        assert errors[0]["loc"] == ("opIds",)  # API uses camelCase
        assert errors[0]["type"] == "missing"
