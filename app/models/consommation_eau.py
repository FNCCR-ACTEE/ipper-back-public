"""ConsommationEau model: the annual consumption of a water meter.

Water is measured once a year, in m³, never month by month: one row per
(PDL, calendar year), holding a single volume.
"""

from datetime import datetime
import uuid

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class ConsommationEau(Base):
    """Volume consumed by a water meter over one calendar year.

    Only applicable to PDLs of the ``eau`` energy class. A year is either
    absent from the table or holds a volume, so a missing year means "not
    entered yet" and never a zero consumption.

    Attributes:
        id: Unique identifier (UUID)
        pdl_id: Reference to the parent water meter
        annee: Calendar year of the volume (>= 2020)
        volume: Volume in m³ (>= 0, rounded to 2 decimals)
        saisie_user_id: User who entered or last corrected the volume
        saisie_user_name: Denormalized name of that user (survives deletion)
        saisie_at: Timestamp of the entry or of the last correction
        created_at: Record creation timestamp
        updated_at: Record last update timestamp
    """

    __tablename__ = "consommation_eau"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint("volume >= 0", name="volume_positif"),
        CheckConstraint("annee >= 2020", name="annee_min"),
        UniqueConstraint(
            "pdl_id",
            "annee",
            name="uq_consommation_eau_pdl_id_annee",
        ),
        {
            "comment": (
                "Consommation annuelle d'un compteur d'eau (pdl de energy_class = "
                "eau), en m³ : une ligne par compteur et par année civile, saisie "
                "par l'utilisateur. Une année absente signifie non saisie, jamais "
                "une consommation nulle."
            )
        },
    )

    id: uuid.UUID = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la ligne de consommation d'eau (UUID).",
    )
    pdl_id: uuid.UUID = Column(
        UUID(as_uuid=True),
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Compteur d'eau concerné (pdl.id).",
    )
    annee: int = Column(
        Integer, nullable=False, comment="Année civile de la consommation (≥ 2020)."
    )
    volume: float = Column(
        Float,
        nullable=False,
        comment="Volume d'eau consommé sur l'année, en m³ (arrondi à 2 décimales).",
    )
    # Denormalized author/date of the entry or of the last correction, so the
    # history never needs to read the audit log
    saisie_user_id: uuid.UUID | None = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur ayant saisi ou corrigé en dernier le volume (users.id). "
            "NULL si l'utilisateur a été supprimé."
        ),
    )
    saisie_user_name: str | None = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'auteur de la dernière saisie, recopié pour survivre à la "
            "suppression de l'utilisateur. Technique."
        ),
    )
    saisie_at: datetime | None = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la saisie ou de la dernière correction du volume.",
    )

    # Relationships
    pdl = relationship("PDL", back_populates="consommations_eau")
