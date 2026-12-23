"""Account list for the partner sub-API (``GET /partner/v1/stats/comptes``)."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.role import GLOBAL_ROLES_BY_PRIVILEGE
from app.models import AuditActivity, User
from app.schemas.stat_compte import (
    PartnerStatsComptesResponse,
    StatsCompteSchema,
    StatsComptesParams,
)
from app.services.stat import action_utilisateur
from app.services.stat_activite import champs_compte, jour_paris, op_de_rattachement
from app.services.user import build_users_with_last_login_stmt
from app.utils.stat_periode import STATS_TIMEZONE, periode_bounds


async def _jours_action(
    db: AsyncSession, depuis: date | None
) -> dict[UUID, list[date]]:
    """Distinct action days per account, from ``depuis`` when given."""
    jour = jour_paris(AuditActivity.created_at)
    query = select(AuditActivity.user_id, func.array_agg(distinct(jour))).where(
        action_utilisateur()
    )
    if depuis:
        debut, _ = periode_bounds(depuis, depuis)
        query = query.where(AuditActivity.created_at >= debut)
    rows = await db.execute(query.group_by(AuditActivity.user_id))
    return {user_id: sorted(jours) for user_id, jours in rows.all()}


def _role_global(user: User) -> str | None:
    """A global role is the one with no op_id; an account holding both shows the
    highest."""
    roles = {role.role for role in user.roles if role.op_id is None}
    return next(
        (role.value for role in GLOBAL_ROLES_BY_PRIVILEGE if role.value in roles), None
    )


async def get_partner_stats_comptes(
    db: AsyncSession, params: StatsComptesParams
) -> PartnerStatsComptesResponse:
    """One line per account, the last login derived exactly as in the users
    listing / export."""
    date_calcul = datetime.now(STATS_TIMEZONE)
    jours_action = await _jours_action(db, params.actions_depuis)
    stmt, _ = build_users_with_last_login_stmt()
    rows = (await db.execute(stmt.order_by(User.id))).all()

    comptes = []
    for user, derniere_connexion in rows:
        op = op_de_rattachement(user)
        comptes.append(
            StatsCompteSchema(
                **champs_compte(user, op, derniere_connexion),
                email=user.email,
                type_op=op.type_op if op else None,
                role_global=_role_global(user),
                cree_le=user.created_at.astimezone(STATS_TIMEZONE),
                jours_action=jours_action.get(user.id, []),
            )
        )
    return PartnerStatsComptesResponse(date_calcul=date_calcul, comptes=comptes)
