"""Inbox of the row-level diffs produced by the data team.

An external pipeline writes one row per changed source row; the app consumes
them through ``status``, ``skip_reason`` and ``last_error``. The vocabulary
lives in ``app.enums.data_diff``.

``id`` (bigserial) is the only ordering key: ``batch_id`` is a generation
timestamp, not a sequence. ``diff_id`` (upstream event id) is unique, so a
re-sent batch is a no-op. ``diff_payload`` is nullable for the bare events the
pipeline may write; a payload is otherwise kept once a row is terminal (it is
the diagnostic of what was applied). No trigger, no FK: the table is written by
an external pipeline and stays as plain as possible.

``batch_id`` carries a timestamp but keeps the writer contract's name; the
deviation from the ``_at`` column convention is documented in
``scripts/hooks/check_db_naming.py``.
"""

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    DateTime,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TEXT, UUID

from app.db.base import Base
from app.enums.data_diff import (
    DataDiffSkipReasonEnum,
    DataDiffStatusEnum,
    DataDiffTypeEnum,
)
from app.enums.diagram_group import DiagramGroup


class DataDiff(Base):
    """One change event of the team-data exchange."""

    __tablename__ = "data_diff"
    __table_group__ = DiagramGroup.audit
    __table_args__ = (
        # Literal values (kept in sync with the enums by
        # tests/unit/models/test_data_diff_model.py): a native PG enum would
        # make every vocabulary addition an ALTER TYPE migration.
        CheckConstraint(
            "diff_type IN ('insert', 'update', 'delete')",
            name="diff_type_valide",
        ),
        CheckConstraint(
            "status IN ('pending', 'processing', 'processed', 'skipped')",
            name="status_valide",
        ),
        CheckConstraint(
            "diff_payload IS NULL OR jsonb_typeof(diff_payload) = 'object'",
            name="payload_objet",
        ),
        # Claim query: pending rows of one table, in insertion order.
        Index(
            "ix_data_diff_claim",
            "table_name",
            "id",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_data_diff_status_created_at", "status", "created_at"),
        Index("ix_data_diff_batch_id", "batch_id"),
        {
            "comment": (
                "File d'entrée des modifications de données envoyées par l'équipe "
                "data : une ligne par ligne source ajoutée, modifiée ou "
                "supprimée, écrite par un pipeline externe puis appliquée par "
                "l'application dans l'ordre de id. Le suivi du traitement est "
                "dans status, skip_reason et last_error."
            )
        },
    )

    id = Column(
        BigInteger,
        primary_key=True,
        autoincrement=True,
        comment="Identifiant séquentiel : seul ordre de traitement des lignes.",
    )
    batch_id = Column(
        DateTime(timezone=True),
        nullable=False,
        comment=(
            "Date du lot de génération côté équipe data : sert à regrouper, "
            "jamais à ordonner."
        ),
    )
    diff_id = Column(
        UUID(as_uuid=True),
        nullable=False,
        unique=True,
        comment=(
            "Identifiant unique de l'événement côté équipe data : un lot renvoyé "
            "n'est pas appliqué deux fois."
        ),
    )
    table_name = Column(
        String(64),
        nullable=False,
        comment="Nom de la table source concernée par la modification.",
    )
    diff_type = Column(
        String(10),
        nullable=False,
        comment=(
            "Type de modification. "
            f"Valeurs : {', '.join(e.value for e in DataDiffTypeEnum)}."
        ),
    )
    changed_columns = Column(
        ARRAY(TEXT),
        nullable=True,
        comment=(
            "Colonnes modifiées, à titre indicatif : les clés de new dans "
            "diff_payload font foi."
        ),
    )
    diff_payload = Column(
        JSONB,
        nullable=True,
        comment=(
            "Contenu de la modification (JSON) : key (clé de la ligne), new "
            "(nouvelles valeurs), old (anciennes valeurs). Peut être NULL."
        ),
    )
    source_updated_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment=(
            "Date de modification de la ligne côté source, pour le diagnostic "
            "uniquement."
        ),
    )
    status = Column(
        String(20),
        nullable=False,
        default=DataDiffStatusEnum.pending.value,
        server_default=DataDiffStatusEnum.pending.value,
        comment=(
            "État du traitement : pending (en attente), processing (en cours), "
            "processed (appliquée), skipped (volontairement non appliquée, voir "
            "skip_reason). "
            f"Valeurs : {', '.join(e.value for e in DataDiffStatusEnum)}."
        ),
    )
    last_error = Column(
        Text,
        nullable=True,
        comment="Dernière erreur rencontrée en appliquant la ligne ; NULL sinon.",
    )
    skip_reason = Column(
        String(32),
        nullable=True,
        comment=(
            "Raison pour laquelle la ligne n'a pas été appliquée (status = "
            "skipped) ; NULL sinon. "
            f"Valeurs : {', '.join(e.value for e in DataDiffSkipReasonEnum)}."
        ),
    )
    processed_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date et heure de fin du traitement de la ligne.",
    )
