"""Front feature flags managed from the admin UI.

One row per flag *state*: the catalog of flags (names, labels, what they
switch) lives in the front (``FeatureFlag`` union), the backend only stores
whether a flag is on and who switched it last. A flag with no row is off.

Names are the camelCase identifiers used by the front
(e.g. ``siteTableInlineEdit``), restricted to ``[A-Za-z0-9_]``.
"""

from sqlalchemy import Boolean, CheckConstraint, Column, String, Text, false

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


FEATURE_FLAG_NAME_MAX_LENGTH = 64


class FeatureFlag(Base):
    """State of one front feature flag.

    Attributes:
        name: identifier shared with the front (``FeatureFlag`` union)
        is_enabled: whether the feature is on for every user of this environment
        updated_by_name: denormalized name of the admin who last switched it
    """

    __tablename__ = "feature_flag"
    __table_group__ = DiagramGroup.referentiel
    __table_args__ = (
        CheckConstraint(
            "name ~ '^[A-Za-z0-9_]{1,64}$'",
            name="name_format",
        ),
        {
            "comment": (
                "État des feature flags du front, basculés depuis l'interface "
                "d'administration : une ligne par flag modifié au moins une "
                "fois. Le catalogue des flags vit dans le front ; un flag sans "
                "ligne est désactivé."
            )
        },
    )

    name = Column(
        String(FEATURE_FLAG_NAME_MAX_LENGTH),
        primary_key=True,
        comment="Identifiant du flag, partagé avec le front (camelCase)",
    )
    is_enabled = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
        comment="Feature active pour tous les utilisateurs de l'environnement",
    )
    updated_by_name = Column(
        Text,
        nullable=True,
        comment="Nom de l'administrateur ayant basculé le flag en dernier",
    )

    def __repr__(self):
        return f"<FeatureFlag(name={self.name}, is_enabled={self.is_enabled})>"
