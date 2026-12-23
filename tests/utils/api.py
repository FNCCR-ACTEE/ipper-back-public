"""Utilities for building API URLs in tests.

This module provides a centralized way to construct API URLs with version prefixes,
making it easy to update the API version across all tests.
"""

# API version used in tests
API_VERSION = "v1"


def build_api_url(endpoint: str, version: str = API_VERSION) -> str:
    """Build a versioned API URL.

    Args:
        endpoint: The endpoint path (e.g., "auth/login", "sites", "pdls")
        version: The API version to use (default: v1)

    Returns:
        The full API path with version prefix (e.g., "/api/v1/auth/login")

    Examples:
        >>> build_api_url("auth/login")
        '/api/v1/auth/login'
        >>> build_api_url("sites")
        '/api/v1/sites'
        >>> build_api_url("auth/login", version="v2")
        '/api/v2/auth/login'
    """
    # Remove leading slash if present
    endpoint = endpoint.lstrip("/")
    return f"/api/{version}/{endpoint}"
