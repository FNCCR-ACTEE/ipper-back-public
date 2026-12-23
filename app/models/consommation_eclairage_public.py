"""Public lighting consumption model.

Stores public lighting consumption data for organizations.

Design rationale:
- One row per (op_id, year) with unique constraint
- All fields NOT NULL DEFAULT 0 to ensure data availability for charts
- Simple model with two main fields: nombre_points_lumineux and donnee_points_lumineux
"""

import uuid

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    desc,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class ConsommationEclairagePublic(Base):
    """Public lighting consumption model.

    Stores consumption data for public lighting systems.
    All fields have default values (0) to ensure data availability for charts.

    Structure: 1 row per (op_id, year) with:
    - nombre_points_lumineux: Number of lighting points (integer)
    - donnee_points_lumineux: Data for all lighting points (float, truncated to 2 decimals)
    """

    __tablename__ = "consommation_eclairage_public"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        UniqueConstraint(
            "op_id",
            "annee",
            name="uq_consommation_eclairage_public_op_annee",
        ),
        CheckConstraint(
            "annee >= 2021",
            name="ck_consommation_eclairage_public_annee_min",
        ),
        # Positive values
        CheckConstraint(
            "nombre_points_lumineux >= 0",
            name="ck_consommation_eclairage_public_nombre_points_lumineux_positive",
        ),
        CheckConstraint(
            "donnee_points_lumineux >= 0",
            name="ck_consommation_eclairage_public_donnee_points_lumineux_positive",
        ),
        Index(
            "ix_consommation_eclairage_public_op_id_annee",
            "op_id",
            "annee",
        ),
        Index("ix_consommation_eclairage_public_created_at", desc("created_at")),
        {
            "comment": (
                "Consommation annuelle d'éclairage public d'un organisme public : "
                "une ligne par organisme et par année (≥ 2021), saisie par "
                "l'utilisateur. Les valeurs non saisies valent 0."
            )
        },
    )

    # Identification
    id: uuid.UUID = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la ligne annuelle (UUID).",
    )
    op_id: str = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme public (organisme_public.id).",
    )
    annee: int = Column(
        Integer, nullable=False, comment="Année de la consommation (≥ 2021)."
    )

    # Lighting data
    nombre_points_lumineux: int = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de points lumineux du parc d'éclairage public sur l'année.",
    )
    donnee_points_lumineux: float = Column(
        Numeric(precision=15, scale=2),
        nullable=False,
        server_default="0",
        comment=(
            "Consommation annuelle de l'ensemble des points lumineux, en kWh "
            "(2 décimales)."
        ),
    )

    # Relationship
    op = relationship(
        "OrganismePublic", back_populates="consommations_eclairage_public"
    )
