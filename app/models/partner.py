"""Partner API models — the API-key analogue of the user/role tables.

Structural mirror of the JWT side:

- :class:`Partner` (table ``partner``) fuses identity **and** credential, the
  way :class:`~app.models.user.User` (table ``users``) does — a partner has no
  session (it calls the API directly with its key), so the SHA-256 ``key_hash``
  lives on the entity itself.
- :class:`PartnerScope` (table ``partner_op_scope``) is the per-OP rights link,
  the analogue of :class:`~app.models.user_role.UserRole` (table
  ``user_op_role``). Its ``op_id`` is **nullable**: ``NULL`` = a *global* scope
  (LV2 aggregator), exactly like ``user_op_role.op_id NULL`` = a global role.

Territory scope is therefore implicit in the ``PartnerScope`` rows: the set of
non-null ``op_id`` values is the key's territory; a ``NULL`` row means "every
OP". "No territories" is simply "no rows".

Status is derived, not stored: a partner key is active iff ``revoked_at IS NULL
AND (expires_at IS NULL OR expires_at > now())``.

Two families of keys share the table, told apart by ``owner_op_id``:

- ``NULL`` → an *internal* key, minted by the IPPER team for a national partner
  or an internal tool (Lauréat, partner reporting, off-platform import). Its
  reach is the set of ``PartnerScope`` rows, on several OPs or global.
- set → an *OP key*, minted by an admin of that OP for its own tool. It only
  ever reaches its owner OP (never the OP's descendants).
"""

import uuid

from sqlalchemy import (
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup


class PartnerScope(Base):
    """A partner's rights on one OP (or global) — analogue of ``UserRole``.

    One row per ``(partner, op, scope)``. ``op_id`` NULL = global scope (LV2),
    matching ``user_op_role.op_id`` NULL = global role.
    """

    __tablename__ = "partner_op_scope"
    __table_group__ = DiagramGroup.organisation

    # Pure link rows: cancel the inherited Base audit columns (timestamps carry
    # no useful information for a rights-link entry).
    created_at = None
    updated_at = None

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique du droit (UUID).",
    )
    partner_id = Column(
        UUID(as_uuid=True),
        ForeignKey("partner.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Clé d'API concernée (partner.id).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment=(
            "SIREN de l'organisme accessible (organisme_public.id) ; NULL = droit "
            "global, sur tous les organismes."
        ),
    )
    # A "module:permission" scope string, e.g. "energies_pdl:read".
    scope = Column(
        String(100),
        nullable=False,
        comment="Droit accordé, au format module:permission (ex. energies_pdl:read).",
    )

    __table_args__ = (
        UniqueConstraint(
            "partner_id",
            "op_id",
            "scope",
            name="uq_partner_op_scope_partner_op_scope",
        ),
        {
            "comment": (
                "Droits d'une clé d'API partenaire : une ligne par (clé, "
                "organisme, droit). L'ensemble des organismes non NULL forme le "
                "territoire de la clé ; une ligne à op_id NULL donne accès à tous "
                "les organismes."
            )
        },
    )

    partner = relationship("Partner", back_populates="op_scopes")
    organisme_public = relationship("OrganismePublic", back_populates="partner_scopes")


class PartnerRateLimitWindow(Base):
    """Request counter of one key over one fixed minute — the rate limit state.

    One row per ``(partner, window_started_at)``, upserted atomically by
    :mod:`app.services.partner_rate_limit` on every partner request, so every
    pod and worker shares the same count without a cache server. A window
    older than a minute is never read again: rows are disposable, dropped after
    one day by the ``purge_audit_logs`` worker task. Pure counter: no inherited
    audit timestamps.
    """

    __tablename__ = "partner_rate_limit_window"
    __table_group__ = DiagramGroup.organisation

    created_at = None
    updated_at = None

    partner_id = Column(
        UUID(as_uuid=True),
        ForeignKey("partner.id", ondelete="CASCADE"),
        primary_key=True,
        comment="Clé d'API concernée (partner.id).",
    )
    # Start of the minute, UTC, truncated by the service (not by the database)
    # so the window boundary is the same for every caller and testable.
    window_started_at = Column(
        DateTime(timezone=True),
        primary_key=True,
        comment="Début de la minute comptée (UTC, tronqué à la minute).",
    )
    count = Column(
        Integer,
        nullable=False,
        server_default="0",
        comment="Nombre de requêtes de la clé pendant cette minute.",
    )

    __table_args__ = (
        Index("ix_partner_rate_limit_window_window_started_at", "window_started_at"),
        {
            "comment": (
                "Compteur de requêtes par clé d'API partenaire et par minute, "
                "utilisé pour limiter le débit. Technique : lignes jetables, "
                "purgées après un jour."
            )
        },
    )

    partner = relationship("Partner")


