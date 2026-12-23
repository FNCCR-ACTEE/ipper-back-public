"""Per-département deployment statistics for the partner sub-API
(``GET /partner/v1/stats/territoires``)."""

from collections import Counter, defaultdict
from datetime import datetime

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.models import PDL, Adresse, ConsentementCollecte, Site, UserRole
from app.schemas.stat_territoire import (
    PartnerStatsTerritoiresResponse,
    StatsDepartementSchema,
)
from app.services.stat import ops_avec_compte, roles_directs
from app.utils.stat_periode import STATS_TIMEZONE


def _departement():
    """Département code out of the INSEE code: 3 characters overseas (97x),
    2 otherwise (Corsica's INSEE codes start with 2A / 2B)."""
    code = Adresse.code_insee
    return case(
        (code.like("97%"), func.substr(code, 1, 3)),
        else_=func.substr(code, 1, 2),
    )


async def get_partner_stats_territoires(
    db: AsyncSession,
) -> PartnerStatsTerritoiresResponse:
    """Sites, floor area, OPs with an account, PDLs and consents per département."""
    date_calcul = datetime.now(STATS_TIMEZONE)
    departement = _departement()
    localise = Adresse.cle_interop_ban == Site.adresse_principale_id

    sites = (
        await db.execute(
            select(
                departement,
                func.count(),
                func.coalesce(func.sum(Site.surface_totale), 0.0),
                func.count().filter(Site.op_id.in_(ops_avec_compte())),
            )
            .join(Adresse, localise)
            .group_by(departement)
        )
    ).all()
    sans_departement = (
        await db.execute(
            select(func.count()).where(Site.adresse_principale_id.is_(None))
        )
    ).scalar_one()

    # Each OP with an account goes to the département holding most of its
    # localised sites (ties: smallest code, for a stable answer).
    sites_par_op: dict[str, Counter] = defaultdict(Counter)
    for op_id, code, nombre in (
        await db.execute(
            select(Site.op_id, departement, func.count())
            .join(Adresse, localise)
            .where(Site.op_id.in_(ops_avec_compte()))
            .group_by(Site.op_id, departement)
        )
    ).all():
        sites_par_op[op_id][code] = nombre
    rattachement = {
        op_id: min(compteur, key=lambda code: (-compteur[code], code))
        for op_id, compteur in sites_par_op.items()
    }
    nb_ops_avec_compte = (
        await db.execute(
            select(func.count(UserRole.op_id.distinct())).where(roles_directs())
        )
    ).scalar_one()

    pdls_par_op = dict(
        (
            await db.execute(
                select(PDL.op_id, func.count())
                .where(PDL.op_id.in_(ops_avec_compte()))
                .group_by(PDL.op_id)
            )
        ).all()
    )
    ops_consentement = set(
        (
            await db.execute(
                select(ConsentementCollecte.op_id.distinct()).where(
                    ConsentementCollecte.status
                    == ConsentementCollecteStatutEnum.active.value
                )
            )
        ).scalars()
    )

    par_departement: dict[str, Counter] = defaultdict(Counter)
    for op_id, code in rattachement.items():
        par_departement[code]["organismes"] += 1
        par_departement[code]["pdls"] += pdls_par_op.get(op_id, 0)
        par_departement[code]["consentements"] += op_id in ops_consentement

    return PartnerStatsTerritoiresResponse(
        date_calcul=date_calcul,
        departements=[
            StatsDepartementSchema(
                code=code,
                sites=nombre,
                surface_m2=float(surface),
                sites_organismes_avec_compte=avec_compte,
                organismes_avec_compte=par_departement[code]["organismes"],
                pdls=par_departement[code]["pdls"],
                consentements=par_departement[code]["consentements"],
            )
            for code, nombre, surface, avec_compte in sorted(sites)
        ],
        sites_sans_departement=sans_departement,
        organismes_sans_departement=nb_ops_avec_compte - len(rattachement),
    )
