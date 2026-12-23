"""
KPI service for homepage dashboard calculations.
"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.ajustement_absence import AjustementAbsenceEnum
from app.enums.pdl_class import PDLClassEnum
from app.models import PDL, Batiment, Site


async def get_surface_plancher_totale(db: AsyncSession, op_id: str) -> float:
    """Calculate total floor surface for an OP.

    Sums the denormalized ``site.surface_totale`` of every site of the OP so
    that the site-level fallback (``site.surface_plancher``) is taken into
    account consistently with the value exposed by the site APIs. Sites whose
    ``surface_totale`` is NULL (unknown surface) are ignored by SUM.
    """
    query = select(func.coalesce(func.sum(Site.surface_totale), 0.0)).where(
        Site.op_id == op_id
    )
    result = await db.execute(query)
    return float(result.scalar() or 0.0)


async def get_nombre_sites(
    db: AsyncSession, op_id: str, motif_ajustement: AjustementAbsenceEnum | None = None
) -> int:
    """Count the sites of an OP, only those with this cached climatic reason
    when ``motif_ajustement`` is given (the site list filter)."""
    query = select(func.count(Site.id)).where(Site.op_id == op_id)
    if motif_ajustement is not None:
        query = query.where(Site.motif_ajustement == motif_ajustement.value)
    result = await db.execute(query)
    return result.scalar() or 0


async def get_nombre_pdl(db: AsyncSession, op_id: str) -> int:
    """Count the number of PDLs for an OP."""
    query = select(func.count(PDL.id)).where(PDL.op_id == op_id)
    result = await db.execute(query)
    return result.scalar() or 0


async def get_nombre_pdl_eau(db: AsyncSession, op_id: str) -> int:
    """Count the water meters of an OP, included in ``get_nombre_pdl``."""
    query = select(func.count(PDL.id)).where(
        PDL.op_id == op_id, PDL.energy_class == PDLClassEnum.eau
    )
    result = await db.execute(query)
    return result.scalar() or 0


async def has_batiments_sans_surface(db: AsyncSession, op_id: str) -> bool:
    """Check if OP has any buildings with undefined surface_plancher."""
    query = (
        select(func.count(Batiment.id))
        .select_from(Batiment)
        .join(Site, Batiment.site_id == Site.id)
        .where(Site.op_id == op_id)
        .where(Batiment.surface_plancher.is_(None))
    )
    result = await db.execute(query)
    count = result.scalar() or 0
    return count > 0
