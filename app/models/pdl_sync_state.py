import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.diagram_group import DiagramGroup


class PDLSyncState(Base):
    """Synchronization watermark for provider readings collection on a PDL.

    One row per `(pdl_id, provider)` tuple, upserted by the collection jobs.
    Tracks the last attempted/successful sync window and the last error so the
    frontend can display "last synced" information and operators can diagnose
    per-PDL failures (e.g. SGE rejection codes) without digging into logs.
    """

    __tablename__ = "pdl_sync_state"
    __table_group__ = DiagramGroup.energie

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'état de collecte (UUID).",
    )
    pdl_id = Column(
        UUID(as_uuid=True),
        ForeignKey("pdl.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="PDL collecté (pdl.id).",
    )
    provider = Column(
        String(16),
        nullable=False,
        comment=(
            "Distributeur auprès duquel les consommations sont collectées. "
            f"Valeurs : {', '.join(e.value for e in ConsentementProviderEnum)}."
        ),
    )
    last_attempt_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la dernière tentative de collecte.",
    )
    last_success_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la dernière collecte réussie.",
    )
    last_error = Column(
        Text,
        nullable=True,
        comment="Message de la dernière erreur de collecte. Technique.",
    )
    last_sge_code = Column(
        String(10),
        nullable=True,
        comment=(
            "Dernier code retour du distributeur (code SGE pour Enedis, code ADICT "
            "pour GRDF), utile au diagnostic des échecs."
        ),
    )
    last_window_debut_date = Column(
        Date,
        nullable=True,
        comment="Début de la période demandée lors de la dernière collecte.",
    )
    last_window_fin_date = Column(
        Date,
        nullable=True,
        comment="Fin de la période demandée lors de la dernière collecte.",
    )
    # Set once, when a full-history backfill succeeds for this PDL; the weekly
    # backfill sweep only targets rows where it is still NULL. Monthly sliding
    # syncs never touch it.
    backfill_completed_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure de la récupération réussie de tout l'historique "
            "disponible du PDL. NULL tant que l'historique n'a pas été récupéré."
        ),
    )
    # Drives the monthly sliding sync: a PDL known to be INDEX-fed skips the
    # ENERGIE call SGE refuses; backfill runs re-probe ENERGIE and overwrite it.
    readings_source = Column(
        String(8),
        nullable=True,
        comment=(
            "Type de mesure Enedis ayant fourni les dernières consommations : "
            "energie (énergies quotidiennes) ou index (différence d'index, "
            "compteurs C1-C4). NULL si inconnu ou hors Enedis."
        ),
    )

    pdl = relationship("PDL")

    __table_args__ = (
        UniqueConstraint(
            "pdl_id", "provider", name="uq_pdl_sync_state_pdl_id_provider"
        ),
        CheckConstraint(
            "readings_source IS NULL OR readings_source IN ('energie', 'index')",
            name="readings_source_valide",
        ),
        {
            "comment": (
                "Suivi de la collecte automatique des consommations d'un PDL "
                "auprès d'un distributeur (Enedis, GRDF) : une ligne par PDL et "
                "par distributeur, mise à jour par les tâches de collecte. "
                "Technique."
            )
        },
    )
