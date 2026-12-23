"""Integration tests for the DJU referential loading command."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from app.models import CommuneLittorale, DjuMensuel, DjuNormale, StationMeteo
from app.services.dju_referentiel import (
    COASTAL_WORKBOOK,
    STATIONS_WORKBOOK,
    load_communes,
    load_stations,
)


@pytest.mark.asyncio
async def test_workbooks_load_and_reload_idempotently(integration_db_session):
    """GIVEN the shipped workbooks
    WHEN they are loaded twice
    THEN the annexe stations, their normals, actuals and the coastal communes
    are in base once, with the fallback links resolved."""
    session = integration_db_session
    now = datetime.now(UTC)

    first = await load_stations(session, STATIONS_WORKBOOK, now)
    communes = await load_communes(session, COASTAL_WORKBOOK)
    await session.commit()
    second = await load_stations(session, STATIONS_WORKBOOK, now)
    await session.commit()

    assert first == second
    assert first["stations"] == 168
    assert first["departements"] == 170
    assert communes == 1212
    assert await session.scalar(select(func.count()).select_from(StationMeteo)) == 168
    assert (
        await session.scalar(select(func.count()).select_from(DjuNormale))
        == first["normales"]
    )
    assert (
        await session.scalar(select(func.count()).select_from(DjuMensuel))
        == first["mensuels"]
    )
    assert (
        await session.scalar(
            select(func.count())
            .select_from(CommuneLittorale)
            .where(CommuneLittorale.classement == "Mer")
        )
        == 975
    )

    bazus = await session.get(StationMeteo, "65075001")
    assert bazus.est_remplacee is True
    assert bazus.remplacee_par_id == "65031005"
    assert bazus.numero_poste_effectif == "65031005"
    assert bazus.date_active_jusqua is not None
