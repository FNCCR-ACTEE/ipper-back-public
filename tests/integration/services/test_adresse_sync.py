"""Integration tests for the adresse referential synchronization service.

Runs ``sync_adresses`` against the real database (temp candidates table,
batch deletes, grace window) with only the external API fetch mocked.
"""

from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import text

from app.models import Adresse, ArmoireEclairage
from app.services import adresse as adresse_service

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.site import SiteFactory


def _referentiel_payload(cle_interop_ban: str) -> dict:
    return {
        "cle_interop_ban": cle_interop_ban,
        "numero": 42,
        "rep": None,
        "nom_voie": "Rue Synchronisee",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": None,
        "position": {"type": "Point", "coordinates": [2.3522, 48.8566]},
    }


async def _make_stale(session: AsyncSession, cle_interop_ban: str) -> None:
    """Backdate an address row beyond the cleanup grace period."""
    await session.execute(
        text(
            "UPDATE adresse SET updated_at = now() - interval '10 days' "
            "WHERE cle_interop_ban = :key"
        ),
        {"key": cle_interop_ban},
    )
    await session.commit()


def _sync_payload_without_position(cle_interop_ban: str) -> dict:
    """API payload whose values match a factory row created with position=None."""
    return {
        "cle_interop_ban": cle_interop_ban,
        "numero": 7,
        "rep": None,
        "nom_voie": "Rue Par Lots",
        "code_postal": "75001",
        "code_insee": "75056",
        "nom_commune": "Paris",
        "nom_ld": None,
    }


@pytest.mark.asyncio
async def test_upsert_adresses_chunks_lookup_beyond_bind_param_limit(
    integration_db_session: AsyncSession,
    integration_engine,
    monkeypatch,
):
    """GIVEN a fetched key set larger than the (patched) per-statement chunk
    size, mixing existing unchanged rows, a changed row and brand-new keys
    WHEN _upsert_adresses runs
    THEN the existing-rows lookup is split into several ``IN (...)`` statements
    (instead of a single one that used to crash with "number of parameters
    must be between 0 and 65535" on the production dataset) and every row is
    written correctly."""
    monkeypatch.setattr(adresse_service, "MAX_KEYS_PER_SELECT", 2)

    keys = [f"TEST_BAN_CHUNK_{i}" for i in range(5)]

    # Three rows already exist, exactly as the API payload describes them.
    for key in keys[:3]:
        payload = _sync_payload_without_position(key)
        await AdresseFactory.create(
            session=integration_db_session,
            cle_interop_ban=key,
            numero=payload["numero"],
            rep=payload["rep"],
            nom_voie=payload["nom_voie"],
            code_postal=payload["code_postal"],
            code_insee=payload["code_insee"],
            nom_commune=payload["nom_commune"],
            nom_ld=payload["nom_ld"],
            position=None,
        )
    await integration_db_session.commit()

    payloads = {key: _sync_payload_without_position(key) for key in keys}
    # First key changed since the last sync, the two others are identical and
    # the last two keys are unknown locally (→ update, unchanged, inserts).
    payloads[keys[0]] = {**payloads[keys[0]], "numero": 77}

    executed: list[tuple[str, int]] = []

    def _record(conn, cursor, statement, parameters, context, executemany):
        param_count = len(parameters) if isinstance(parameters, dict) else 0
        executed.append((statement, param_count))

    event.listen(integration_engine.sync_engine, "before_cursor_execute", _record)
    try:
        inserted, updated, unchanged = await adresse_service._upsert_adresses(
            integration_db_session, payloads
        )
    finally:
        event.remove(integration_engine.sync_engine, "before_cursor_execute", _record)
    await integration_db_session.commit()

    assert (inserted, updated, unchanged) == (2, 1, 2)

    # The lookup was chunked: 3 SELECT statements of ≤ 2 bound keys each,
    # followed by a single upsert batch. No statement may exceed the
    # PostgreSQL bind-parameter limit.
    lookups = [(sql, n) for sql, n in executed if "FROM adresse" in sql]
    assert len(lookups) == 3
    assert all(n <= 2 for _, n in lookups)
    assert all(n < 65535 for _, n in executed)

    # Every key was processed: new rows inserted, changed row updated.
    for key in keys:
        row = (
            await integration_db_session.execute(
                select(Adresse.numero).where(Adresse.cle_interop_ban == key)
            )
        ).one_or_none()
        assert row is not None, f"missing row for {key}"
    changed_row = (
        await integration_db_session.execute(
            select(Adresse.numero).where(Adresse.cle_interop_ban == keys[0])
        )
    ).one()
    assert changed_row.numero == 77


