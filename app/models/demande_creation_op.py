import uuid

from sqlalchemy import Column, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.demande_creation_op_source import DemandeCreationOpSourceEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.diagram_group import DiagramGroup


class DemandeCreationOp(Base):
    """Request to reference a new organisme public (IS-1786).

    When a user signs up with a public SIREN that is not yet in
    ``organisme_public``, they submit a creation request through the dedicated
    web service instead of the historical support mailto. The row records
    WHO asked, WHEN, for WHICH SIREN and through WHICH source.

    A request starts as ``pending`` and is reviewed by an IPPER global admin
    from the back-office queue. Accepting it creates the ``organisme_public``
    row (with ``source = demande_utilisateur``) and links it through
    ``created_op_id``. At most one ``pending`` request may exist per SIREN at a
    time (partial unique index).

    ``siren`` deliberately has no foreign key: the OP does not exist yet.
    """

    __tablename__ = "demande_creation_op"
    __table_group__ = DiagramGroup.organisation

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la demande (UUID).",
    )
    siren = Column(
        String(9),
        nullable=False,
        index=True,
        comment=(
            "SIREN de l'organisme à référencer. Sans clé étrangère : l'organisme "
            "n'existe pas encore dans organisme_public."
        ),
    )
    # Name of the organisme: given by the requester, or captured best-effort
    # from API Recherche Entreprises at request time. May be NULL.
    nom = Column(
        Text,
        nullable=True,
        comment=(
            "Nom de l'organisme, saisi par le demandeur ou récupéré auprès de "
            "l'API Recherche Entreprises ; peut être NULL."
        ),
    )
    # Origin of the request (see DemandeCreationOpSourceEnum). Open vocabulary,
    # no CHECK constraint, never client-writable.
    source = Column(
        String(32),
        nullable=False,
        comment=(
            "Canal de la demande. "
            f"Valeurs : {', '.join(e.value for e in DemandeCreationOpSourceEnum)}."
        ),
    )
    status = Column(
        String(20),
        nullable=False,
        default=DemandeCreationOpStatusEnum.pending,
        comment=(
            "Statut : pending (en attente), accepted (organisme créé), refused. "
            f"Valeurs : {', '.join(e.value for e in DemandeCreationOpStatusEnum)}."
        ),
    )
    # Author of the request. SET NULL so the queue/history survives the
    # deletion of the requester account.
    requested_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
        comment="Utilisateur qui a fait la demande (users.id).",
    )
    processed_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Administrateur IPPER qui a accepté ou refusé la demande (users.id).",
    )
    # Timestamp of the accept/refuse decision (NULL while pending).
    processed_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de la décision ; NULL tant que la demande est en attente.",
    )
    # Mandatory reason given by the admin when refusing the request.
    refusal_reason = Column(
        Text,
        nullable=True,
        comment="Motif du refus, obligatoire quand la demande est refusée.",
    )
    # OP created at acceptance (NULL while pending / for refusals).
    created_op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="SET NULL"),
        nullable=True,
        comment=(
            "Organisme créé à l'acceptation (organisme_public.id) ; NULL si en "
            "attente ou refusée."
        ),
    )

    requested_by = relationship("User", foreign_keys=[requested_by_id])
    processed_by_user = relationship("User", foreign_keys=[processed_by_id])
    created_op = relationship("OrganismePublic", foreign_keys=[created_op_id])

    __table_args__ = (
        Index(
            "uq_demande_creation_op_siren_pending",
            "siren",
            unique=True,
            postgresql_where=(status == DemandeCreationOpStatusEnum.pending),
        ),
        {
            "comment": (
                "Demandes de référencement d'un nouvel organisme public, faites "
                "par un utilisateur dont le SIREN n'est pas encore dans "
                "organisme_public. Un administrateur IPPER les accepte (création "
                "de l'organisme) ou les refuse. Au plus une demande en attente "
                "par SIREN."
            )
        },
    )
