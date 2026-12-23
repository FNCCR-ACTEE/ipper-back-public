"""Schemas for session management and request metadata."""

from dataclasses import dataclass


@dataclass
class RequestMetadata:
    """Request metadata extracted from HTTP headers for session tracking."""

    ip: str | None
    user_agent: str
    browser: str
    os: str
    device: str