@pytest.mark.asyncio
async def test_sync_refreshes_referenced_and_prunes_stale_unreferenced(
    integration_db_session: AsyncSession,
):
    """GIVEN referenced addresses (site + batiment), a stale unreferenced
    address and a recent unreferenced address
    WHEN sync_adresses runs (API fetch mocked)
    THEN referenced rows are refreshed from the referentiel, the stale unreferenced
    row is deleted, the recent one is kept (grace window)."""
    # A site and a batiment, each referencing their own address.
    site = await SiteFactory.create(session=integration_db_session)
    batiment = await BatimentFactory.create(session=integration_db_session, site=site)
    site_key = site.adresse_principale_id
    batiment_key = batiment.adresse_principale_id
    assert site_key != batiment_key

    # Stale + recent addresses that nothing references.
    stale = await AdresseFactory.create(session=integration_db_session)
    recent = await AdresseFactory.create(session=integration_db_session)

    # Backdate the referenced rows too: they must survive the cleanup purely
    # because they are referenced (not because they are recent).
    await _make_stale(integration_db_session, site_key)
    await _make_stale(integration_db_session, batiment_key)
    await _make_stale(integration_db_session, stale.cle_interop_ban)

    def _fake_fetch(*, cle_interop_bans, **kwargs):
        return {key: _referentiel_payload(key) for key in cle_interop_bans}

    with patch(
        "app.services.adresse.fetch_adresses_data",
        AsyncMock(side_effect=_fake_fetch),
    ):
        result = await adresse_service.sync_adresses(integration_db_session)

    assert result["referenced_total"] == 2
    assert result["fetched"] == 2
    assert result["inserted"] == 0
    assert result["updated"] == 2
    assert result["unchanged"] == 0
    assert result["missing_from_referentiel"] == 0
    assert result["deleted_unreferenced"] == 1

    # The upsert wrote through Core statements; read the committed rows back
    # with fresh queries (bypassing the ORM identity map cache).
    site_row = (
        await integration_db_session.execute(
            select(Adresse.nom_voie, Adresse.numero).where(
                Adresse.cle_interop_ban == site_key
            )
        )
    ).one()
    assert site_row.nom_voie == "Rue Synchronisee"
    assert site_row.numero == 42

    batiment_row = (
        await integration_db_session.execute(
            select(Adresse.nom_voie).where(Adresse.cle_interop_ban == batiment_key)
        )
    ).one()
    assert batiment_row.nom_voie == "Rue Synchronisee"

    # The stale unreferenced row is gone; the recent one survived the grace.
    stale_row = (
        await integration_db_session.execute(
            select(Adresse.cle_interop_ban).where(
                Adresse.cle_interop_ban == stale.cle_interop_ban
            )
        )
    ).first()
    assert stale_row is None
    recent_row = (
        await integration_db_session.execute(
            select(Adresse.cle_interop_ban).where(
                Adresse.cle_interop_ban == recent.cle_interop_ban
            )
        )
    ).first()
    assert recent_row is not None


@pytest.mark.asyncio
async def test_sync_keeps_referenced_address_unknown_to_the_referentiel(
    integration_db_session: AsyncSession,
):
    """GIVEN a referenced address the referentiel no longer knows
    WHEN sync_adresses runs
    THEN the local row is kept (still referenced) and reported as missing."""
    site = await SiteFactory.create(session=integration_db_session)
    site_key = site.adresse_principale_id

    with patch(
        "app.services.adresse.fetch_adresses_data",
        AsyncMock(return_value={}),  # the referentiel returns nothing for it
    ):
        result = await adresse_service.sync_adresses(integration_db_session)

    assert result["referenced_total"] == 1
    assert result["fetched"] == 0
    assert result["missing_from_referentiel"] == 1
    assert result["deleted_unreferenced"] == 0

    # The row still exists: it keeps the site's foreign key valid.
    adresse = await integration_db_session.get(Adresse, site_key)
    assert adresse is not None


