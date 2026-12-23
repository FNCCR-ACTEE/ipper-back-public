"""AuditHttpLog model for HTTP access logging.

Logs d'accès HTTP automatiquement capturés via middleware FastAPI.
Stocke method, path, status, duration, request/response body.

Note:
- user_id : Utilisateur authentifié (NULL si requête non auth)
- op_id : Non capturé ici car pas disponible dans JWT (sera dans request_body/query_params)
"""

import uuid

from sqlalchemy import Column, Index, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import INET, JSONB, UUID

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class AuditHttpLog(Base):
    """HTTP access log captured via middleware.

    Automatic capture of every HTTP request with method, path, status, and performance data.
    """

    __tablename__ = "audit_http_log"
    __table_group__ = DiagramGroup.audit

    # PK
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la requête (UUID).",
    )

    # Qui
    user_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Utilisateur authentifié (NULL si requête non auth)",
    )
    user_name = Column(
        String(255),
        nullable=True,
        comment="Nom de l'utilisateur au moment de la requête (dénormalisé)",
    )
    partner_key_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Clé partenaire à l'origine de la requête (NULL si requête JWT)",
    )

    # Requête
    method = Column(
        String(10),
        nullable=False,
        comment="Méthode HTTP: GET, POST, PUT, PATCH, DELETE",
    )
    path = Column(
        Text,
        nullable=False,
        comment="Chemin de l'endpoint: /api/v1/batiments/uuid-123",
    )
    query_params = Column(
        Text,
        nullable=True,
        comment="Paramètres de requête: page=1&page_size=20",
    )
    request_body = Column(
        JSONB,
        nullable=True,
        comment="Corps de la requête (POST/PUT/PATCH)",
    )

    # Réponse
    status_code = Column(
        SmallInteger,
        nullable=False,
        index=True,
        comment="Code de statut HTTP: 200, 404, 422, 500, etc.",
    )
    response_body = Column(
        JSONB,
        nullable=True,
        comment="Corps de la réponse (conditionnel, voir règles de capture)",
    )

    # Performance
    duration_ms = Column(
        Integer,
        nullable=False,
        index=True,
        comment="Temps de traitement en millisecondes",
    )

    # Contexte
    ip_address = Column(
        INET,
        nullable=True,
        index=True,
        comment="Adresse IP du client",
    )
    user_agent = Column(
        Text,
        nullable=True,
        comment="User-Agent du client",
    )

    # Indexes composites
    __table_args__ = (
        # Range scans of the retention purge (and of the date filters)
        Index("ix_audit_http_log_created_at", "created_at"),
        Index(
            "ix_audit_http_log_method_path",
            "method",
            "path",
            postgresql_using="btree",
        ),
        # Index partiel pour les erreurs (investigation sécurité)
        Index(
            "ix_audit_http_log_errors",
            "status_code",
            "created_at",
            postgresql_where=(Column("status_code") >= 400),
            postgresql_using="btree",
        ),
        {
            "comment": (
                "Journal technique de toutes les requêtes HTTP reçues par l'API "
                "(méthode, chemin, statut, durée, appelant). Purgé après la durée "
                "de conservation des journaux techniques (90 jours par défaut). "
                "Technique."
            )
        },
    )

    def __repr__(self):
        return (
            f"<AuditHttpLog(id={self.id}, method={self.method}, "
            f"path={self.path}, status={self.status_code})>"
        )
