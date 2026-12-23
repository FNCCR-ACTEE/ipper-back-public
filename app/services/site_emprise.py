"""Spatial consistency between a site emprise and its batiments.

Leaf module (models only) shared by the site service (parcelles impact
preview) and the verification service (``batiment_hors_emprise`` warning), so
both apply the same rule: a batiment is inside the site when the site emprise
*covers* it (``ST_Covers``, boundary contact counts as covered).
"""

from dataclasses import dataclass
from uuid import UUID

from geoalchemy2 import WKBElement
from geoalchemy2.shape import from_shape, to_shape
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.geo import SRID_WGS_84
from app.enums.emprise_intersection import EmpriseIntersectionEnum
from app.models.batiment import Batiment


@dataclass(frozen=True)
class BatimentHorsEmprise:
    """A batiment of the site not covered by the (previsional) site emprise."""

    batiment_id: UUID
    nom: str
    intersection: EmpriseIntersectionEnum


def as_wgs84(emprise: WKBElement) -> WKBElement:
    """Return an element that binds with SRID 4326 inside ``ST_*`` calls.

    Elements built by ``from_shape`` without an explicit SRID (the referentiel
    union helpers do that) carry ``srid=-1`` and would be rendered as
    ``ST_GeomFromWKB(:data, -1)``, which PostGIS rejects against the 4326
    column ("mixed SRID"). DB-loaded elements already carry 4326.
    """
    if emprise.srid == SRID_WGS_84:
        return emprise
    return from_shape(to_shape(emprise), srid=SRID_WGS_84)


async def find_batiments_outside_emprise(
    db: AsyncSession, site_id: UUID, emprise: WKBElement | None
) -> list[BatimentHorsEmprise]:
    """Batiments of ``site_id`` whose emprise is not covered by ``emprise``.

    Batiments without an emprise are skipped (nothing to compare). When
    ``emprise`` is None (no parcelle carries a geometry) every batiment with
    an emprise is reported as ``aucune``.
    """
    if emprise is None:
        result = await db.execute(
            select(Batiment.id, Batiment.nom)
            .where(Batiment.site_id == site_id, Batiment.emprise.isnot(None))
            .order_by(Batiment.nom, Batiment.id)
        )
        return [
            BatimentHorsEmprise(
                batiment_id=row.id,
                nom=row.nom,
                intersection=EmpriseIntersectionEnum.aucune,
            )
            for row in result.all()
        ]

    geom = as_wgs84(emprise)
    result = await db.execute(
        select(
            Batiment.id,
            Batiment.nom,
            func.ST_Intersects(Batiment.emprise, geom).label("intersects"),
        )
        .where(
            Batiment.site_id == site_id,
            Batiment.emprise.isnot(None),
            ~func.ST_Covers(geom, Batiment.emprise),
        )
        .order_by(Batiment.nom, Batiment.id)
    )
    return [
        BatimentHorsEmprise(
            batiment_id=row.id,
            nom=row.nom,
            intersection=(
                EmpriseIntersectionEnum.partielle
                if row.intersects
                else EmpriseIntersectionEnum.aucune
            ),
        )
        for row in result.all()
    ]
