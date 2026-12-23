import uuid

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.diagram_group import DiagramGroup
from app.enums.role import RoleEnum


# Build CHECK constraint value list from the enum to keep it in sync
# (same pattern as user_role.py)
_VALID_ROLES = ", ".join(f"'{r.value}'" for r in RoleEnum)


class DemandeAcces(Base):
    __tablename__ = "demande_acces"
    __table_group__ = DiagramGroup.utilisateur

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la demande (UUID).",
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur qui demande l'accès (users.id).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="SIREN de l'organisme demandé (organisme_public.id).",
    )
    status = Column(
        String(20),
        nullable=False,
        default=DemandeAccesStatusEnum.pending,
        comment=(
            "Statut : pending (en attente), accepted (acceptée, rôle accordé), "
            "refused (refusée). "
            f"Valeurs : {', '.join(e.value for e in DemandeAccesStatusEnum)}."
        ),
    )
    # Referent contact declared on the request: first name and last name are
    # stored separately (IS-2147), contact_nom is the last name only.
    contact_prenom = Column(
        String(255),
        nullable=False,
        comment=(
            "Prénom du contact référent déclaré sur la demande. Donnée personnelle."
        ),
    )
    contact_nom = Column(
        String(255),
        nullable=False,
        comment=(
            "Nom de famille du contact référent déclaré sur la demande. Donnée "
            "personnelle."
        ),
    )
    contact_email = Column(
        String(255),
        nullable=False,
        comment=(
            "Adresse électronique du contact référent déclaré sur la demande. "
            "Donnée personnelle."
        ),
    )
    justification = Column(
        Text,
        nullable=False,
        comment="Contexte de la mission, saisi par le demandeur.",
    )
    processed_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Utilisateur qui a accepté ou refusé la demande (users.id) ; NULL "
            "tant qu'elle est en attente."
        ),
    )
    # Role assigned when the request is accepted (NULL until then, and for refusals).
    # Chosen at accept time (default: editor) and stored for the fiche history view.
    assigned_role = Column(
        String(50),
        nullable=True,
        comment=(
            "Rôle accordé à l'acceptation (voir user_op_role.role) ; NULL si en "
            f"attente ou refusée. Valeurs : {', '.join(e.value for e in RoleEnum)}."
        ),
    )
    # Optional reason given by the admin when refusing the request.
    refusal_reason = Column(
        Text,
        nullable=True,
        comment="Motif du refus, facultatif.",
    )
    # Timestamp of the accept/refuse decision (NULL while pending).
    processed_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date et heure de la décision ; NULL tant que la demande est en attente."
        ),
    )
    # Timestamp of inclusion in a recap email (NULL = decision not notified yet).
    notified_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date d'envoi au demandeur du courriel récapitulatif contenant la "
            "décision ; NULL = décision pas encore notifiée."
        ),
    )

    user = relationship("User", foreign_keys=[user_id], back_populates="demandes_acces")
    organisme_public = relationship("OrganismePublic", back_populates="demandes_acces")
    processed_by_user = relationship("User", foreign_keys=[processed_by_id])

    __table_args__ = (
        CheckConstraint(
            f"assigned_role IN ({_VALID_ROLES})",
            name="ck_demande_acces_assigned_role_valid",
        ),
        Index(
            "uq_demande_acces_user_op_pending",
            "user_id",
            "op_id",
            unique=True,
            postgresql_where=(status == DemandeAccesStatusEnum.pending),
        ),
        {
            "comment": (
                "Demandes d'accès d'un utilisateur à un organisme public. Un "
                "administrateur de l'organisme ou l'équipe IPPER l'accepte (rôle "
                "créé dans user_op_role) ou la refuse ; la décision est ensuite "
                "notifiée par un courriel récapitulatif. Au plus une demande en "
                "attente par (utilisateur, organisme)."
            )
        },
    )
