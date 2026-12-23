"""Build flat Excel rows from users for the listing export (IS-1549).

One row per user, with all direct roles concatenated in a single "Rôles"
column (e.g. ``admin — Ville de Lyon (213456789) ; ipper_admin — Global``).
The internal identifier (``id``) is excluded.
"""

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import Row
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.user_export import (
    DATETIME_FORMAT,
    EXPORT_TIMEZONE,
    GLOBAL_ROLE_LABEL,
    HEADER_ACTIF,
    HEADER_API_ENTREPRISE_NOM,
    HEADER_API_ENTREPRISE_STATUT,
    HEADER_CGU_ACCEPTEES_LE,
    HEADER_CREE_LE,
    HEADER_DERNIERE_CONNEXION,
    HEADER_EMAIL,
    HEADER_EN_ATTENTE,
    HEADER_MODIFIE_LE,
    HEADER_NOM,
    HEADER_NOMBRE_CONNEXIONS,
    HEADER_ORGANISME_PUBLIC,
    HEADER_PRENOM,
    HEADER_PROCONNECT_SIRET,
    HEADER_ROLES,
    ROLES_SEPARATOR,
)
from app.enums.role import GLOBAL_ROLES
from app.models.user import User
from app.models.user_role import UserRole
from app.services.user import build_users_with_last_login_stmt


# --- Formatting helpers -----------------------------------------------------


def _format_bool(value: bool | None) -> str:
    return "Oui" if value else "Non"


def _format_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(EXPORT_TIMEZONE).strftime(DATETIME_FORMAT)


def _format_role(user_role: UserRole) -> str:
    """Format one role entry as '{role} — {OP nom} ({SIREN})' or '{role} — Global'."""
    if user_role.role in GLOBAL_ROLES:
        return f"{user_role.role} — {GLOBAL_ROLE_LABEL}"
    op = user_role.organisme_public
    op_label = f"{op.nom} ({op.id})" if op else user_role.op_id
    return f"{user_role.role} — {op_label}"


def _is_public_org_user(user: User) -> bool:
    """User belongs to a public organism if one of his roles' OP SIREN matches
    his ProConnect SIREN (exact) or the first 9 characters of his SIRET.

    ``startswith`` covers both cases since op_id is always a 9-char SIREN.
    All roles (direct and inherited) are considered — this is an identity
    check, not a display concern.
    """
    siret = (user.proconnect_siret or "").strip()
    if not siret:
        return False
    return any(role.op_id and siret.startswith(role.op_id) for role in user.roles)


def _format_roles(user_roles: list[UserRole]) -> str | None:
    """Concatenate the user's direct roles, sorted for deterministic output."""
    direct_roles = [role for role in user_roles if not role.is_inherited]
    if not direct_roles:
        return None
    return ROLES_SEPARATOR.join(sorted(_format_role(role) for role in direct_roles))


# --- Query ------------------------------------------------------------------


async def get_users_for_export(
    db: AsyncSession,
) -> Sequence[Row[User, datetime | None]]:
    """Fetch ALL users with their last login date, unpaginated and unfiltered,
    sorted alphabetically (nom, prenom) like the listing's default order."""
    stmt, _ = build_users_with_last_login_stmt()
    stmt = stmt.order_by(User.nom.asc().nullslast(), User.prenom.asc().nullslast())
    result = await db.execute(stmt)
    return result.all()


# --- Row builder ------------------------------------------------------------


def build_export_rows(
    users_with_login: Sequence[Row[User, datetime | None]],
) -> list[dict]:
    """Build one flat Excel row per user, keyed by the export headers."""
    rows: list[dict] = []
    for user, last_login_at in users_with_login:
        rows.append(
            {
                HEADER_NOM: user.nom,
                HEADER_PRENOM: user.prenom,
                HEADER_EMAIL: user.email,
                HEADER_ROLES: _format_roles(user.roles),
                HEADER_PROCONNECT_SIRET: user.proconnect_siret,
                HEADER_API_ENTREPRISE_NOM: user.api_entreprise_nom,
                HEADER_API_ENTREPRISE_STATUT: user.api_entreprise_statut,
                HEADER_ORGANISME_PUBLIC: _format_bool(_is_public_org_user(user)),
                HEADER_ACTIF: _format_bool(user.is_active),
                HEADER_EN_ATTENTE: _format_bool(user.is_pending),
                HEADER_CGU_ACCEPTEES_LE: _format_datetime(user.cgu_accepted_at),
                HEADER_DERNIERE_CONNEXION: _format_datetime(last_login_at),
                HEADER_NOMBRE_CONNEXIONS: user.nombre_connexions,
                HEADER_CREE_LE: _format_datetime(user.created_at),
                HEADER_MODIFIE_LE: _format_datetime(user.updated_at),
            }
        )
    return rows
