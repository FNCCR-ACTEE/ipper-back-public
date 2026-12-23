"""Schemas of the front feature flags managed from the admin UI."""

from datetime import datetime
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints

from app.models.feature_flag import FEATURE_FLAG_NAME_MAX_LENGTH
from app.schemas.base import APIModel


FEATURE_FLAG_NAME_PATTERN = rf"^[A-Za-z0-9_]{{1,{FEATURE_FLAG_NAME_MAX_LENGTH}}}$"

FeatureFlagName = Annotated[str, StringConstraints(pattern=FEATURE_FLAG_NAME_PATTERN)]
"""Flag identifier shared with the front: camelCase, ``[A-Za-z0-9_]``, 64 chars max."""


class FeatureFlagReplace(APIModel):
    """PUT payload: the whole state of a flag (its name is in the URL)."""

    is_enabled: bool = Field(
        ...,
        description="Active la feature pour tous les utilisateurs de l'environnement",
    )

    model_config = ConfigDict(json_schema_extra={"examples": [{"isEnabled": True}]})


class FeatureFlagResponse(APIModel):
    """State of one flag as stored by the backend."""

    name: FeatureFlagName = Field(..., description="Identifiant du flag (camelCase)")
    is_enabled: bool = Field(..., description="Feature active")
    updated_by_name: str | None = Field(
        default=None, description="Administrateur ayant basculé le flag en dernier"
    )
    updated_at: datetime | None = Field(default=None, description="Dernière bascule")


class FeatureFlagListResponse(APIModel):
    """Every flag known to the backend (a flag without a row is off)."""

    items: list[FeatureFlagResponse]
