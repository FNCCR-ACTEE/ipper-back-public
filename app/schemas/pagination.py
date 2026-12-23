"""Pagination schemas for API requests and responses."""

from typing import Generic, TypeVar

from app.schemas.base import APIModel


T = TypeVar("T")


class ListResponse(APIModel, Generic[T]):
    """Response schema for non-paginated list endpoints."""

    items: list[T]
    total: int


class PaginatedResponse(APIModel, Generic[T]):
    """Response schema for paginated list endpoints."""

    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int
