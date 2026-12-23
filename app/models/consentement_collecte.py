import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.diagram_group import DiagramGroup


class ConsentementCollecte(Base):
    """Consent granted by a user on behalf of an organisme public to collect
    energy consumption data from an external provider (Enedis for electricity,
    GRDF for natural gas).

    At most one row may be `active` per `(op_id, provider)` tuple at a time
    (partial unique index). A revoked or expired row is kept as audit
    history; a new active consent may be granted afterwards.
    """

    __tablename__ = "consentement_collecte"
    __table_group__ = DiagramGroup.organisation

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique du consentement (UUID).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme qui donne son consentement (organisme_public).",
    )
    provider = Column(
        String(16),
        nullable=False,
        index=True,
        comment=(
            "Distributeur auprès duquel les consommations sont collectées. "
            f"Valeurs : {', '.join(e.value for e in ConsentementProviderEnum)}."
        ),
    )
    status = Column(
        String,
        nullable=False,
        server_default=ConsentementCollecteStatutEnum.active.value,
        comment=(
            "Statut du consentement : active (en vigueur), revoked (révoqué), "
            "expired (date_fin dépassée). "
            f"Valeurs : {', '.join(e.value for e in ConsentementCollecteStatutEnum)}."
        ),
    )
    granted_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Utilisateur qui a donné le consentement pour l'organisme (users.id).",
    )
    granted_at = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        comment="Date et heure du consentement.",
    )
    revoked_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la révocation ; NULL si non révoqué.",
    )
    revoked_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Administrateur IPPER qui a effectué la révocation (users.id).",
    )
    revoke_requested_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment=(
            "Membre de l'organisme qui a demandé la révocation, en général via "
            "le support (users.id)."
        ),
    )

    # Contract holder and validity period. Generic on purpose (no provider
    # prefix) so another distributor can reuse them; required for GRDF only,
    # which is enforced by the service, not by a per-provider CHECK.
    titulaire_raison_sociale = Column(
        String(255),
        nullable=True,
        comment="Raison sociale du titulaire du contrat (déclarée au distributeur)",
    )
    titulaire_courriel = Column(
        String(255),
        nullable=True,
        comment="Courriel du titulaire, informé par le distributeur de chaque droit d'accès",
    )
    titulaire_telephone = Column(
        String(20),
        nullable=True,
        comment="Téléphone mobile du titulaire (optionnel)",
    )
    date_debut = Column(
        Date, nullable=True, comment="Début de validité du consentement"
    )
    date_fin = Column(Date, nullable=True, comment="Fin de validité du consentement")
    expiry_reminder_sent_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Envoi du rappel avant échéance (jamais renvoyé une fois posé)",
    )
    # Proof trace of the grant (never exposed by the API).
    granted_ip = Column(
        INET,
        nullable=True,
        comment="Adresse IP de l'utilisateur au moment du consentement (preuve)",
    )
    granted_user_agent = Column(
        Text,
        nullable=True,
        comment="User-agent du navigateur au moment du consentement (preuve)",
    )
    texte_consentement_version = Column(
        String(16),
        nullable=True,
        comment="Version du texte de consentement accepté",
    )
    # Frozen snapshot of the consent, written once when it is granted and
    # never updated: it must survive any later change of the user, OP or PDLs.
    preuve = Column(
        JSONB,
        nullable=True,
        comment="Trace figée du consentement à la signature (preuve, jamais modifiée)",
    )

    organisme_public = relationship(
        "OrganismePublic", back_populates="consentements_collecte"
    )
    granted_by = relationship(
        "User",
        foreign_keys=[granted_by_id],
        back_populates="consentements_collecte_granted",
    )
    revoked_by = relationship(
        "User",
        foreign_keys=[revoked_by_id],
        back_populates="consentements_collecte_revoked",
    )
    revoke_requested_by = relationship(
        "User",
        foreign_keys=[revoke_requested_by_id],
        back_populates="consentements_collecte_revoke_requested",
    )

    __table_args__ = (
        CheckConstraint(
            f"status IN ('{ConsentementCollecteStatutEnum.active.value}', "
            f"'{ConsentementCollecteStatutEnum.revoked.value}', "
            f"'{ConsentementCollecteStatutEnum.expired.value}')",
            name="status",
        ),
        Index(
            "uq_consentement_collecte_op_provider_active",
            "op_id",
            "provider",
            unique=True,
            postgresql_where=text(
                f"status = '{ConsentementCollecteStatutEnum.active.value}'"
            ),
        ),
        {
            "comment": (
                "Consentements donnés au nom d'un organisme public pour collecter "
                "ses consommations d'énergie chez un distributeur (Enedis pour "
                "l'électricité, GRDF pour le gaz). Au plus un consentement actif "
                "par organisme et distributeur ; les consentements révoqués ou "
                "expirés sont conservés comme historique."
            )
        },
    )