@pytest.mark.asyncio
async def test_sync_keeps_address_referenced_by_armoire_only(
    integration_db_session: AsyncSession,
):
    """GIVEN a stale address referenced only by a public lighting armoire
    WHEN sync_adresses runs
    THEN the address is refreshed as a referenced one and never pruned (the
    RESTRICT foreign key would otherwise abort the cleanup)."""
    op = await OrganismePublicFactory.create(session=integration_db_session)
    adresse = await AdresseFactory.create(session=integration_db_session)
    key = adresse.cle_interop_ban
    integration_db_session.add(
        ArmoireEclairage(op_id=op.id, nom="Armoire", adresse_principale_id=key)
    )
    await integration_db_session.commit()
    await _make_stale(integration_db_session, key)

    with patch(
        "app.services.adresse.fetch_adresses_data",
        AsyncMock(return_value={key: _referentiel_payload(key)}),
    ):
        result = await adresse_service.sync_adresses(integration_db_session)

    assert result["referenced_total"] == 1
    assert result["deleted_unreferenced"] == 0
    integration_db_session.expire_all()
    assert await integration_db_session.get(Adresse, key) is not None


@pytest.mark.asyncio
async def test_sync_with_no_references_only_prunes(
    integration_db_session: AsyncSession,
):
    """GIVEN no site/batiment at all and one stale unreferenced address
    WHEN sync_adresses runs
    THEN no API call is made and the stale row is pruned."""
    stale = await AdresseFactory.create(session=integration_db_session)
    await _make_stale(integration_db_session, stale.cle_interop_ban)

    with patch(
        "app.services.adresse.fetch_adresses_data",
        AsyncMock(),
    ) as mock_fetch:
        result = await adresse_service.sync_adresses(integration_db_session)

    assert result["referenced_total"] == 0
    assert result["fetched"] == 0
    assert result["deleted_unreferenced"] == 1
    mock_fetch.assert_not_awaited()

    integration_db_session.expire_all()
    stale_row = (
        await integration_db_session.execute(
            select(Adresse.cle_interop_ban).where(
                Adresse.cle_interop_ban == stale.cle_interop_ban
            )
        )
    ).first()
    assert stale_row is None


@pytest.mark.asyncio
async def test_sync_from_the_tables_does_not_rewrite_unchanged_rows(
    integration_db_session: AsyncSession,
):
    """GIVEN a referenced address and the same address in ``referentiel_adresse``,
    both carrying 15 decimals
    WHEN sync_adresses runs
    THEN the row is left untouched: the geometry comes back with the same
    digits, so ``_position_differs`` does not make a sync rewrite every
    referenced row."""
    lon, lat = -0.10795685163744, 47.25409352063037
    key = "BAN_SYNC_PRECISE"

    adresse = await AdresseFactory.create(
        session=integration_db_session,
        cle_interop_ban=key,
        numero=7,
        rep=None,
        nom_voie="Rue Précise",
        code_postal="75001",
        code_insee="75056",
        nom_commune="Paris",
        nom_ld=None,
        position=f"POINT ({lon} {lat})",
    )
    await SiteFactory.create(
        session=integration_db_session,
        adresse_principale=adresse,
        adresse_principale_id=key,
    )
    await integration_db_session.execute(
        text(
            "INSERT INTO referentiel_adresse"
            " (cle_interop_ban, numero, rep, nom_voie, code_postal, code_insee,"
            "  nom_commune, nom_ld, position)"
            " VALUES (:key, 7, NULL, 'Rue Précise', '75001', '75056', 'Paris',"
            "  NULL, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))"
        ),
        {"key": key, "lon": lon, "lat": lat},
    )
    await integration_db_session.commit()
    # The sync runs on a session that did not write these rows: read them back
    # from the database, as a worker would.
    integration_db_session.expire_all()

    result = await adresse_service.sync_adresses(integration_db_session)

    assert result["fetched"] == 1
    assert (result["inserted"], result["updated"], result["unchanged"]) == (0, 0, 1)