class Partner(Base):
    """Third-party API consumer — identity + credential, analogue of ``User``.

    An OP admin's explicit consent materialised as a hashed, revocable key. The
    rights the key carries live in :class:`PartnerScope` rows (``op_scopes``).
    """

    __tablename__ = "partner"
    __table_group__ = DiagramGroup.organisation
    __table_args__ = {
        "comment": (
            "Clés d'API partenaire : un outil tiers qui interroge l'API IPPER "
            "avec une clé. Clé interne (owner_op_id NULL, créée par l'équipe "
            "IPPER) ou clé d'un organisme (créée par ses administrateurs, limitée "
            "à cet organisme). Une clé est active si revoked_at est NULL et "
            "expires_at NULL ou futur. Droits dans partner_op_scope."
        )
    }

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        comment="Identifiant technique de la clé (UUID).",
    )
    name = Column(Text, nullable=False, comment="Nom du partenaire ou de l'outil.")
    # Free text for the key managers (visible to super admins and, on an OP
    # key, to the admins of the owner OP). Never exposed to the partner itself.
    commentaire = Column(
        Text,
        nullable=True,
        comment="Note libre des gestionnaires de la clé, jamais visible du partenaire.",
    )
    # NULL = internal key (IPPER team); set = key owned by that OP's admins.
    # CASCADE on purpose: a collectivité key cannot outlive its owner OP (the
    # partner's access dies with the OP, like its scope rows and user roles),
    # and SET NULL would silently turn it into an internal key.
    owner_op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment=(
            "SIREN de l'organisme propriétaire de la clé (organisme_public.id) ; "
            "NULL = clé interne créée par l'équipe IPPER."
        ),
    )
    # Public, non-secret prefix shown in lists (e.g. "ipper_a1b2c3d4").
    key_prefix = Column(
        String(64),
        nullable=False,
        index=True,
        comment="Début public de la clé, affiché dans les listes (non secret).",
    )
    # SHA-256 hex digest of the full key — the only persisted credential.
    key_hash = Column(
        String(64),
        nullable=False,
        unique=True,
        index=True,
        comment="Empreinte SHA-256 de la clé complète. Technique.",
    )

    created_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Utilisateur qui a créé la clé (users.id).",
    )
    revoked_by_user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        comment="Utilisateur qui a révoqué la clé (users.id).",
    )

    expires_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date d'expiration de la clé ; NULL = sans expiration.",
    )
    revoked_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date de révocation de la clé ; NULL = non révoquée.",
    )
    last_used_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date de la dernière requête faite avec la clé.",
    )
    # When the J-30 expiry reminder e-mail was sent (one reminder per key).
    expiry_reminder_sent_at = Column(
        DateTime(timezone=True),
        nullable=True,
        comment="Date d'envoi du courriel de rappel 30 jours avant l'expiration.",
    )
    # Requests per minute allowed to this key; NULL = the configured default
    # (``PARTNER_KEY_DEFAULT_RATE_LIMIT_PER_MIN``). Enforced by the partner auth
    # dependency through :class:`PartnerRateLimitWindow`.
    rate_limit_per_min = Column(
        Integer,
        nullable=True,
        comment=(
            "Nombre maximal de requêtes par minute pour cette clé ; NULL = "
            "limite par défaut de l'application."
        ),
    )

    # Eager-loaded: the auth dependency reads the scope set on every request.
    op_scopes = relationship(
        "PartnerScope",
        back_populates="partner",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="selectin",
    )
    created_by_user = relationship("User", foreign_keys=[created_by_user_id])
    revoked_by_user = relationship("User", foreign_keys=[revoked_by_user_id])
    # Not eager-loaded: the partner auth dependency does not need it; the
    # management routes load it explicitly (``selectinload``) for display.
    owner_op = relationship("OrganismePublic", foreign_keys=[owner_op_id])

    def __repr__(self):
        return f"<Partner(id={self.id}, prefix={self.key_prefix})>"
