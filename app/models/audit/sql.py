"""AuditSqlLog model for SQL query tracking.

Tracking SQL (mutations uniquement).
Capture automatique des requêtes SQL mutantes (INSERT/UPDATE/DELETE)
via SQLAlchemy engine event listeners.

Orienté investigation et reconstruction manuelle (rollback).
Pas du debug/perf → Sentry pour ça.

Correlation:
- request_id : Lien avec audit_http_log
- user_id : Utilisateur qui a déclenché la requête SQL

Note: op_id removed - not captured in SQL tracker (no ContextVar available)
"""

import uuid

from sqlalchemy import Column, Float, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class AuditSqlLog(Base):
    """SQL query tracking log for mutations.

    Automatic capture of mutating SQL queries (INSERT/UPDATE/DELETE) via engine events.
    Oriented towards investigation and manual rollback reconstruction.
    """

    __tablename__ = "audit_sql_log"
    __table_group__ = DiagramGroup.audit

    # PK
    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de l'entrée (UUID).",
    )

    # Corrélation
    request_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Lien vers audit_http_log (même ContextVar)",
    )
    user_id = Column(
        UUID(as_uuid=True),
        nullable=True,
        index=True,
        comment="Utilisateur qui a déclenché la requête SQL (via ContextVar)",
    )

    # Requête SQL
    statement = Column(
        Text,
        nullable=False,
        comment="SQL formaté: INSERT INTO batiment (...) VALUES (...)",
    )
    parameters = Column(
        JSONB,
        nullable=True,
        comment="Bindings SQL: {nom: 'École Ferry', site_id: 'uuid-...'}",
    )
    operation = Column(
        String(10),
        nullable=False,
        index=True,
        comment="Opération SQL: INSERT, UPDATE, DELETE, ALTER, etc.",
    )

    # Cible (extraite du statement)
    table_name = Column(
        String(100),
        nullable=True,
        index=True,
        comment="Table cible: batiment, pdl, site_inventaire, etc.",
    )

    # Performance
    duration_ms = Column(
        Float,
        nullable=False,
        index=True,
        comment="Temps d'exécution de la requête en ms",
    )
    rows_affected = Column(
        Integer,
        nullable=True,
        comment="Nombre de lignes affectées (cursor.rowcount)",
    )

    # Contexte technique
    connection_info = Column(
        String(200),
        nullable=True,
        comment="URL de connexion sans credentials (pour multi-DB future)",
    )

    # Indexes composites
    __table_args__ = (
        # Range scans of the retention purge
        Index("ix_audit_sql_log_created_at", "created_at"),
        Index(
            "ix_audit_sql_log_table_operation",
            "table_name",
            "operation",
            postgresql_using="btree",
        ),
        {
            "comment": (
                "Journal technique des requêtes SQL qui modifient les données "
                "(INSERT, UPDATE, DELETE), capturées automatiquement : sert à "
                "l'investigation et à la reconstitution manuelle d'un état. "
                "Purgé après la durée de conservation des journaux techniques "
                "(90 jours par défaut). Technique."
            )
        },
    )

    def __repr__(self):
        return (
            f"<AuditSqlLog(id={self.id}, operation={self.operation}, "
            f"table={self.table_name}, duration={self.duration_ms}ms)>"
        )
