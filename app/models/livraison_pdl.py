"""LivraisonPDL (Delivery) model for off-network PDLs.

Tracks fuel/energy deliveries for PDLs that are not connected to a network
(propane, butane, fioul, wood, pellets, charcoal, etc.).
"""

from datetime import datetime
import uuid

from sqlalchemy import (
    UUID,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.energy_storage_unit import EnergyStorageUnitEnum


class LivraisonPDL(Base):
    """Delivery entry for off-network PDLs.

    Records fuel/energy deliveries with quantity, unit, cost, and optional
    stock information. Only applicable to PDLs with energy_class = hors_reseau.

    Attributes:
        id: Unique identifier (UUID)
        pdl_id: Reference to the parent PDL
        date_livraison: Date of delivery
        quantite_livree: Delivered quantity (must be positive)
        unit: Unit of measurement (m3, kg, kWh, L, stere)
        cout: Optional cost in euros (must be positive when provided)
        stock_avant_livraison: Optional stock level before delivery
        source: Origin of the row (only 'manuelle' for now)
        saisie_user_id: User who entered the delivery (frozen at creation)
        saisie_user_name: Denormalized display name of that user
        saisie_at: Timestamp of the manual entry
        created_at: Record creation timestamp
        updated_at: Record last update timestamp
    """

    __tablename__ = "livraison_pdl"
    __table_group__ = DiagramGroup.energie
    __table_args__ = (
        CheckConstraint(
            "quantite_livree > 0",
            name="ck_livraison_pdl_quantite_positive",
        ),
        CheckConstraint(
            "cout IS NULL OR cout > 0",
            name="ck_livraison_pdl_cout_positif",
        ),
        CheckConstraint(
            "stock_avant_livraison IS NULL OR stock_avant_livraison >= 0",
            name="ck_livraison_pdl_stock_non_negative",
        ),
        CheckConstraint(
            "source IN ('manuelle')",
            name="ck_livraison_pdl_source_valide",
        ),
        Index("ix_livraison_pdl_date_livraison", "date_livraison"),
        {
            "comment": (
                "Livraison de combustible pour un PDL hors réseau (fioul, propane, "
                "bois, granulés…) : une ligne par livraison, saisie par "
                "l'utilisateur. La conversion en kWh et l'ajustement climatique "
                "sont calculés à la lecture, jamais stockés."
            )
        },
    )

    id: uuid.UUID = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la livraison (UUID).",
    )
    pdl_id: uuid.UUID = Column(
        UUID(as_uuid=True),
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="PDL hors réseau livré (pdl.id).",
    )
    date_livraison = Column(Date, nullable=False, comment="Date de la livraison.")
    quantite_livree: float = Column(
        Float,
        nullable=False,
        comment="Quantité livrée (> 0), dans l'unité indiquée par unit.",
    )
    unit: str = Column(
        String(10),
        nullable=False,
        comment=(
            "Unité de la quantité livrée (par défaut celle du PDL). "
            f"Valeurs : {', '.join(e.value for e in EnergyStorageUnitEnum)}."
        ),
    )
    cout: float | None = Column(
        Float,
        nullable=True,
        comment="Coût de la livraison, en euros (> 0). NULL si non saisi.",
    )
    stock_avant_livraison: float | None = Column(
        Float,
        nullable=True,
        comment=(
            "Stock restant avant la livraison (≥ 0), saisie facultative, sans "
            "unité imposée. NULL si non saisi."
        ),
    )

    # Provenance: only manual entry exists for now; saisie_* is frozen at
    # creation (later edits do not overwrite the original author)
    source: str = Column(
        String(8),
        nullable=False,
        server_default="manuelle",
        comment="Origine de la ligne. Seule valeur : manuelle (saisie utilisateur).",
    )
    saisie_user_id: uuid.UUID | None = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur ayant saisi la livraison (users.id), figé à la création. "
            "NULL si l'utilisateur a été supprimé."
        ),
    )
    saisie_user_name: str | None = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'auteur de la saisie, recopié pour survivre à la suppression "
            "de l'utilisateur. Technique."
        ),
    )
    saisie_at: datetime | None = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la saisie de la livraison, figée à la création.",
    )

    # Relationships
    pdl = relationship("PDL", back_populates="livraisons")
