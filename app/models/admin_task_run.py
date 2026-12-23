import uuid

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.worker_job_status import WorkerJobStatusEnum


class AdminTaskRun(Base):
    __tablename__ = "admin_task_run"
    __table_group__ = DiagramGroup.utilisateur

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'exécution (UUID).",
    )
    procrastinate_job_id = Column(
        BigInteger,
        nullable=True,
        comment=(
            "Identifiant du job dans la file Procrastinate (procrastinate_jobs.id). "
            "Technique."
        ),
    )
    task_name = Column(
        String(128),
        nullable=False,
        comment="Nom de la tâche d'administration lancée (ex. recompute_all_sites).",
    )
    status = Column(
        String(20),
        nullable=False,
        default=WorkerJobStatusEnum.queued.value,
        server_default=WorkerJobStatusEnum.queued.value,
        comment=(
            "Statut : queued (en file), running (en cours), succeeded (réussie), "
            "failed (en erreur), cancelled ou aborted (annulée, interrompue). "
            f"Valeurs : {', '.join(e.value for e in WorkerJobStatusEnum)}."
        ),
    )
    triggered_by_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Utilisateur qui a déclenché la tâche (NULL = tâche système)",
    )
    triggered_by_name = Column(
        String(255),
        nullable=True,
        comment="Nom de l'utilisateur au moment du déclenchement (dénormalisé)",
    )
    result = Column(
        JSONB,
        nullable=True,
        comment=(
            "Résultat renvoyé par la tâche réussie (compteurs, propre à chaque "
            "tâche) ; NULL sinon."
        ),
    )
    error = Column(
        Text,
        nullable=True,
        comment="Message d'erreur si la tâche a échoué ; NULL sinon.",
    )
    started_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Début de l'exécution ; NULL tant que la tâche est en file.",
    )
    finished_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Fin de l'exécution (réussite ou échec) ; NULL si non terminée.",
    )

    triggered_by_user = relationship("User")

    __table_args__ = (
        Index("ix_admin_task_run_task_name_created_at", "task_name", "created_at"),
        {
            "comment": (
                "Historique des tâches d'administration lancées depuis "
                "l'interface (recalculs, synchronisations Enedis/GRDF, adresses…) "
                "et exécutées en arrière-plan : une ligne par lancement, avec "
                "statut, résultat ou erreur."
            )
        },
    )
