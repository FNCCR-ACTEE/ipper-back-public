import uuid

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.enums.diagram_group import DiagramGroup
from app.enums.role import GLOBAL_ROLES, RoleEnum


# Build CHECK constraint value list from the enum to keep it in sync
_VALID_ROLES = ", ".join(f"'{r.value}'" for r in RoleEnum)
# Global roles (ipper_editor, ipper_admin) are platform-wide: they must have no
# op_id. Sorted for a deterministic SQL rendering (GLOBAL_ROLES is a set).
_GLOBAL_ROLES = ", ".join(f"'{r.value}'" for r in sorted(GLOBAL_ROLES))


class UserRole(Base):
    __tablename__ = "user_op_role"
    __table_group__ = DiagramGroup.utilisateur

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=sa.func.gen_random_uuid(),
        nullable=False,
        comment="Identifiant technique du rôle (UUID).",
    )
    user_id = Column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
        comment="Utilisateur concerné (users.id).",
    )
    op_id = Column(
        String(9),
        ForeignKey("organisme_public.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
        comment=(
            "SIREN de l'organisme sur lequel porte le rôle (organisme_public.id) ; "
            "NULL = rôle global de l'équipe IPPER, valable sur tous les organismes."
        ),
    )
    role = Column(
        String(50),
        nullable=False,
        comment=(
            "Rôle accordé : reader (lecture), editor et editor_* (édition, "
            "complète ou limitée à certains modules), admin (administrateur de "
            "l'organisme), ipper_editor et ipper_admin (rôles globaux de l'équipe "
            f"IPPER). Valeurs : {', '.join(e.value for e in RoleEnum)}."
        ),
    )
    is_inherited = Column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
        comment=(
            "TRUE = rôle hérité, recopié automatiquement depuis un organisme "
            "parent sur ses organismes descendants ; FALSE = rôle attribué "
            "directement sur cet organisme."
        ),
    )

    __table_args__ = (
        CheckConstraint(
            f"role IN ({_VALID_ROLES})",
            name="ck_user_op_role_role_valid",
        ),
        # Global role ⇒ op_id IS NULL, and OP-scoped role ⇒ op_id IS NOT NULL.
        # Guarded in DB so no code path can store an incoherent (role, op_id)
        # pair: the permission engine would otherwise key a global role stored
        # on an OP row as "global" and grant it on every OP.
        # (Naming convention prefixes the suffix: ck_user_op_role_global_no_op.)
        CheckConstraint(
            f"(role IN ({_GLOBAL_ROLES})) = (op_id IS NULL)",
            name="global_no_op",
        ),
        UniqueConstraint(
            "user_id",
            "op_id",
            "role",
            name="uq_user_op_role_user_op_role",
        ),
        {
            "comment": (
                "Rôles des utilisateurs : une ligne par (utilisateur, organisme, "
                "rôle). Un rôle sur un organisme dont le périmètre est confirmé est "
                "recopié sur ses descendants (is_inherited = TRUE). Une ligne à "
                "op_id NULL est un rôle global."
            )
        },
    )

    user = relationship("User", back_populates="roles")
    organisme_public = relationship("OrganismePublic", back_populates="user_roles")

    def __init__(self, **kwargs):
        # SQLAlchemy Column(default=...) only applies at flush/insert, not at __init__.
        # We need is_inherited=False at init time because Pydantic serialization
        # (model_validate) can happen before flush (e.g. in create_user_role).
        kwargs.setdefault("is_inherited", False)
        super().__init__(**kwargs)

    @property
    def op_detail(self):
        return self.organisme_public
