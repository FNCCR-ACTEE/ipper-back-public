"""Integration tests for the API key management + partner sub-API.

Covers the security-critical behaviours: authentication, multi-territory
confinement (incl. global / LV2 scopes), scope checks, revocation/expiry, and
the OP-admin / super-admin management authorization.
"""

from datetime import UTC, date, datetime, timedelta
import io
from types import SimpleNamespace
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfo

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.role import RoleEnum
from app.enums.type_op import TypeOpEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.mcp.toolbox import create_mcp_toolbox_app
from app.models.audit.activity import AuditActivity
from app.models.batiment import Batiment
from app.models.consentement_collecte import ConsentementCollecte
from app.models.partner import Partner, PartnerRateLimitWindow, PartnerScope
from app.models.pdl_sync_state import PDLSyncState
from app.models.session import SessionUser
from app.models.site import Site
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse
from app.utils.api_key import generate_api_key
from app.utils.stat_periode import today_paris

from tests.factory.adresse import AdresseFactory
from tests.factory.batiment import BatimentFactory
from tests.factory.consommation_eau import ConsommationEauFactory
from tests.factory.consommation_eclairage_public import (
    ConsommationEclairagePublicFactory,
)
from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.consommation_vehicule import (
    ConsommationVehiculeFactory,
    ConsommationVehiculeZeroFactory,
)
from tests.factory.demande_acces import DemandeAccesFactory
from tests.factory.demande_creation_op import DemandeCreationOpFactory
from tests.factory.distribution_pdl import (
    DistributionPDLBatimentsFactory,
    DistributionPDLSitesFactory,
)
from tests.factory.livraison_pdl import LivraisonFactory
from tests.factory.organisme_public import OrganismePublicFactory
from tests.factory.organisme_public_parent import OrganismePublicParentFactory
from tests.factory.pdl import (
    PDLEauFactory,
    PDLElectriciteFactory,
    PDLGazNaturelFactory,
    PDLOffNetworkFactory,
)
from tests.factory.site import SiteFactory
from tests.factory.user import UserFactory
from tests.utils.api import build_api_url


def partner_url(endpoint: str) -> str:
    """Build a partner sub-app URL, e.g. "sites" -> "/api/partner/v1/sites".

    The partner data surface lives on the mounted public sub-app (``/api/partner``),
    not on the internal JWT app — hence a distinct prefix from ``build_api_url``.
    """
    return f"/api/partner/v1/{endpoint}"


async def _seed_key(
    session,
    scopes,
    *,
    ops=None,
    global_scopes=None,
    created_by=None,
    expires_at=None,
    revoked_at=None,
    rate_limit_per_min=None,
    owner_op=None,
    name="test key",
    commentaire=None,
):
    """Insert a Partner (+ PartnerScope rows) directly and return ``(full_key, orm)``.

    ``scopes`` are granted on each OP in ``ops``; ``global_scopes`` are granted
    with ``op_id`` NULL (global / LV2). ``owner_op`` makes it a collectivité key.
    """
    full_key, key_prefix, key_hash = generate_api_key("ipper")
    partner = Partner(
        name=name,
        commentaire=commentaire,
        owner_op_id=owner_op.id if owner_op is not None else None,
        key_prefix=key_prefix,
        key_hash=key_hash,
        created_by_user_id=created_by,
        expires_at=expires_at,
        revoked_at=revoked_at,
        rate_limit_per_min=rate_limit_per_min,
    )
    rows: list[PartnerScope] = []
    for op in ops or []:
        for scope in scopes:
            rows.append(PartnerScope(op_id=op.id, scope=scope))
    for scope in global_scopes or []:
        rows.append(PartnerScope(op_id=None, scope=scope))
    partner.op_scopes = rows
    session.add(partner)
    await session.commit()
    await session.refresh(partner)
    return full_key, partner


async def _make_user_client(client, app, session, roles, *, email):
    """Seed a user (for FK) and override current_user_dependency to it."""
    user = await UserFactory.create(
        session,
        email=email,
        is_active=True,
        is_pending=False,
    )
    schema = UserResponse(
        id=user.id,
        email=user.email,
        is_active=True,
        is_pending=False,
        roles=roles,
    )

    async def _override():
        yield schema

    app.dependency_overrides[current_user_dependency] = _override
    return client, user


def _auth(full_key: str) -> dict:
    return {"Authorization": f"Bearer {full_key}"}


@pytest.fixture
async def op(integration_db_session):
    return await OrganismePublicFactory.create(integration_db_session)


@pytest.fixture
async def op2(integration_db_session):
    return await OrganismePublicFactory.create(integration_db_session)


# ---------------------------------------------------------------------------
# Partner sub-app: dedicated OpenAPI / Swagger (isolated, key-only security)
# ---------------------------------------------------------------------------


class TestPartnerSubApp:
    async def test_docs_are_served(self, async_integration_client):
        """GIVEN the mounted partner sub-app
        WHEN GET /api/partner/docs
        THEN the Swagger UI is served (200)
        """
        r = await async_integration_client.get("/api/partner/docs")
        assert r.status_code == 200

    async def test_openapi_exposes_only_partner_routes_and_key_scheme(
        self, async_integration_client
    ):
        """GIVEN the partner sub-app OpenAPI schema
        WHEN it is fetched
        THEN it exposes only the partner data routes and a single API-key scheme
             (no JWT routes, no management endpoints)
        """
        r = await async_integration_client.get("/api/partner/openapi.json")
        assert r.status_code == 200
        schema = r.json()

        paths = set(schema["paths"].keys())
        assert "/v1/sites" in paths
        # No JWT/management surface leaks into the partner schema.
        assert not any("keys" in p for p in paths)
        assert not any("users" in p for p in paths)

        schemes = schema.get("components", {}).get("securitySchemes", {})
        assert list(schemes.keys()) == ["PartnerApiKey"]
        assert schemes["PartnerApiKey"]["scheme"] == "bearer"


# ---------------------------------------------------------------------------
# Partner sub-API: audit trail
# ---------------------------------------------------------------------------


class TestPartnerAuditTrail:
    """The parent app audits partner traffic exactly once, write included.

    The partner sub-app is mounted under the audited main app; registering a
    second AuditHttpMiddleware on the sub-app wrote two rows per request (the
    import POST being the first write endpoint there).
    """

    async def test_one_audit_row_per_partner_request(
        self, async_integration_client, integration_db_session, monkeypatch
    ):
        """
        GIVEN audit enabled and a key holding read + import scopes
        WHEN one partner read and one partner import are performed
        THEN exactly one audit row per request is written, attributed to the key
        """
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        from app.core.settings import get_audit_settings
        from app.models.audit.http import AuditHttpLog

        real_settings = get_audit_settings()

        @asynccontextmanager
        async def _session_factory():
            yield integration_db_session

        monkeypatch.setattr(
            "app.middlewares.audit.db",
            SimpleNamespace(session_factory=_session_factory),
        )
        monkeypatch.setattr(
            "app.middlewares.audit.get_audit_settings",
            lambda: real_settings.model_copy(update={"sql_http_logs": True}),
        )

        op = await OrganismePublicFactory.create(integration_db_session)
        await integration_db_session.commit()
        full_key, key = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read", "administration:write"],
        )

        read = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(full_key)
        )
        imported = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(CSV_HEADER + f"B;{op.id};S;SRC;1 Rue X;75001\n"),
            headers=_auth(full_key),
        )

        assert read.status_code == 200
        assert imported.status_code == 200

        rows = (
            (
                await integration_db_session.execute(
                    select(AuditHttpLog).where(AuditHttpLog.partner_key_id == key.id)
                )
            )
            .scalars()
            .all()
        )
        assert sorted((row.method, row.path) for row in rows) == [
            ("GET", "/api/partner/v1/sites"),
            ("POST", "/api/partner/v1/sites/import"),
        ]
        import_row = next(row for row in rows if row.method == "POST")
        assert import_row.status_code == 200
        assert import_row.request_body["_content_type"].startswith("multipart/")


# ---------------------------------------------------------------------------
# Partner sub-API: authentication
# ---------------------------------------------------------------------------


class TestPartnerAuthentication:
    async def test_missing_key_returns_401(self, async_integration_client):
        r = await async_integration_client.get(
            partner_url("sites"), params={"opId": "123456789"}
        )
        assert r.status_code == 401

    async def test_unknown_key_returns_401(self, async_integration_client):
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": "123456789"},
            headers=_auth("ipper_deadbeef_unknown"),
        )
        assert r.status_code == 401

    async def test_revoked_key_returns_401(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            revoked_at=datetime.now(UTC),
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 401

    async def test_expired_key_returns_401(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 401


# ---------------------------------------------------------------------------
# Partner sub-API: authorization (scope + multi-territory confinement)
# ---------------------------------------------------------------------------


class TestPartnerAuthorization:
    async def test_valid_key_lists_sites_empty(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 200
        assert r.json()["total"] == 0

    async def test_missing_scope_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(
            integration_db_session, ["energies_pdl:read"], ops=[op]
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 403

    async def test_op_outside_territory_set_returns_403(
        self, async_integration_client, integration_db_session, op, op2
    ):
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op2.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 403

    async def test_multi_territory_key_allows_each_op(
        self, async_integration_client, integration_db_session, op, op2
    ):
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op, op2]
        )
        for target in (op, op2):
            r = await async_integration_client.get(
                partner_url("sites"),
                params={"opId": target.id},
                headers=_auth(full_key),
            )
            assert r.status_code == 200

    async def test_global_scope_key_allows_any_op(
        self, async_integration_client, integration_db_session, op
    ):
        # A key with a global scope (op_id NULL) reaches any OP (LV2).
        full_key, _ = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read"],
        )
        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# Partner sub-API: vehicle fleet & public lighting
# ---------------------------------------------------------------------------


class TestPartnerConsommationsVehicules:
    """GET /consommations-vehicules — raw fleet data, confined by scope."""

    async def test_key_with_fleet_scope_reads_its_op_data_only(
        self, async_integration_client, integration_db_session, op, op2
    ):
        """
        GIVEN fleet consumptions on two OPs and a key carrying
              flotte_vehicules:read on the first one only
        WHEN listing the consumptions of the first OP
        THEN the stored values come back unchanged, most recent year first,
             and none of the second OP's rows leak in
        """
        await ConsommationVehiculeFactory.create(
            integration_db_session, op_id=op.id, annee=2023
        )
        await ConsommationVehiculeFactory.create(
            integration_db_session,
            op_id=op.id,
            annee=2024,
            diesel_valeur=1500.0,
            diesel_nombre_vehicules=12,
        )
        await ConsommationVehiculeFactory.create(
            integration_db_session, op_id=op2.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["flotte_vehicules:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 2
        assert [item["annee"] for item in body["items"]] == [2024, 2023]
        assert {item["opId"] for item in body["items"]} == {op.id}
        latest = body["items"][0]
        assert latest["diesel"]["valeur"] == 1500.0
        assert latest["diesel"]["nombreVehicules"] == 12
        assert set(latest) >= {"essence", "diesel", "gaz", "electrique"}

    async def test_year_filter_returns_that_year_or_nothing(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN one fleet consumption row for 2024
        WHEN filtering on 2024 then on 2022
        THEN the first call returns that single row and the second an empty list
        """
        await ConsommationVehiculeFactory.create(
            integration_db_session, op_id=op.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["flotte_vehicules:read"], ops=[op]
        )

        hit = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op.id, "annee": 2024},
            headers=_auth(full_key),
        )
        miss = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op.id, "annee": 2022},
            headers=_auth(full_key),
        )

        assert hit.status_code == 200
        assert [item["annee"] for item in hit.json()["items"]] == [2024]
        assert miss.status_code == 200
        assert miss.json() == {"items": [], "total": 0}

    async def test_key_without_fleet_scope_gets_403(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key carrying every read scope but flotte_vehicules:read
        WHEN listing the fleet consumptions of its own OP
        THEN the API answers 403
        """
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read", "energies_pdl:read", "eclairage_public:read"],
            ops=[op],
        )

        r = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 403

    async def test_op_outside_the_key_reach_gets_403(
        self, async_integration_client, integration_db_session, op, op2
    ):
        """
        GIVEN a key carrying flotte_vehicules:read on one OP
        WHEN asking for another OP's fleet consumptions
        THEN the API answers 403 and returns no data
        """
        await ConsommationVehiculeFactory.create(
            integration_db_session, op_id=op2.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["flotte_vehicules:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op2.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 403
        assert "items" not in r.json()

    async def test_global_scope_key_reads_any_op(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a « tous les OP » key carrying flotte_vehicules:read globally
        WHEN listing the fleet consumptions of any OP
        THEN the API answers 200
        """
        await ConsommationVehiculeFactory.create(
            integration_db_session, op_id=op.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["flotte_vehicules:read"]
        )

        r = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        assert r.json()["total"] == 1

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            ({"opId": "999999999"}, 422),
            ({"opId": "{op}", "annee": "deux-mille"}, 422),
            ({}, 422),
        ],
        ids=["unknown-op", "invalid-year", "missing-op"],
    )
    async def test_bad_request_parameters(
        self, async_integration_client, integration_db_session, op, params, expected
    ):
        """
        GIVEN a global key carrying flotte_vehicules:read
        WHEN asking with an unknown opId, a non-numeric year, or no opId at all
        THEN the API answers 422 every time: an OP referenced by a query
             parameter is validated like any other parameter (404 is kept for
             path ids), as the documentation states
        """
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["flotte_vehicules:read"]
        )
        params = {k: v.format(op=op.id) for k, v in params.items()}

        r = await async_integration_client.get(
            partner_url("consommations-vehicules"),
            params=params,
            headers=_auth(full_key),
        )

        assert r.status_code == expected, r.text


class TestPartnerConsommationsEclairagePublic:
    """GET /consommations-eclairage-public — raw lighting data, confined by scope."""

    async def test_key_with_lighting_scope_reads_its_op_data_only(
        self, async_integration_client, integration_db_session, op, op2
    ):
        """
        GIVEN lighting consumptions on two OPs and a key carrying
              eclairage_public:read on the first one only
        WHEN listing the consumptions of the first OP
        THEN the stored values come back unchanged and the second OP's rows
             are absent
        """
        await ConsommationEclairagePublicFactory.create(
            integration_db_session,
            op_id=op.id,
            annee=2024,
            nombre_points_lumineux=150,
            donnee_points_lumineux=250.5,
        )
        await ConsommationEclairagePublicFactory.create(
            integration_db_session, op_id=op2.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["eclairage_public:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["opId"] == op.id
        assert item["annee"] == 2024
        assert item["nombrePointsLumineux"] == 150
        assert item["donneePointsLumineux"] == 250.5

    async def test_year_filter_returns_that_year_or_nothing(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN one lighting consumption row for 2024
        WHEN filtering on 2024 then on 2022
        THEN the first call returns that single row and the second an empty list
        """
        await ConsommationEclairagePublicFactory.create(
            integration_db_session, op_id=op.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["eclairage_public:read"], ops=[op]
        )

        hit = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params={"opId": op.id, "annee": 2024},
            headers=_auth(full_key),
        )
        miss = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params={"opId": op.id, "annee": 2022},
            headers=_auth(full_key),
        )

        assert hit.status_code == 200
        assert [item["annee"] for item in hit.json()["items"]] == [2024]
        assert miss.status_code == 200
        assert miss.json() == {"items": [], "total": 0}

    async def test_key_without_lighting_scope_gets_403(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key carrying every read scope but eclairage_public:read
        WHEN listing the lighting consumptions of its own OP
        THEN the API answers 403
        """
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read", "energies_pdl:read", "flotte_vehicules:read"],
            ops=[op],
        )

        r = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 403

    async def test_op_outside_the_key_reach_gets_403(
        self, async_integration_client, integration_db_session, op, op2
    ):
        """
        GIVEN a key carrying eclairage_public:read on one OP
        WHEN asking for another OP's lighting consumptions
        THEN the API answers 403 and returns no data
        """
        await ConsommationEclairagePublicFactory.create(
            integration_db_session, op_id=op2.id, annee=2024
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["eclairage_public:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params={"opId": op2.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 403
        assert "items" not in r.json()

    @pytest.mark.parametrize(
        ("params", "expected"),
        [
            ({"opId": "999999999"}, 422),
            ({"opId": "{op}", "annee": "deux-mille"}, 422),
            ({}, 422),
        ],
        ids=["unknown-op", "invalid-year", "missing-op"],
    )
    async def test_bad_request_parameters(
        self, async_integration_client, integration_db_session, op, params, expected
    ):
        """
        GIVEN a global key carrying eclairage_public:read
        WHEN asking with an unknown opId, a non-numeric year, or no opId at all
        THEN the API answers 422 every time: an OP referenced by a query
             parameter is validated like any other parameter (404 is kept for
             path ids), as the documentation states
        """
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["eclairage_public:read"]
        )
        params = {k: v.format(op=op.id) for k, v in params.items()}

        r = await async_integration_client.get(
            partner_url("consommations-eclairage-public"),
            params=params,
            headers=_auth(full_key),
        )

        assert r.status_code == expected, r.text


# ---------------------------------------------------------------------------
# Partner sub-API: GET /me
# ---------------------------------------------------------------------------


class TestPartnerMe:
    """GET /me — the key describes itself, never its secret."""

    async def test_global_internal_key_describes_itself_without_listing_ops(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN an internal « tous les OP » key with two global scopes and no expiry
        WHEN calling GET /me
        THEN it returns its name, prefix, usage, data families with their mode,
             a global reach with an empty OP list and a null expiry
        """
        full_key, partner = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read", "administration:write"],
            name="Outil national",
        )

        r = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        assert r.json() == {
            "nom": "Outil national",
            "prefixe": partner.key_prefix,
            "usage": "interne",
            "portee": "tous_les_op",
            "donnees": [
                {"donnee": "sites_batiments", "mode": "read"},
                {"donnee": "administration", "mode": "write"},
            ],
            "ops": [],
            "expiresAt": None,
        }

    async def test_collectivite_key_lists_its_op_and_expiry(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a collectivité key owned by an OP, confined to it, expiring in a year
        WHEN calling GET /me
        THEN it reports the collectivité usage, the chosen-OPs reach with that
             OP's SIREN and name, and the expiry date
        """
        expires_at = datetime(2027, 6, 30, 12, 0, tzinfo=UTC)
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read", "energies_pdl:read"],
            ops=[op],
            owner_op=op,
            expires_at=expires_at,
        )

        r = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        body = r.json()
        assert body["usage"] == "collectivite"
        assert body["portee"] == "op_choisis"
        assert body["ops"] == [{"siren": op.id, "nom": op.nom}]
        assert body["donnees"] == [
            {"donnee": "sites_batiments", "mode": "read"},
            {"donnee": "energies_pdl", "mode": "read"},
        ]
        assert datetime.fromisoformat(body["expiresAt"]) == expires_at

    async def test_me_never_exposes_the_secret(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a valid key
        WHEN calling GET /me
        THEN neither the full key nor its hash nor any secret-like field appears
             in the response
        """
        full_key, partner = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        assert full_key not in r.text
        assert partner.key_hash not in r.text
        assert not {"key", "keyHash", "secret", "id", "commentaire"} & set(r.json())

    @pytest.mark.parametrize(
        ("revoked_at", "expires_at"),
        [
            (datetime.now(UTC), None),
            (None, datetime.now(UTC) - timedelta(seconds=1)),
        ],
        ids=["revoked", "expired"],
    )
    async def test_revoked_or_expired_key_gets_401(
        self,
        async_integration_client,
        integration_db_session,
        op,
        revoked_at,
        expires_at,
    ):
        """
        GIVEN a revoked key, then an expired one
        WHEN calling GET /me
        THEN the API answers 401 like on any other route
        """
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            revoked_at=revoked_at,
            expires_at=expires_at,
        )

        r = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert r.status_code == 401


# ---------------------------------------------------------------------------
# Partner batiments/usages — referentiel
# ---------------------------------------------------------------------------


class TestPartnerUsages:
    """GET /batiments/usages — static referentiel, no OP scoping."""

    async def test_global_scope_key_lists_every_usage(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a key carrying a global sites_batiments:read scope
        WHEN listing the usages
        THEN every enum member is returned with its label and display tokens
        """
        full_key, _ = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read"],
        )

        r = await async_integration_client.get(
            partner_url("batiments/usages"), headers=_auth(full_key)
        )

        assert r.status_code == 200, r.content
        body = r.json()
        assert body["total"] == len(UsageBatimentEnum)
        assert {item["id"] for item in body["items"]} == {
            usage.value for usage in UsageBatimentEnum
        }
        assert {
            "id": "administratif",
            "libelle": "Administratif et bureaux",
            "icone": "admin_office",
            "couleur": "other-light-wood",
        } in body["items"]
        assert {
            "id": "commerce",
            "libelle": "Commerce",
            "icone": "shop",
            "couleur": "signal-error-70",
        } in body["items"]
        assert {
            "id": "etablissements_sanitaires",
            "libelle": "Établissement sanitaire (dont hôpitaux)",
            "icone": "medical_services",
            "couleur": "other-sunset",
        } in body["items"]

    async def test_per_op_key_lists_every_usage(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key carrying sites_batiments:read on a single OP
        WHEN listing the building usages
        THEN the referentiel is served: it carries no OP data, a key that can
             read sites anywhere needs it to decode ``usagePrincipal``
        """
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("batiments/usages"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        assert r.json()["total"] == len(UsageBatimentEnum)

    async def test_key_without_sites_scope_is_denied(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key carrying energies_pdl:read only
        WHEN listing the building usages
        THEN the API answers 403
        """
        full_key, _ = await _seed_key(
            integration_db_session, ["energies_pdl:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("batiments/usages"), headers=_auth(full_key)
        )

        assert r.status_code == 403

    async def test_missing_key_returns_401(self, async_integration_client):
        """
        GIVEN no API key
        WHEN listing the usages
        THEN the route answers 401
        """
        r = await async_integration_client.get(partner_url("batiments/usages"))

        assert r.status_code == 401


# ---------------------------------------------------------------------------
# Partner sites/batiments — includeEmprises toggle
# ---------------------------------------------------------------------------


class TestPartnerSitesBatimentsExport:
    """``includeEmprises`` toggle on the partner ``/sites`` and ``/batiments`` endpoints."""

    async def test_sites_include_emprises_false_omits_emprise(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN an OP with a site
        WHEN GET /sites?opId=...&includeEmprises=false
        THEN the site item is returned without an emprise key
        """
        await SiteFactory.create(session=integration_db_session, op=op)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id, "includeEmprises": "false"},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert "emprise" not in body["items"][0]

    async def test_sites_default_keeps_emprise(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN an OP with a site
        WHEN GET /sites?opId=... without includeEmprises (default true)
        THEN the site item keeps its emprise (backward-compatible)
        """
        await SiteFactory.create(session=integration_db_session, op=op)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        item = r.json()["items"][0]
        assert item["emprise"] is not None
        assert item["emprise"]["type"] == "MultiPolygon"

    async def test_batiments_include_emprises_false_omits_emprise(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /batiments?siteId=...&includeEmprises=false
        THEN the bâtiment item is returned without an emprise key
        """
        site = await SiteFactory.create(session=integration_db_session, op=op)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site
        )
        for siren in {batiment.siren_proprietaire, batiment.siren_occupant} - {None}:
            await OrganismePublicFactory.create(
                session=integration_db_session, id=siren, nom="Referentiel Partner"
            )
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("batiments"),
            params={"siteId": str(site.id), "includeEmprises": "false"},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        assert "emprise" not in body["items"][0]
        # BatimentSimpleResponse porte aussi la raison sociale (IS-1963).
        assert body["items"][0]["raisonSocialeProprietaire"] == "Referentiel Partner"

    async def test_batiments_default_keeps_emprise(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /batiments?siteId=... without includeEmprises (default true)
        THEN the bâtiment item keeps its emprise (backward-compatible)
        """
        site = await SiteFactory.create(session=integration_db_session, op=op)
        batiment = await BatimentFactory.create(
            session=integration_db_session, site=site
        )
        # Raison sociale résolue depuis organisme_public.nom (IS-1963).
        for siren in {batiment.siren_proprietaire, batiment.siren_occupant} - {None}:
            await OrganismePublicFactory.create(
                session=integration_db_session, id=siren, nom="Referentiel Partner"
            )
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("batiments"),
            params={"siteId": str(site.id)},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        item = r.json()["items"][0]
        assert item["emprise"] is not None
        assert item["emprise"]["type"] == "MultiPolygon"
        assert item["raisonSocialeProprietaire"] == "Referentiel Partner"
        assert item["raisonSocialeOccupant"] == "Referentiel Partner"

    async def test_sites_without_batiments_omits_batiments_key(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /sites?opId=... without withBatiments (default false)
        THEN the site item has no batiments key (backward-compatible)
        """
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await BatimentFactory.create(session=integration_db_session, site=site)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        item = r.json()["items"][0]
        assert "batiments" not in item

    async def test_sites_with_batiments_embeds_batiments_with_emprises(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /sites?opId=...&withBatiments=true (default emprises)
        THEN the site item embeds its batiments, each keeping its emprise
        """
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await BatimentFactory.create(session=integration_db_session, site=site)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={"opId": op.id, "withBatiments": "true"},
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        item = r.json()["items"][0]
        assert item["emprise"] is not None
        assert len(item["batiments"]) == 1
        assert item["batiments"][0]["emprise"] is not None
        assert item["batiments"][0]["emprise"]["type"] == "MultiPolygon"

    async def test_sites_with_batiments_without_emprises_omits_all_emprises(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a bâtiment
        WHEN GET /sites?opId=...&withBatiments=true&includeEmprises=false
        THEN the site item embeds its batiments, and neither the site nor its
             batiments carry an emprise key
        """
        site = await SiteFactory.create(session=integration_db_session, op=op)
        await BatimentFactory.create(session=integration_db_session, site=site)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={
                "opId": op.id,
                "withBatiments": "true",
                "includeEmprises": "false",
            },
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        item = r.json()["items"][0]
        assert "emprise" not in item
        assert len(item["batiments"]) == 1
        assert "emprise" not in item["batiments"][0]


# ---------------------------------------------------------------------------
# Partner sub-API: site import (the single write endpoint)
# ---------------------------------------------------------------------------


CSV_HEADER = (
    "batiment_nom;siren;site_nom;site_source_id;site_adresse;site_code_postal\n"
)


class TestPartnerSitesPdlMasking:
    """GET /sites and GET /sites/{id} — PDL identifiers follow the energies_pdl scope.

    Both routes only require ``sites_batiments:read``; the ``pdls`` list they
    embed is emptied unless the key also holds ``energies_pdl:read`` on the
    site's OP (or globally). The rest of the response is unchanged.
    """

    @staticmethod
    async def _site_with_pdl(db, op):
        site = await SiteFactory.create(db, op=op)
        pdl = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(db, pdl=pdl, site=site)
        return site, pdl

    @pytest.mark.parametrize(
        ("with_batiments", "include_emprises"),
        [("false", "true"), ("false", "false"), ("true", "true"), ("true", "false")],
    )
    async def test_list_without_pdl_scope_returns_empty_pdls(
        self,
        async_integration_client,
        integration_db_session,
        op,
        with_batiments,
        include_emprises,
    ):
        """
        GIVEN a site with a PDL and a key holding only sites_batiments:read on the OP
        WHEN GET /sites?opId=... in each response variant
        THEN the site is returned with an empty pdls list and its other fields intact
        """
        site, _ = await self._site_with_pdl(integration_db_session, op)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url("sites"),
            params={
                "opId": op.id,
                "withBatiments": with_batiments,
                "includeEmprises": include_emprises,
            },
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        body = r.json()
        assert body["total"] == 1
        item = body["items"][0]
        assert item["id"] == str(site.id)
        assert item["nom"] == site.nom
        assert item["pdls"] == []

    async def test_list_with_pdl_scope_returns_identifiers(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a PDL and a key holding sites_batiments:read and
              energies_pdl:read on the OP
        WHEN GET /sites?opId=...
        THEN the site carries the PDL identifier
        """
        _, pdl = await self._site_with_pdl(integration_db_session, op)
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read", "energies_pdl:read"],
            ops=[op],
        )

        r = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(full_key)
        )

        assert r.status_code == 200
        pdls = r.json()["items"][0]["pdls"]
        assert [p["pdlIdentifier"] for p in pdls] == [pdl.pdl_identifier]

    async def test_list_with_global_pdl_scope_returns_identifiers(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a PDL and an internal key holding both scopes globally
        WHEN GET /sites?opId=...
        THEN the global energies_pdl:read scope reveals the PDL identifier
        """
        _, pdl = await self._site_with_pdl(integration_db_session, op)
        full_key, _ = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read", "energies_pdl:read"],
        )

        r = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(full_key)
        )

        assert r.status_code == 200
        pdls = r.json()["items"][0]["pdls"]
        assert [p["pdlIdentifier"] for p in pdls] == [pdl.pdl_identifier]

    async def test_list_with_pdl_scope_on_another_op_returns_empty_pdls(
        self, async_integration_client, integration_db_session, op, op2
    ):
        """
        GIVEN a site with a PDL on op, and a key holding sites_batiments:read on
              op but energies_pdl:read on op2 only
        WHEN GET /sites?opId=<op>
        THEN the PDL right on another OP does not reveal op's PDL identifiers
        """
        await self._site_with_pdl(integration_db_session, op)
        full_key, partner = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )
        partner.op_scopes.append(PartnerScope(op_id=op2.id, scope="energies_pdl:read"))
        await integration_db_session.commit()

        r = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(full_key)
        )

        assert r.status_code == 200
        assert r.json()["items"][0]["pdls"] == []

    async def test_detail_without_pdl_scope_returns_empty_pdls(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a PDL and a key holding only sites_batiments:read on the OP
        WHEN GET /sites/{id}
        THEN the detailed site has an empty pdls list and its other fields intact
        """
        site, _ = await self._site_with_pdl(integration_db_session, op)
        full_key, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await async_integration_client.get(
            partner_url(f"sites/{site.id}"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        body = r.json()
        assert body["id"] == str(site.id)
        assert body["nom"] == site.nom
        assert body["batiments"] == []
        assert body["pdls"] == []

    async def test_detail_with_pdl_scope_returns_identifiers(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a site with a PDL and a key holding sites_batiments:read and
              energies_pdl:read on the OP
        WHEN GET /sites/{id}
        THEN the detailed site carries the PDL identifier
        """
        site, pdl = await self._site_with_pdl(integration_db_session, op)
        full_key, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read", "energies_pdl:read"],
            ops=[op],
        )

        r = await async_integration_client.get(
            partner_url(f"sites/{site.id}"), headers=_auth(full_key)
        )

        assert r.status_code == 200
        pdls = r.json()["pdls"]
        assert [p["pdlIdentifier"] for p in pdls] == [pdl.pdl_identifier]

    async def test_openapi_documents_the_masking(self, async_integration_client):
        """
        GIVEN the partner OpenAPI schema
        WHEN the two site operations are read
        THEN each description states that pdls depends on energies_pdl:read
        """
        r = await async_integration_client.get("/api/partner/openapi.json")
        assert r.status_code == 200
        paths = r.json()["paths"]

        for path in ("/v1/sites", "/v1/sites/{site_id}"):
            description = paths[path]["get"]["description"]
            assert "energies_pdl:read" in description
            assert "`pdls`" in description


_AUTH_MODULE = "app.controllers.dependencies.partner_auth"


def _rate_limit_default(value: int):
    """Patch the default per-minute limit seen by the partner auth dependency."""
    return patch(
        f"{_AUTH_MODULE}.get_partner_key_settings",
        return_value=SimpleNamespace(default_rate_limit_per_min=value),
    )


class TestPartnerRateLimit:
    """Per-key rate limit of the partner API: 429 + Retry-After past the limit.

    The limit is the key's own ``rate_limit_per_min`` or the platform default
    (``PARTNER_KEY_DEFAULT_RATE_LIMIT_PER_MIN``), counted per key over fixed
    one-minute windows stored in Postgres.
    """

    async def test_key_over_its_limit_gets_429_with_retry_after(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a key limited to 2 requests per minute
        WHEN it calls GET /me three times within the minute
        THEN the first two succeed and the third is a 429 with a Retry-After
             header between 1 and 60 seconds
        """
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=[], rate_limit_per_min=2
        )

        first = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )
        second = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )
        third = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert (first.status_code, second.status_code) == (200, 200)
        assert third.status_code == 429
        assert third.json()["name"] == "PartnerKeyRateLimitedError"
        assert 1 <= int(third.headers["retry-after"]) <= 60

    async def test_limit_of_one_key_does_not_affect_another(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN two keys on the same OP, the first limited to 1 request per minute
        WHEN the first key is throttled
        THEN the second key still gets 200
        """
        throttled, _ = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            rate_limit_per_min=1,
        )
        other, _ = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )
        await async_integration_client.get(partner_url("me"), headers=_auth(throttled))

        blocked = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(throttled)
        )
        allowed = await async_integration_client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(other)
        )

        assert blocked.status_code == 429
        assert allowed.status_code == 200

    async def test_revoked_key_is_refused_before_counting(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a revoked key
        WHEN it calls the API
        THEN 401 is returned and no rate limit window is written for it
        """
        full_key, partner = await _seed_key(
            integration_db_session, [], revoked_at=datetime.now(UTC)
        )

        r = await async_integration_client.get(
            partner_url("me"), headers=_auth(full_key)
        )

        assert r.status_code == 401
        rows = await integration_db_session.execute(
            select(PartnerRateLimitWindow).where(
                PartnerRateLimitWindow.partner_id == partner.id
            )
        )
        assert rows.scalars().all() == []

    async def test_default_zero_disables_the_limit(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a key without its own limit and a platform default of 0
        WHEN it calls GET /me twenty times
        THEN every call succeeds
        """
        full_key, _ = await _seed_key(integration_db_session, [])

        with _rate_limit_default(0):
            codes = [
                (
                    await async_integration_client.get(
                        partner_url("me"), headers=_auth(full_key)
                    )
                ).status_code
                for _ in range(20)
            ]

        assert codes == [200] * 20

    async def test_default_applies_to_a_key_without_its_own_limit(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a key without its own limit and a platform default of 1
        WHEN it calls GET /me twice
        THEN the second call is a 429
        """
        full_key, _ = await _seed_key(integration_db_session, [])

        with _rate_limit_default(1):
            first = await async_integration_client.get(
                partner_url("me"), headers=_auth(full_key)
            )
            second = await async_integration_client.get(
                partner_url("me"), headers=_auth(full_key)
            )

        assert first.status_code == 200
        assert second.status_code == 429

    async def test_openapi_documents_the_429_everywhere(self, async_integration_client):
        """
        GIVEN the partner OpenAPI schema
        WHEN every operation is read
        THEN each declares a 429 response and the general description explains it
        """
        r = await async_integration_client.get("/api/partner/openapi.json")
        assert r.status_code == 200
        schema = r.json()

        missing = [
            f"{method.upper()} {path}"
            for path, operations in schema["paths"].items()
            for method, operation in operations.items()
            if "429" not in operation["responses"]
        ]
        assert missing == []
        assert "`429`" in schema["info"]["description"]
        assert "Retry-After" in schema["info"]["description"]

    async def test_super_admin_sets_and_resets_the_limit_of_an_internal_key(
        self, super_admin_client
    ):
        """
        GIVEN a super admin
        WHEN creating an internal key with rateLimitPerMin, then patching it,
             then resetting it to null
        THEN the value is persisted, updated and finally back to the default (null)
        """
        client, _ = super_admin_client

        created = await client.post(
            KEYS_URL,
            json={
                "name": "Clé limitée",
                "portee": "tous_les_op",
                "opIds": [],
                "scopes": ["sites_batiments:read"],
                "expiresAt": None,
                "rateLimitPerMin": 120,
            },
        )
        assert created.status_code == 201, created.text
        assert created.json()["rateLimitPerMin"] == 120
        key_id = created.json()["id"]

        patched = await client.patch(
            f"{KEYS_URL}/{key_id}", json={"rateLimitPerMin": 30}
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["rateLimitPerMin"] == 30

        reset = await client.patch(
            f"{KEYS_URL}/{key_id}", json={"rateLimitPerMin": None}
        )
        assert reset.status_code == 200, reset.text
        assert reset.json()["rateLimitPerMin"] is None

    async def test_collectivite_key_cannot_carry_its_own_limit(
        self, super_admin_client, op
    ):
        """
        GIVEN a collectivité key payload with rateLimitPerMin
        WHEN a super admin creates it
        THEN 422: a collectivité key always takes the platform default
        """
        client, _ = super_admin_client

        r = await client.post(
            KEYS_URL,
            json={
                "name": "Outil de la collectivité",
                "ownerOpId": op.id,
                "scopes": ["sites_batiments:read"],
                "expiresAt": (datetime.now(UTC) + timedelta(days=180)).isoformat(),
                "rateLimitPerMin": 10,
            },
        )

        assert r.status_code == 422
        assert "rateLimitPerMin" in r.text


def _csv_upload(content: str) -> dict:
    """Build the multipart payload of POST /sites/import."""
    return {"file": ("test.csv", io.BytesIO(content.encode("utf-8")), "text/csv")}


class TestPartnerSiteImport:
    """POST /api/partner/v1/sites/import — API-key counterpart of the JWT import.

    Same inputs, outputs and behaviour as ``POST /api/v1/sites/import``; only
    the auth layer differs (global ``administration:write`` scope).
    """

    async def test_missing_key_returns_401(self, async_integration_client):
        """
        GIVEN no API key
        WHEN POST /api/partner/v1/sites/import
        THEN 401
        """
        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(CSV_HEADER + "B;123456789;S;SRC;1 Rue X;75001\n"),
        )

        assert r.status_code == 401

    async def test_read_only_key_returns_403(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a read-only (global) key
        WHEN POST /api/partner/v1/sites/import
        THEN 403 (the import needs administration:write)
        """
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["sites_batiments:read"]
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(CSV_HEADER + "B;123456789;S;SRC;1 Rue X;75001\n"),
            headers=_auth(full_key),
        )

        assert r.status_code == 403

    async def test_op_scoped_administration_write_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key carrying administration:write on a single OP only
        WHEN POST /api/partner/v1/sites/import (a platform-wide endpoint)
        THEN 403: the scope must be granted globally
        """
        full_key, _ = await _seed_key(
            integration_db_session, ["administration:write"], ops=[op]
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(CSV_HEADER + f"B;{op.id};S;SRC;1 Rue X;75001\n"),
            headers=_auth(full_key),
        )

        assert r.status_code == 403

    async def test_global_administration_write_imports_sites_and_batiments(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN an OP and a key with the global administration:write scope
        WHEN POST /api/partner/v1/sites/import with a CSV for that OP
        THEN the JWT import response shape is returned and the rows are created
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Partner Import OP", id="987654321"
        )
        await integration_db_session.commit()
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["administration:write"]
        )

        csv_content = (
            CSV_HEADER
            + "Bâtiment A;987654321;École Partenaire;SRC_A;1 Rue de la Mairie;75001\n"
            + "Bâtiment B;987654321;École Partenaire;SRC_B;1 Rue de la Mairie;75001\n"
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(csv_content),
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        data = r.json()
        # Same response contract as POST /api/v1/sites/import.
        assert set(data) == {
            "opsTraites",
            "sitesCrees",
            "batimentsCrees",
            "sitesSupprimes",
            "batimentsSupprimes",
            "pdlsCrees",
            "pdlsSupprimes",
            "details",
            "opsEnErreur",
            "avertissements",
        }
        assert data["opsTraites"] == 1
        assert data["sitesCrees"] == 1
        assert data["batimentsCrees"] == 2
        assert data["details"][0]["opId"] == "987654321"

        sites = (
            (
                await integration_db_session.execute(
                    select(Site).where(Site.op_id == "987654321")
                )
            )
            .scalars()
            .all()
        )
        assert len(sites) == 1
        assert sites[0].nom == "École Partenaire"

        batiments = (
            (
                await integration_db_session.execute(
                    select(Batiment).where(Batiment.site_id == sites[0].id)
                )
            )
            .scalars()
            .all()
        )
        assert len(batiments) == 2

    async def test_import_replaces_existing_data(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN an OP already holding a site
        WHEN POST /api/partner/v1/sites/import with a CSV for that OP
        THEN the previous data is replaced (delete-all then insert, like the JWT route)
        """
        await SiteFactory.create(session=integration_db_session, op=op)
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["administration:write"]
        )

        csv_content = (
            CSV_HEADER + f"Bâtiment A;{op.id};Site Partenaire;SRC_A;1 Rue Neuve;75001\n"
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(csv_content),
            headers=_auth(full_key),
        )

        assert r.status_code == 200
        data = r.json()
        assert data["sitesCrees"] == 1
        assert data["sitesSupprimes"] == 1

        sites = (
            (
                await integration_db_session.execute(
                    select(Site).where(Site.op_id == op.id)
                )
            )
            .scalars()
            .all()
        )
        assert [site.nom for site in sites] == ["Site Partenaire"]

    async def test_missing_required_columns_returns_422(
        self, async_integration_client, integration_db_session
    ):
        """
        GIVEN a CSV missing required columns
        WHEN POST /api/partner/v1/sites/import
        THEN 422 with the same error as the JWT route
        """
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["administration:write"]
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload("batiment_nom;siren\nBâtiment A;123456789\n"),
            headers=_auth(full_key),
        )

        assert r.status_code == 422
        body = r.json()
        assert body["name"] == "SiteImportValidationError"
        assert "Colonnes obligatoires manquantes" in body["message"]

    async def test_oversized_file_returns_422_without_touching_the_data(
        self, async_integration_client, integration_db_session, op, monkeypatch
    ):
        """
        GIVEN an upload over the shared size budget
        WHEN POST /api/partner/v1/sites/import
        THEN 422 with the size error and the existing data is left untouched
        """
        from app.services import site_import as site_import_module

        monkeypatch.setattr(site_import_module, "SITE_IMPORT_FICHIER_MAX_OCTETS", 10)
        site = await SiteFactory.create(session=integration_db_session, op=op)
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["administration:write"]
        )

        r = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(CSV_HEADER + f"B;{op.id};S;SRC;1 Rue X;75001\n"),
            headers=_auth(full_key),
        )

        assert r.status_code == 422
        body = r.json()
        assert body["name"] == "SiteImportValidationError"
        assert "Fichier trop volumineux" in body["message"]

        remaining = (
            (
                await integration_db_session.execute(
                    select(Site).where(Site.op_id == op.id)
                )
            )
            .scalars()
            .all()
        )
        assert [row.id for row in remaining] == [site.id]

    async def test_same_response_as_the_jwt_route(
        self, async_integration_client, super_admin_client, integration_db_session
    ):
        """
        GIVEN the same CSV imported once through the JWT route and once through
             the partner route (one OP each, so both start from a clean slate)
        WHEN both responses are compared
        THEN they are identical (only the target SIREN differs)
        """
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="JWT OP", id="111111111"
        )
        await OrganismePublicFactory.create(
            session=integration_db_session, nom="Partner OP", id="222222222"
        )
        await integration_db_session.commit()
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["administration:write"]
        )
        jwt_client, _ = super_admin_client

        def csv_for(siren: str) -> str:
            return (
                CSV_HEADER
                + f"Bâtiment A;{siren};Site Test;SRC_A;1 Rue X;75001\n"
                + f"Bâtiment B;{siren};Site Test;SRC_B;1 Rue X;75001\n"
            )

        jwt_response = await jwt_client.post(
            build_api_url("sites/import"),
            files=_csv_upload(csv_for("111111111")),
        )
        partner_response = await async_integration_client.post(
            partner_url("sites/import"),
            files=_csv_upload(csv_for("222222222")),
            headers=_auth(full_key),
        )

        assert jwt_response.status_code == 200
        assert partner_response.status_code == 200
        jwt_data = jwt_response.json()
        partner_data = partner_response.json()
        assert jwt_data["details"][0]["opId"] == "111111111"
        assert partner_data["details"][0]["opId"] == "222222222"
        jwt_data["details"][0]["opId"] = "222222222"
        assert jwt_data == partner_data


# ---------------------------------------------------------------------------
# Management API — super admin (ipper_admin): internal keys
# ---------------------------------------------------------------------------


@pytest.fixture
async def super_admin_client(
    async_integration_client, integration_app, integration_db_session
):
    return await _make_user_client(
        async_integration_client,
        integration_app,
        integration_db_session,
        roles={
            "global": UserRoleDetailResponse(
                role=RoleEnum.ipper_admin, is_inherited=False, op_detail=None
            )
        },
        email="apikey-superadmin@fnccr.asso.fr",
    )


@pytest.fixture
async def op_admin_client(
    async_integration_client, integration_app, integration_db_session, op
):
    return await _make_user_client(
        async_integration_client,
        integration_app,
        integration_db_session,
        roles={
            op.id: UserRoleDetailResponse(
                role=RoleEnum.admin, is_inherited=False, op_detail=None
            )
        },
        email="apikey-opadmin@fnccr.asso.fr",
    )


@pytest.fixture
async def ipper_editor_client(
    async_integration_client, integration_app, integration_db_session
):
    return await _make_user_client(
        async_integration_client,
        integration_app,
        integration_db_session,
        roles={
            "global": UserRoleDetailResponse(
                role=RoleEnum.ipper_editor, is_inherited=False, op_detail=None
            )
        },
        email="apikey-ippereditor@fnccr.asso.fr",
    )


KEYS_URL = build_api_url("partners/keys")


class TestPartnerKeyManagementSuperAdmin:
    async def test_create_tous_les_op_then_reads_any_op(self, super_admin_client, op):
        """GIVEN a super admin
        WHEN creating an internal key reaching every OP, without expiry
        THEN the key is returned once, described flat, and reads any OP
        """
        client, user = super_admin_client

        created = await client.post(
            KEYS_URL,
            json={
                "name": "LV2",
                "commentaire": "clé de test",
                "portee": "tous_les_op",
                "scopes": ["sites_batiments:read"],
                "expiresAt": None,
            },
        )

        assert created.status_code == 201
        body = created.json()
        assert body["key"].startswith("ipper_")
        assert body["usage"] == "interne"
        assert body["portee"] == "tous_les_op"
        assert body["scopes"] == ["sites_batiments:read"]
        assert body["ops"] == []
        assert body["ownerOp"] is None
        assert body["commentaire"] == "clé de test"
        assert body["createdByUserId"] == str(user.id)
        assert body["status"] == "active"
        assert body["expiresAt"] is None

        used = await client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(body["key"])
        )
        assert used.status_code == 200

    async def test_create_op_choisis_then_listed_without_secret(
        self, super_admin_client, op, op2
    ):
        """GIVEN a super admin
        WHEN creating a key on two chosen OPs and listing internal keys
        THEN the covered OPs are named and the secret never appears in the list
        """
        client, _ = super_admin_client
        expires = (datetime.now(UTC) + timedelta(days=90)).isoformat()

        created = await client.post(
            KEYS_URL,
            json={
                "name": "Partner X",
                "portee": "op_choisis",
                "opIds": [op.id, op2.id, op.id],
                "scopes": ["energies_pdl:read"],
                "expiresAt": expires,
            },
        )

        assert created.status_code == 201
        body = created.json()
        assert body["portee"] == "op_choisis"
        assert {o["siren"] for o in body["ops"]} == {op.id, op2.id}
        assert all(o["nom"] for o in body["ops"])

        listed = await client.get(KEYS_URL, params={"usage": "interne"})

        assert listed.status_code == 200
        page = listed.json()
        assert page["total"] == len(page["items"])
        assert page["nombreActives"] >= 1
        assert any(i["id"] == body["id"] for i in page["items"])
        assert all("key" not in i for i in page["items"])

    async def test_list_filters_on_q_and_actives_only(
        self, super_admin_client, integration_db_session, op
    ):
        """GIVEN an active key named « Lauréat » and a revoked one named « Vieux »
        WHEN listing with q, then with activesOnly
        THEN only the matching keys come back while nombreActives ignores the filters
        """
        client, _ = super_admin_client
        _, active = await _seed_key(
            integration_db_session,
            [],
            global_scopes=["sites_batiments:read"],
            name="Lauréat",
        )
        _, revoked = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            name="Vieux",
            revoked_at=datetime.now(UTC),
        )

        by_name = await client.get(KEYS_URL, params={"q": "laur"})
        assert {i["id"] for i in by_name.json()["items"]} == {str(active.id)}

        by_prefix = await client.get(KEYS_URL, params={"q": revoked.key_prefix})
        assert {i["id"] for i in by_prefix.json()["items"]} == {str(revoked.id)}

        # "%" and "_" are plain characters, not LIKE wildcards: "L_ur" would
        # match « Lauréat » as a pattern. (Never search "r_a": a key prefix
        # is "ipper_" + hex, so one key in sixteen contains it literally.)
        wildcard = await client.get(KEYS_URL, params={"q": "%"})
        assert wildcard.json()["items"] == []
        underscore = await client.get(KEYS_URL, params={"q": "L_ur"})
        assert underscore.json()["items"] == []

        actives = await client.get(KEYS_URL, params={"activesOnly": "true"})
        ids = {i["id"] for i in actives.json()["items"]}
        assert str(active.id) in ids
        assert str(revoked.id) not in ids
        # nombreActives ignores the filters: with activesOnly it equals the
        # total of the same response, and the q filter matching only the
        # revoked key still counts the active one. Compared within one
        # response each, since other workers create keys concurrently.
        assert actives.json()["nombreActives"] == actives.json()["total"]
        assert by_prefix.json()["total"] == 1
        assert by_prefix.json()["nombreActives"] >= 1

    async def test_list_usage_collectivite_names_the_owner_op(
        self, super_admin_client, integration_db_session, op
    ):
        """GIVEN a key owned by an OP and an internal key
        WHEN a super admin lists the collectivité family, searching by OP name
        THEN only the OP key comes back, with its owner OP
        """
        client, _ = super_admin_client
        _, owned = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )
        await _seed_key(integration_db_session, [], global_scopes=["stats:read"])

        r = await client.get(
            KEYS_URL, params={"usage": "collectivite", "q": op.nom[:6]}
        )

        assert r.status_code == 200
        items = r.json()["items"]
        assert [i["id"] for i in items] == [str(owned.id)]
        assert items[0]["usage"] == "collectivite"
        assert items[0]["ownerOp"] == {"siren": op.id, "nom": op.nom}

    async def test_list_usage_interne_with_owner_op_is_refused(
        self, super_admin_client, op
    ):
        """GIVEN a super admin
        WHEN listing with usage=interne and ownerOpId together
        THEN 422: internal keys belong to no OP, the filters contradict each other
        """
        client, _ = super_admin_client

        r = await client.get(KEYS_URL, params={"usage": "interne", "ownerOpId": op.id})

        assert r.status_code == 422
        assert "ownerOpId" in r.text

    async def test_get_detail(self, super_admin_client, integration_db_session, op):
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            commentaire="contact : x",
        )

        r = await client.get(f"{KEYS_URL}/{key.id}")

        assert r.status_code == 200
        assert r.json()["commentaire"] == "contact : x"
        assert r.json()["ops"] == [{"siren": op.id, "nom": op.nom}]

    @pytest.mark.parametrize(
        ("payload", "error_name"),
        [
            (
                {
                    "portee": "op_choisis",
                    "opIds": ["X"],
                    "scopes": ["energies_pdl:launch"],
                },
                "PartnerKeyInvalidScopeError",
            ),
            (
                {
                    "portee": "op_choisis",
                    "opIds": ["X"],
                    "scopes": ["energies_pdl:write"],
                },
                "PartnerKeyInvalidScopeError",
            ),
            (
                {"portee": "op_choisis", "opIds": ["X"], "scopes": ["stats:read"]},
                "PartnerKeyScopeRequiresGlobalError",
            ),
            (
                {
                    "portee": "op_choisis",
                    "opIds": ["X"],
                    "scopes": ["administration:write"],
                },
                "PartnerKeyScopeRequiresGlobalError",
            ),
            ({"portee": "op_choisis", "opIds": [], "scopes": ["stats:read"]}, None),
            ({"portee": "tous_les_op", "opIds": ["X"], "scopes": ["stats:read"]}, None),
            ({"portee": "tous_les_op", "scopes": []}, None),
        ],
    )
    async def test_create_rejects_invalid_reach(
        self, super_admin_client, op, payload, error_name
    ):
        """GIVEN an invalid reach (unknown scope, global-only scope on chosen OPs,
        chosen OPs without OP, OP list with « Tous les OP », no scope)
        WHEN creating the key
        THEN it is rejected with a 422
        """
        client, _ = super_admin_client
        body = {"name": "Bad", "expiresAt": None, **payload}
        if body.get("opIds") == ["X"]:
            body["opIds"] = [op.id]

        r = await client.post(KEYS_URL, json=body)

        assert r.status_code == 422
        if error_name:
            assert r.json()["name"] == error_name

    async def test_create_rejects_an_expiry_already_past(self, super_admin_client):
        """GIVEN a super admin creating an internal key whose expiry is yesterday
        WHEN creating the key
        THEN it is rejected with a 422, like a collectivité key would be
        """
        client, _ = super_admin_client
        r = await client.post(
            KEYS_URL,
            json={
                "name": "Born expired",
                "portee": "tous_les_op",
                "scopes": ["sites_batiments:read"],
                "expiresAt": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            },
        )
        assert r.status_code == 422
        assert "dans le futur" in r.text

    async def test_create_rejects_unknown_op(self, super_admin_client):
        client, _ = super_admin_client
        r = await client.post(
            KEYS_URL,
            json={
                "name": "Ghost",
                "portee": "op_choisis",
                "opIds": ["999999999"],
                "scopes": ["sites_batiments:read"],
                "expiresAt": None,
            },
        )
        assert r.status_code == 404

    async def test_create_accepts_global_administration_write_scope(
        self, super_admin_client
    ):
        """GIVEN a super admin granting the site-import scope on every OP
        WHEN creating the key
        THEN it is accepted (the scope is part of the partner surface)
        """
        client, _ = super_admin_client
        r = await client.post(
            KEYS_URL,
            json={
                "name": "Site import",
                "portee": "tous_les_op",
                "scopes": ["administration:write"],
                "expiresAt": None,
            },
        )
        assert r.status_code == 201
        assert r.json()["scopes"] == ["administration:write"]

    async def test_patch_reach_keeping_an_existing_op_and_scope(
        self, super_admin_client, integration_db_session, op, op2
    ):
        """GIVEN an « OP choisis » key on one OP with one scope
        WHEN extending its reach to a second OP while keeping the same scope
        THEN the kept (OP, scope) pair does not collide with itself and the
             key now covers both OPs with that scope
        """
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await client.patch(
            f"{KEYS_URL}/{key.id}",
            json={
                "portee": "op_choisis",
                "opIds": [op.id, op2.id],
                "scopes": ["sites_batiments:read"],
            },
        )

        assert r.status_code == 200, r.text
        assert {o["siren"] for o in r.json()["ops"]} == {op.id, op2.id}
        assert r.json()["scopes"] == ["sites_batiments:read"]

    async def test_patch_label_comment_and_reach(
        self, super_admin_client, integration_db_session, op, op2
    ):
        """GIVEN an internal key on one OP
        WHEN a super admin renames it, comments it and widens it to every OP
        THEN the new reach is applied and the expiry is untouched
        """
        client, _ = super_admin_client
        expires = datetime.now(UTC) + timedelta(days=30)
        _, key = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            expires_at=expires,
        )

        r = await client.patch(
            f"{KEYS_URL}/{key.id}",
            json={
                "name": "Lauréat (renommée)",
                "commentaire": "nouveau contact",
                "portee": "tous_les_op",
                "scopes": ["administration:write", "sites_batiments:read"],
            },
        )

        assert r.status_code == 200
        body = r.json()
        assert body["name"] == "Lauréat (renommée)"
        assert body["commentaire"] == "nouveau contact"
        assert body["portee"] == "tous_les_op"
        assert body["scopes"] == ["administration:write", "sites_batiments:read"]
        assert body["ops"] == []
        assert datetime.fromisoformat(body["expiresAt"]) == expires

        narrowed = await client.patch(
            f"{KEYS_URL}/{key.id}",
            json={"portee": "op_choisis", "opIds": [op2.id], "scopes": ["stats:read"]},
        )
        assert narrowed.status_code == 422
        assert narrowed.json()["name"] == "PartnerKeyScopeRequiresGlobalError"

    async def test_patch_rejects_portee_without_scopes(
        self, super_admin_client, integration_db_session, op
    ):
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        r = await client.patch(f"{KEYS_URL}/{key.id}", json={"portee": "tous_les_op"})

        assert r.status_code == 422

    async def test_patch_rejects_null_name_and_lone_op_ids(
        self, super_admin_client, integration_db_session, op, op2
    ):
        """GIVEN an internal key
        WHEN a super admin nulls its name, or sends an OP list alone
        THEN both payloads are rejected with 422 and the key is untouched
        """
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], name="Lauréat"
        )

        nulled = await client.patch(f"{KEYS_URL}/{key.id}", json={"name": None})
        assert nulled.status_code == 422

        lone_ops = await client.patch(f"{KEYS_URL}/{key.id}", json={"opIds": [op2.id]})
        assert lone_ops.status_code == 422

        detail = await client.get(f"{KEYS_URL}/{key.id}")
        assert detail.json()["name"] == "Lauréat"
        assert [o["siren"] for o in detail.json()["ops"]] == [op.id]

    async def test_patch_on_a_revoked_key_is_refused(
        self, super_admin_client, integration_db_session, op
    ):
        """GIVEN a revoked internal key
        WHEN a super admin tries to rename it
        THEN the edit is refused with 409, like a second revocation
        """
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            revoked_at=datetime.now(UTC),
        )

        r = await client.patch(f"{KEYS_URL}/{key.id}", json={"name": "x"})

        assert r.status_code == 409
        assert r.json()["name"] == "PartnerKeyAlreadyRevokedError"

    async def test_super_admin_revokes_but_cannot_edit_a_collectivite_key(
        self, super_admin_client, integration_db_session, op
    ):
        """GIVEN a key owned by an OP
        WHEN a super admin tries to edit it, then revokes it
        THEN the edit is refused (403) and the revocation succeeds
        """
        client, _ = super_admin_client
        _, key = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )

        edited = await client.patch(f"{KEYS_URL}/{key.id}", json={"name": "x"})
        assert edited.status_code == 403

        revoked = await client.post(f"{KEYS_URL}/{key.id}/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"
        assert revoked.json()["usage"] == "collectivite"

    async def test_revoke_then_key_is_rejected(
        self, super_admin_client, integration_db_session, op
    ):
        client, user = super_admin_client
        full_key, key = await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            created_by=user.id,
        )
        revoked = await client.post(f"{KEYS_URL}/{key.id}/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"
        assert revoked.json()["revokedByUserId"] == str(user.id)

        again = await client.post(f"{KEYS_URL}/{key.id}/revoke")
        assert again.status_code == 409

        used = await client.get(
            partner_url("sites"), params={"opId": op.id}, headers=_auth(full_key)
        )
        assert used.status_code == 401


# ---------------------------------------------------------------------------
# Management API — OP admin: never sees internal keys, manages its OP's keys
# ---------------------------------------------------------------------------


class TestPartnerKeyManagementOpAdmin:
    async def test_op_admin_cannot_create_internal_key(self, op_admin_client, op):
        client, _ = op_admin_client
        r = await client.post(
            KEYS_URL,
            json={
                "name": "Mine",
                "portee": "op_choisis",
                "opIds": [op.id],
                "scopes": ["sites_batiments:read"],
                "expiresAt": None,
            },
        )
        assert r.status_code == 403

    async def test_op_admin_never_sees_an_internal_key_covering_own_op(
        self, op_admin_client, integration_db_session, op
    ):
        """GIVEN an internal key (Lauréat-like) covering the admin's OP
        WHEN the OP admin lists keys, asks for the internal ones, reads it,
             edits it or revokes it
        THEN the key is absent from the list, the explicit usage=interne
             filter is refused and every direct access is a 403
        """
        client, _ = op_admin_client
        _, internal = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op]
        )

        listed = await client.get(KEYS_URL)
        assert listed.status_code == 200
        assert all(i["id"] != str(internal.id) for i in listed.json()["items"])
        assert (
            await client.get(KEYS_URL, params={"usage": "interne"})
        ).status_code == 403

        assert (await client.get(f"{KEYS_URL}/{internal.id}")).status_code == 403
        assert (
            await client.patch(f"{KEYS_URL}/{internal.id}", json={"name": "x"})
        ).status_code == 403
        assert (
            await client.post(f"{KEYS_URL}/{internal.id}/revoke")
        ).status_code == 403

    async def test_op_admin_reads_the_detail_of_own_op_key_only(
        self, op_admin_client, integration_db_session, op, op2
    ):
        """GIVEN a key owned by the admin's OP and one owned by another OP
        WHEN the OP admin reads each detail
        THEN the own OP's key is returned (200) and the other one refused (403)
        """
        client, _ = op_admin_client
        _, mine = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )
        _, theirs = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op2], owner_op=op2
        )

        detail = await client.get(f"{KEYS_URL}/{mine.id}")

        assert detail.status_code == 200
        assert detail.json()["usage"] == "collectivite"
        assert detail.json()["ownerOp"]["siren"] == op.id
        assert "key" not in detail.json()
        assert (await client.get(f"{KEYS_URL}/{theirs.id}")).status_code == 403

    async def test_op_admin_lists_and_revokes_own_op_keys_only(
        self, op_admin_client, integration_db_session, op, op2
    ):
        """GIVEN a key owned by the admin's OP and one owned by another OP
        WHEN the OP admin lists and revokes
        THEN only the own OP's key is listed and revocable
        """
        client, _ = op_admin_client
        _, mine = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )
        _, theirs = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op2], owner_op=op2
        )

        listed = await client.get(KEYS_URL)
        assert listed.status_code == 200
        assert [i["id"] for i in listed.json()["items"]] == [str(mine.id)]
        assert listed.json()["nombreActives"] == 1

        assert (await client.post(f"{KEYS_URL}/{theirs.id}/revoke")).status_code == 403
        revoked = await client.post(f"{KEYS_URL}/{mine.id}/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"


# ---------------------------------------------------------------------------
# Management API — collectivité keys (minted by an OP admin for its own OP)
# ---------------------------------------------------------------------------


def _collectivite_payload(op, **overrides) -> dict:
    payload = {
        "name": "Outil de suivi énergétique",
        "commentaire": "Prestataire Y",
        "ownerOpId": op.id,
        "scopes": ["sites_batiments:read", "energies_pdl:read"],
        "expiresAt": (datetime.now(UTC) + timedelta(days=180)).isoformat(),
    }
    payload.update(overrides)
    return payload


class TestPartnerKeyManagementCollectivite:
    async def test_op_admin_creates_a_key_confined_to_own_op(
        self,
        op_admin_client,
        async_integration_client,
        integration_db_session,
        op,
        op2,
    ):
        """GIVEN an admin of an OP with a child OP
        WHEN they mint a collectivité key and the partner uses it
        THEN the key is owned by and reaches that OP only — not its child, not
             another OP — and the secret is returned once
        """
        client, admin = op_admin_client
        child = await OrganismePublicFactory.create(integration_db_session)
        await OrganismePublicParentFactory.create(
            integration_db_session, child_id=child.id, parent_id=op.id
        )

        r = await client.post(KEYS_URL, json=_collectivite_payload(op))

        assert r.status_code == 201, r.text
        body = r.json()
        assert body["usage"] == "collectivite"
        assert body["ownerOp"]["siren"] == op.id
        assert body["portee"] == "op_choisis"
        assert [o["siren"] for o in body["ops"]] == [op.id]
        assert body["scopes"] == ["sites_batiments:read", "energies_pdl:read"]
        assert body["createdByUserId"] == str(admin.id)
        assert body["expiresAt"] is not None
        assert body["key"].startswith(body["keyPrefix"])

        async def sites_of(target):
            return await async_integration_client.get(
                partner_url("sites"),
                params={"opId": target.id},
                headers=_auth(body["key"]),
            )

        assert (await sites_of(op)).status_code == 200
        assert (await sites_of(child)).status_code == 403
        assert (await sites_of(op2)).status_code == 403

    async def test_super_admin_may_mint_a_collectivite_key(
        self, super_admin_client, op
    ):
        client, _ = super_admin_client

        r = await client.post(KEYS_URL, json=_collectivite_payload(op))

        assert r.status_code == 201
        assert r.json()["usage"] == "collectivite"

    async def test_op_admin_cannot_mint_for_another_op(self, op_admin_client, op2):
        client, _ = op_admin_client

        r = await client.post(KEYS_URL, json=_collectivite_payload(op2))

        assert r.status_code == 403

    async def test_reader_cannot_mint(
        self, async_integration_client, integration_app, integration_db_session, op
    ):
        """GIVEN a plain reader of the OP (no gestion_equipe write)
        WHEN they try to mint a key for that OP
        THEN they get a 403
        """
        client, _ = await _make_user_client(
            async_integration_client,
            integration_app,
            integration_db_session,
            roles={
                op.id: UserRoleDetailResponse(
                    role=RoleEnum.reader, is_inherited=False, op_detail=None
                )
            },
            email="apikey-reader@fnccr.asso.fr",
        )

        r = await client.post(KEYS_URL, json=_collectivite_payload(op))

        assert r.status_code == 403

    @pytest.mark.parametrize(
        ("overrides", "error_name"),
        [
            ({"scopes": ["stats:read"]}, "PartnerKeyCollectiviteScopeError"),
            (
                {"scopes": ["administration:write"]},
                "PartnerKeyCollectiviteScopeError",
            ),
            ({"portee": "tous_les_op"}, None),
            ({"opIds": ["219400801"]}, None),
            ({"expiresAt": None}, None),
            (
                {"expiresAt": (datetime.now(UTC) + timedelta(days=400)).isoformat()},
                None,
            ),
            (
                {"expiresAt": (datetime.now(UTC) - timedelta(days=1)).isoformat()},
                None,
            ),
        ],
    )
    async def test_invalid_collectivite_payloads_are_rejected(
        self, op_admin_client, op, overrides, error_name
    ):
        """GIVEN a collectivité payload breaking one rule (scope beyond reads,
             explicit reach, no expiry, expiry beyond 12 months or in the past)
        WHEN the OP admin posts it
        THEN it is a 422, with a stable error name where one exists
        """
        client, _ = op_admin_client

        r = await client.post(KEYS_URL, json=_collectivite_payload(op, **overrides))

        assert r.status_code == 422, r.text
        if error_name is not None:
            assert r.json()["name"] == error_name

    async def test_cap_of_active_keys_per_op(
        self, op_admin_client, integration_db_session, op
    ):
        """GIVEN an OP holding 9 active, 1 revoked and 1 expired keys
        WHEN its admin mints a key, then another one
        THEN the tenth active key is accepted and the eleventh refused (409)
        """
        client, _ = op_admin_client
        for _ in range(9):
            await _seed_key(
                integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
            )
        await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            owner_op=op,
            revoked_at=datetime.now(UTC),
        )
        await _seed_key(
            integration_db_session,
            ["sites_batiments:read"],
            ops=[op],
            owner_op=op,
            expires_at=datetime.now(UTC) - timedelta(days=1),
        )

        tenth = await client.post(KEYS_URL, json=_collectivite_payload(op))
        assert tenth.status_code == 201

        eleventh = await client.post(KEYS_URL, json=_collectivite_payload(op))
        assert eleventh.status_code == 409
        assert eleventh.json()["name"] == "PartnerKeyLimitReachedError"

        listed = await client.get(KEYS_URL, params={"ownerOpId": op.id})
        assert listed.json()["nombreActives"] == 10
        assert listed.json()["total"] == 12

    async def test_unknown_owner_op_is_a_404(self, super_admin_client):
        client, _ = super_admin_client

        r = await client.post(
            KEYS_URL, json=_collectivite_payload(type("Op", (), {"id": "000000000"}))
        )

        assert r.status_code == 404

    async def test_list_narrowed_to_one_owner_op(
        self, super_admin_client, integration_db_session, op, op2
    ):
        """GIVEN collectivité keys owned by two OPs and an internal key
        WHEN a super admin lists with ownerOpId
        THEN only that OP's keys come back and nombreActives counts them alone
        """
        client, _ = super_admin_client
        _, mine = await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )
        await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op2], owner_op=op2
        )
        await _seed_key(integration_db_session, ["sites_batiments:read"], ops=[op])

        listed = await client.get(KEYS_URL, params={"ownerOpId": op.id})

        assert listed.status_code == 200
        assert [i["id"] for i in listed.json()["items"]] == [str(mine.id)]
        assert listed.json()["nombreActives"] == 1

    async def test_op_admin_cannot_list_another_op(self, op_admin_client, op2):
        client, _ = op_admin_client

        r = await client.get(KEYS_URL, params={"ownerOpId": op2.id})

        assert r.status_code == 403

    async def test_op_admin_cannot_ask_for_internal_keys_of_own_op(
        self, op_admin_client, integration_db_session, op
    ):
        """
        GIVEN an OP admin whose OP owns a collectivité key
        WHEN listing with ownerOpId and an explicit usage=interne
        THEN the contradictory filters are refused (422) instead of silently
             serving collectivité keys
        """
        client, _ = op_admin_client
        await _seed_key(
            integration_db_session, ["sites_batiments:read"], ops=[op], owner_op=op
        )

        r = await client.get(KEYS_URL, params={"ownerOpId": op.id, "usage": "interne"})

        assert r.status_code == 422


# ---------------------------------------------------------------------------
# Management API — ipper_editor (global): super admin of keys like ipper_admin
# ---------------------------------------------------------------------------


class TestPartnerKeyManagementIpperEditor:
    async def test_ipper_editor_creates_internal_key(self, ipper_editor_client, op):
        client, _ = ipper_editor_client
        r = await client.post(
            KEYS_URL,
            json={
                "name": "Editor key",
                "portee": "op_choisis",
                "opIds": [op.id],
                "scopes": ["sites_batiments:read"],
                "expiresAt": None,
            },
        )
        assert r.status_code == 201
        assert r.json()["usage"] == "interne"


# ---------------------------------------------------------------------------
# OP search for the key screens (super admin only)
# ---------------------------------------------------------------------------


class TestOrganismePublicSearch:
    SEARCH_URL = build_api_url("organismes-publics/search")

    async def test_super_admin_finds_by_siren_and_by_name(self, super_admin_client, op):
        client, _ = super_admin_client

        by_siren = await client.get(self.SEARCH_URL, params={"q": op.id})
        assert by_siren.status_code == 200
        assert by_siren.json()[0]["siren"] == op.id
        assert by_siren.json()[0]["nom"] == op.nom

        by_name = await client.get(self.SEARCH_URL, params={"q": op.nom})
        assert by_name.status_code == 200
        assert op.id in {o["siren"] for o in by_name.json()}

    @pytest.mark.parametrize("q", ["ile de france", "ÎLE-DE-FRANCE", "Ile de"])
    async def test_name_match_ignores_accents_case_and_punctuation(
        self, super_admin_client, integration_db_session, q
    ):
        """GIVEN an OP named « Île-de-France »
        WHEN searching it without accents, in capitals or without the dashes
        THEN it is found
        """
        client, _ = super_admin_client
        idf = await OrganismePublicFactory.create(
            integration_db_session, nom="Île-de-France"
        )

        r = await client.get(self.SEARCH_URL, params={"q": q})

        assert r.status_code == 200
        assert idf.id in {o["siren"] for o in r.json()}

    async def test_no_match_is_an_empty_list(self, super_admin_client):
        client, _ = super_admin_client
        r = await client.get(self.SEARCH_URL, params={"q": "zzzz-nope-zzzz"})
        assert r.status_code == 200
        assert r.json() == []

    async def test_too_short_query_is_422(self, super_admin_client):
        client, _ = super_admin_client
        assert (await client.get(self.SEARCH_URL, params={"q": "a"})).status_code == 422

    async def test_op_admin_is_forbidden(self, op_admin_client, op):
        client, _ = op_admin_client
        assert (
            await client.get(self.SEARCH_URL, params={"q": op.nom})
        ).status_code == 403


# ---------------------------------------------------------------------------
# Partner stats: global platform statistics (/stats)
# ---------------------------------------------------------------------------


class TestPartnerStats:
    """``GET /stats``: global ``stats:read`` scope and the aggregates added for
    the reporting app (organismes représentés, sites vérifiés)."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    async def test_op_scoped_key_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(full_key)
        )
        assert r.status_code == 403

    async def test_organismes_avec_compte_counts_each_direct_role_op_once(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN three OPs in the référentiel: two communes carrying direct roles
             (one of them for two users), a département only reached through an
             inherited role, and a user holding a global role only
        WHEN GET /stats
        THEN organismes_publics still counts the whole référentiel, while
             organismes_avec_compte counts each OP with a direct role once and
             the per-type repartition ignores the inherited role
        """
        db = integration_db_session
        departement = await OrganismePublicFactory.create(
            db, type_op=TypeOpEnum.departement
        )
        alice = await UserFactory.create(db)
        bob = await UserFactory.create(db)
        carl = await UserFactory.create(db)
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(user_id=bob.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=bob.id, op_id=op2.id, role=RoleEnum.reader),
                UserRole(
                    user_id=bob.id,
                    op_id=departement.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
                UserRole(user_id=carl.id, op_id=None, role=RoleEnum.ipper_admin),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()

        assert body["totals"]["organismesPublics"] == 3
        assert body["totals"]["organismesAvecCompte"] == 2
        assert body["repartitionOrganismesAvecCompteParType"] == [
            {"label": "commune", "count": 2}
        ]
        assert body["repartitionUtilisateursParTypeOp"] == [
            {"label": "commune", "count": 2}
        ]

    async def test_completion_sites_verifies_shares_the_total_perimeter(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN three sites, one of them verified
        WHEN GET /stats
        THEN completion_sites.verifies counts it against the same total as the
             other completion counters and as totals.sites
        """
        db = integration_db_session
        await SiteFactory.create(db, op=op, est_verifie=True)
        await SiteFactory.create(db, op=op)
        await SiteFactory.create(db, op=op)

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()

        completion = body["completionSites"]
        assert completion["total"] == 3
        assert completion["verifies"] == 1
        assert body["totals"]["sites"] == completion["total"]

    async def test_completion_sites_complets_and_avec_pdl(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN three sites: a complete one with a PDL, an incomplete one and a
             complete one without PDL
        WHEN GET /stats
        THEN completion_sites.complets follows est_incomplet and avec_pdl counts
             the sites present in distribution_pdl
        """
        db = integration_db_session
        avec_pdl = await SiteFactory.create(db, op=op)
        await SiteFactory.create(db, op=op, est_incomplet=True)
        await SiteFactory.create(db, op=op)
        pdl = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(db, pdl=pdl, site=avec_pdl)

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        completion = r.json()["completionSites"]
        assert completion["complets"] == 2
        assert completion["avecPdl"] == 1

    async def test_completion_sites_adresse_et_nom(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN four sites: BAN address, manual address, raw import label whose
             BAN resolution failed, and BAN address with an empty name
        WHEN GET /stats
        THEN adresse follows the completeness rule (BAN or manual address) and
             an empty name is not a name
        """
        db = integration_db_session
        await SiteFactory.create(db, op=op)
        await SiteFactory.create(
            db, op=op, adresse_principale_id=None, adresse_manuelle="1 rue du Port"
        )
        await SiteFactory.create(
            db,
            op=op,
            adresse_principale_id=None,
            adresse_label_import="1 rue introuvable 99999 Nulle-Part",
        )
        await SiteFactory.create(db, op=op, nom="  ")

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        completion = r.json()["completionSites"]
        assert completion["total"] == 4
        assert completion["adresse"] == 3
        assert completion["nom"] == 3


# ---------------------------------------------------------------------------
# Partner stats: usage statistics over a period (/stats/activite)
# ---------------------------------------------------------------------------

PARIS = ZoneInfo("Europe/Paris")


def _paris(year, month, day, hour=12, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=PARIS)


def _session(user, issued_at):
    return SessionUser(
        user_id=user.id,
        app_token="token",
        issued_at=issued_at,
        expires_at=issued_at + timedelta(hours=1),
    )


def _login(user, created_at, **colonnes):
    """LOGIN audit row, as written at each ProConnect or magic link login."""
    return _activity(user, "LOGIN", "user", created_at, entity_id=user.id, **colonnes)


def _activity(user, action, entity_type, created_at, *, op=None, **colonnes):
    """Audit row; ``colonnes`` sets entity_id (random by default) or the parent."""
    colonnes.setdefault("entity_id", uuid.uuid4())
    return AuditActivity(
        user_id=user.id if user else None,
        user_name=f"{user.prenom} {user.nom}" if user else None,
        action=action,
        entity_type=entity_type,
        description="test",
        op_id=op.id if op else None,
        op_name=op.nom if op else None,
        created_at=created_at,
        **colonnes,
    )


class TestPartnerStatsActivite:
    """``GET /stats/activite``: global ``stats:read`` scope, period validation
    and consistency of the aggregates over seeded sessions / audit rows."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    async def test_missing_key_returns_401(self, async_integration_client):
        r = await async_integration_client.get(partner_url("stats/activite"))
        assert r.status_code == 401

    async def test_op_scoped_key_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
        r = await async_integration_client.get(
            partner_url("stats/activite"), headers=_auth(full_key)
        )
        assert r.status_code == 403

    @pytest.mark.parametrize(
        "params",
        [
            {"dateDebut": "2026-08-31", "dateFin": "2026-08-01"},
            {"dateDebut": "2025-01-01", "dateFin": "2026-08-01"},
            {"dateDebut": "not-a-date"},
            {"dateFin": "2999-01-01"},
            {"dateDebut": "0001-01-01", "dateFin": "0001-01-30"},
        ],
    )
    async def test_invalid_periode_returns_422(
        self, async_integration_client, stats_key, params
    ):
        r = await async_integration_client.get(
            partner_url("stats/activite"), params=params, headers=_auth(stats_key)
        )
        assert r.status_code == 422

    async def test_default_periode_is_last_30_days(
        self, async_integration_client, stats_key
    ):
        r = await async_integration_client.get(
            partner_url("stats/activite"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        periode = r.json()["periode"]
        assert periode["nombreJours"] == 30
        assert periode["dateFin"] == today_paris().isoformat()
        assert len(r.json()["connexions"]["parJour"]) == 30
        assert len(r.json()["actions"]["parJour"]) == 30

    async def test_aggregates_over_seeded_period(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN sessions and audit rows inside and outside August 2026 (Paris days)
        WHEN GET /stats/activite?dateDebut=2026-08-01&dateFin=2026-08-31
        THEN every block only counts the period, system actions are set apart,
             and the per-day / per-entity / per-OP breakdowns sum to the totals
        """
        db = integration_db_session
        alice = await UserFactory.create(
            db,
            prenom="Alice",
            nom="A",
            is_active=True,
            is_pending=False,
            nombre_connexions=5,
        )
        bob = await UserFactory.create(
            db,
            prenom="Bob",
            nom="B",
            is_active=True,
            is_pending=False,
            nombre_connexions=2,
        )
        # Carl is older than the 90-day look-back and never acted: dormant.
        # Emma was created inside the period (too young to be dormant) and Dora
        # after the period ends: neither counts as dormant for it.
        await UserFactory.create(
            db, prenom="Carl", nom="C", is_active=False, created_at=_paris(2026, 6, 1)
        )
        await UserFactory.create(
            db, prenom="Emma", nom="E", is_active=False, created_at=_paris(2026, 8, 15)
        )
        await UserFactory.create(db, prenom="Dora", nom="D", is_active=False)

        db.add_all(
            [
                # Sessions only give derniere_connexion; logins are counted on
                # the LOGIN rows of the activity journal.
                _session(alice, _paris(2026, 9, 5)),
                _session(bob, _paris(2026, 8, 1, 10)),
                _login(alice, _paris(2026, 8, 1, 9)),
                _login(alice, _paris(2026, 8, 1, 18)),
                _login(bob, _paris(2026, 8, 1, 10)),
                _login(alice, _paris(2026, 8, 3)),
                _login(alice, _paris(2026, 9, 5)),  # outside
                _activity(alice, "CREATE", "batiment", _paris(2026, 8, 2, 9), op=op),
                _activity(alice, "UPDATE", "batiment", _paris(2026, 8, 2, 10), op=op),
                _activity(bob, "LINK", "pdl", _paris(2026, 8, 15), op=op),
                _activity(None, "UPDATE", "pdl", _paris(2026, 8, 15), op=op),  # system
                _activity(alice, "DELETE", "site", _paris(2026, 8, 20)),  # no OP
                _activity(
                    bob, "UPDATE", "batiment", _paris(2026, 8, 31, 23, 30), op=op
                ),
                _activity(
                    bob, "CREATE", "site", _paris(2026, 7, 31, 23, 30), op=op
                ),  # outside
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={"dateDebut": "2026-08-01", "dateFin": "2026-08-31"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        body = r.json()

        assert body["periode"] == {
            "dateDebut": "2026-08-01",
            "dateFin": "2026-08-31",
            "nombreJours": 31,
        }
        liste = body["comptes"].pop("liste")
        assert body["comptes"] == {
            "total": 5,
            "actifs": 2,
            "creesSurPeriode": 1,
            "sansAction90J": 1,
            "jamaisConnectes": 3,
            "connexionsCumulees": 7,
        }
        assert [c["nom"] for c in liste] == ["Emma E"]

        connexions = body["connexions"]
        assert connexions["total"] == 4
        assert connexions["utilisateursDistincts"] == 2
        # Ranked on the persistent counter, whatever the period: Alice's last
        # session (September) is outside it but still her derniere_connexion.
        assert [
            (u["userId"], u["nom"], u["opId"], u["nombreConnexions"], u["actif"])
            for u in connexions["parUtilisateur"]
        ] == [
            (str(alice.id), "Alice A", None, 5, True),
            (str(bob.id), "Bob B", None, 2, True),
        ]
        assert connexions["parUtilisateur"][0]["derniereConnexion"].startswith(
            "2026-09-05T12:00:00"
        )
        assert connexions["parUtilisateur"][1]["derniereConnexion"].startswith(
            "2026-08-01T10:00:00"
        )
        par_jour = {j["date"]: j for j in connexions["parJour"]}
        assert len(par_jour) == 31
        assert par_jour["2026-08-01"] == {
            "date": "2026-08-01",
            "nombreConnexions": 3,
            "nombreUtilisateurs": 2,
        }
        assert par_jour["2026-08-03"]["nombreConnexions"] == 1
        assert sum(j["nombreConnexions"] for j in connexions["parJour"]) == 4
        assert connexions["joursDeConnexionParUtilisateur"] == [
            {"nombreJours": 1, "nombreUtilisateurs": 1},
            {"nombreJours": 2, "nombreUtilisateurs": 1},
        ]

        actions = body["actions"]
        assert actions["total"] == 5
        assert actions["systeme"] == 1
        assert actions["utilisateursContributeurs"] == 2
        assert actions["organismesActifs"] == 1
        par_jour = {j["date"]: j["parEntite"] for j in actions["parJour"]}
        assert len(par_jour) == 31
        assert par_jour["2026-08-02"] == {"batiment": 2}
        assert par_jour["2026-08-15"] == {"pdl": 1}
        assert par_jour["2026-08-31"] == {"batiment": 1}
        assert par_jour["2026-08-01"] == {}
        assert sum(e["count"] for e in actions["parEntiteEtAction"]) == 5
        assert actions["parEntiteEtAction"][0] == {
            "entityType": "batiment",
            "action": "UPDATE",
            "count": 2,
            "gestes": 0,
        }

        assert len(actions["parOrganisme"]) == 1
        organisme = actions["parOrganisme"][0]
        assert organisme["opId"] == op.id
        assert organisme["opNom"] == op.nom
        assert organisme["nombreActions"] == 4
        assert organisme["parEntite"] == {"batiment": 3, "pdl": 1}
        assert organisme["utilisateursDistincts"] == 2
        assert organisme["joursActifs"] == 3
        assert organisme["derniereAction"].startswith("2026-08-31T23:30:00")
        assert [(j["date"], j["nombreActions"]) for j in organisme["parJour"]] == [
            ("2026-08-02", 2),
            ("2026-08-15", 1),
            ("2026-08-31", 1),
        ]

        assert actions["parUtilisateur"] == [
            {
                "userId": str(alice.id),
                "nom": "Alice A",
                "opId": op.id,
                "opNom": op.nom,
                "nombreActions": 3,
                "nombreConnexions": 5,
                "parSource": [{"source": None, "nombreActions": 3}],
            },
            {
                "userId": str(bob.id),
                "nom": "Bob B",
                "opId": op.id,
                "opNom": op.nom,
                "nombreActions": 2,
                "nombreConnexions": 2,
                "parSource": [{"source": None, "nombreActions": 2}],
            },
        ]
        # Logins are audited on the user but are not actions.
        assert actions["parSource"] == [
            {"source": None, "nombreActions": 5, "utilisateursDistincts": 2}
        ]

    async def test_connexions_par_utilisateur_top_50_sorted_without_zero(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN 53 accounts with counters 0..52 plus one tied at 52
        WHEN GET /stats/activite
        THEN connexions.par_utilisateur holds the 50 highest counters in
             decreasing order, ties broken on user_id, the 0 counter excluded,
             and comptes carries the matching persistent-counter totals
        """
        db = integration_db_session
        users = [
            User(
                email=f"top-{i}@test.fr",
                nombre_connexions=i,
            )
            for i in range(53)
        ]
        users.append(User(email="tie@test.fr", nombre_connexions=52))
        db.add_all(users)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()

        par_utilisateur = body["connexions"]["parUtilisateur"]
        counts = [u["nombreConnexions"] for u in par_utilisateur]
        assert len(counts) == 50
        assert counts == sorted(counts, reverse=True)
        assert counts[:3] == [52, 52, 51]
        assert counts[-1] == 4
        tied = [u["userId"] for u in par_utilisateur[:2]]
        assert tied == sorted(tied)
        assert body["comptes"]["jamaisConnectes"] == 1
        assert body["comptes"]["connexionsCumulees"] == sum(range(53)) + 52

    async def test_gestes_count_distinct_requests(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN one request writing three batiment rows, another writing one, and a
             row without request_id
        WHEN GET /stats/activite
        THEN the bucket counts five rows for two gestures
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        requete = uuid.uuid4()
        moment = _paris(2026, 8, 2)
        db.add_all(
            [
                *(
                    _activity(alice, "CREATE", "batiment", moment, request_id=requete)
                    for _ in range(3)
                ),
                _activity(alice, "CREATE", "batiment", moment, request_id=uuid.uuid4()),
                _activity(alice, "CREATE", "batiment", moment),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={"dateDebut": "2026-08-01", "dateFin": "2026-08-31"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        assert r.json()["actions"]["parEntiteEtAction"] == [
            {"entityType": "batiment", "action": "CREATE", "count": 5, "gestes": 2}
        ]

    async def test_connexions_par_utilisateur_op_de_rattachement(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN Dora (SIRET matching op2, direct roles on op and op2), Emma (no
             SIRET, direct admin on op and reader on op2), Fred (inherited role
             only, no name, two sessions)
        WHEN GET /stats/activite
        THEN the OP of rattachement is the SIRET match, else the first direct
             role in the export order, else None; the name falls back to the
             email and derniere_connexion follows the latest session
        """
        db = integration_db_session
        dora = await UserFactory.create(
            db,
            prenom="Dora",
            nom="D",
            proconnect_siret=f"{op2.id}00012",
            nombre_connexions=3,
            is_active=True,
        )
        emma = await UserFactory.create(db, prenom="Emma", nom="E", nombre_connexions=2)
        fred = await UserFactory.create(db, nombre_connexions=1)
        db.add_all(
            [
                UserRole(user_id=dora.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(user_id=dora.id, op_id=op2.id, role=RoleEnum.reader),
                UserRole(user_id=emma.id, op_id=op2.id, role=RoleEnum.reader),
                UserRole(user_id=emma.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(
                    user_id=fred.id,
                    op_id=op.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
                _session(fred, _paris(2026, 9, 1, 8)),
                _session(fred, _paris(2026, 9, 2, 8)),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        par_utilisateur = r.json()["connexions"]["parUtilisateur"]

        assert [
            (u["nom"], u["opId"], u["opNom"], u["actif"]) for u in par_utilisateur
        ] == [
            ("Dora D", op2.id, op2.nom, True),
            ("Emma E", op.id, op.nom, False),
            (fred.email, None, None, False),
        ]
        assert par_utilisateur[0]["derniereConnexion"] is None
        assert par_utilisateur[2]["derniereConnexion"].startswith("2026-09-02T08:00:00")

    async def test_jours_actifs_and_administrateurs_exclus(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN in August: Alice (OP editor) acting on two days, Bob (OP reader) on
             one day, Carl (global IPPER admin) twice on the OP on one day, plus a
             system action
        WHEN GET /stats/activite, then again with inclureAdministrateurs=false
        THEN joursActifsParUtilisateur is the histogram of distinct action days,
             and the second call drops Carl from every action aggregate while
             the system counter is unchanged
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        bob = await UserFactory.create(db, prenom="Bob", nom="B")
        carl = await UserFactory.create(db, prenom="Carl", nom="C")
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=bob.id, op_id=op.id, role=RoleEnum.reader),
                UserRole(user_id=carl.id, op_id=None, role=RoleEnum.ipper_admin),
                _activity(alice, "CREATE", "site", _paris(2026, 8, 3), op=op),
                _activity(alice, "UPDATE", "site", _paris(2026, 8, 3, 15), op=op),
                _activity(alice, "UPDATE", "batiment", _paris(2026, 8, 10), op=op),
                _activity(bob, "LINK", "pdl", _paris(2026, 8, 12), op=op),
                _activity(carl, "UPDATE", "site", _paris(2026, 8, 20), op=op),
                _activity(carl, "UPDATE", "batiment", _paris(2026, 8, 20, 16), op=op),
                _activity(None, "UPDATE", "pdl", _paris(2026, 8, 21), op=op),
            ]
        )
        await db.commit()
        periode = {"dateDebut": "2026-08-01", "dateFin": "2026-08-31"}

        r = await async_integration_client.get(
            partner_url("stats/activite"), params=periode, headers=_auth(stats_key)
        )
        assert r.status_code == 200
        actions = r.json()["actions"]
        assert actions["total"] == 6
        assert actions["joursActifsParUtilisateur"] == [
            {"nombreJours": 1, "nombreUtilisateurs": 2},
            {"nombreJours": 2, "nombreUtilisateurs": 1},
        ]

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={**periode, "inclureAdministrateurs": "false"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        actions = r.json()["actions"]
        assert actions["total"] == 4
        assert actions["systeme"] == 1
        assert actions["utilisateursContributeurs"] == 2
        assert actions["joursActifsParUtilisateur"] == [
            {"nombreJours": 1, "nombreUtilisateurs": 1},
            {"nombreJours": 2, "nombreUtilisateurs": 1},
        ]
        assert [u["userId"] for u in actions["parUtilisateur"]] == [
            str(alice.id),
            str(bob.id),
        ]
        assert actions["parOrganisme"][0]["nombreActions"] == 4
        assert actions["parOrganisme"][0]["joursActifs"] == 3

    # ---------------------------------------------------------------------------
    # Partner stats: one line per organisme public (/stats/organismes)
    # ---------------------------------------------------------------------------

    async def test_retention_cohortes_hebdomadaires(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN accounts created in different Paris weeks, with actions and logins
              in the weeks that follow
        WHEN GET /stats/activite?dateFin=2026-11-29 (a Sunday), then with a
             Wednesday dateFin
        THEN 26 weekly cohorts end with the week of dateFin, a Sunday-night
             account belongs to the week before, actifs counts actions and
             revenus counts LOGIN rows, a week not over yet gives null, an
             empty cohort gives 0 once its week is over, and S+12 is filled
             whatever the weekday of dateFin
        """
        db = integration_db_session
        ana = await UserFactory.create(db, created_at=_paris(2026, 11, 2, 10))
        await UserFactory.create(db, created_at=_paris(2026, 11, 3))
        cyril = await UserFactory.create(db, created_at=_paris(2026, 9, 7))
        await UserFactory.create(db, created_at=_paris(2026, 11, 1, 23, 30))
        dora = await UserFactory.create(db, created_at=_paris(2026, 8, 25))
        db.add_all(
            [
                # S+12 of the 2026-08-24 cohort: the week of 2026-11-16.
                _activity(dora, "UPDATE", "site", _paris(2026, 11, 17)),
                _login(dora, _paris(2026, 11, 18)),
                _activity(ana, "CREATE", "site", _paris(2026, 11, 10)),
                _login(ana, _paris(2026, 11, 15, 20)),
                # S+4 of the 2026-09-07 cohort: an action but no login.
                _activity(cyril, "UPDATE", "batiment", _paris(2026, 10, 7)),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={"dateFin": "2026-11-29"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        retention = r.json()["retention"]
        assert retention["segmenterPar"] is None
        assert retention["series"] == []
        cohortes = {c["semaine"]: c for c in retention["cohortes"]}
        assert len(retention["cohortes"]) == 26
        assert retention["cohortes"][0]["semaine"] == "2026-06-01"
        assert retention["cohortes"][-1]["semaine"] == "2026-11-23"

        assert cohortes["2026-11-02"] == {
            "semaine": "2026-11-02",
            "taille": 2,
            "actifsS1": 1,
            "actifsS4": None,
            "actifsS12": None,
            "revenusS1": 1,
            "revenusS4": None,
            "revenusS12": None,
        }
        assert cohortes["2026-10-26"]["taille"] == 1
        assert cohortes["2026-09-07"]["taille"] == 1
        assert cohortes["2026-09-07"]["actifsS1"] == 0
        assert cohortes["2026-09-07"]["actifsS4"] == 1
        assert cohortes["2026-09-07"]["revenusS4"] == 0
        assert cohortes["2026-09-07"]["actifsS12"] is None
        # An empty cohort still lists its elapsed cells as 0.
        assert cohortes["2026-09-14"]["taille"] == 0
        assert cohortes["2026-09-14"]["actifsS4"] == 0
        assert cohortes["2026-11-23"]["actifsS1"] is None
        assert cohortes["2026-08-24"]["actifsS12"] == 1
        assert cohortes["2026-08-24"]["revenusS12"] == 1

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={"dateFin": "2026-11-25"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        cohortes = {c["semaine"]: c for c in r.json()["retention"]["cohortes"]}
        assert cohortes["2026-08-24"]["actifsS12"] == 1
        assert cohortes["2026-08-24"]["revenusS12"] == 1
        assert cohortes["2026-08-31"]["actifsS12"] is None

    async def test_retention_segmenter_par_segment_et_origine(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN accounts of one cohort attached to a commune, to a syndicat, or to
              nothing, activated through each path
        WHEN GET /stats/activite?segmenterPar=segment, then segmenterPar=origine
        THEN every value has its series, and the series sizes of a week add up
             to the global cohort
        """
        db = integration_db_session
        commune = await OrganismePublicFactory.create(
            db, id="210000001", type_op=TypeOpEnum.commune
        )
        syndicat = await OrganismePublicFactory.create(
            db, id="250000001", type_op=TypeOpEnum.sivom
        )
        cree_le = _paris(2026, 11, 3)
        par_siret = await UserFactory.create(
            db, created_at=cree_le, proconnect_siret="21000000100017"
        )
        par_admin_op = await UserFactory.create(db, created_at=cree_le)
        par_demande = await UserFactory.create(db, created_at=cree_le)
        par_creation = await UserFactory.create(db, created_at=cree_le)
        await UserFactory.create(db, created_at=cree_le, is_active=True)
        await UserFactory.create(db, created_at=cree_le, is_active=False)
        db.add_all(
            [
                UserRole(user_id=par_siret.id, op_id=commune.id, role=RoleEnum.admin),
                UserRole(
                    user_id=par_admin_op.id, op_id=syndicat.id, role=RoleEnum.editor
                ),
                UserRole(
                    user_id=par_demande.id, op_id=syndicat.id, role=RoleEnum.reader
                ),
            ]
        )
        await DemandeAccesFactory.create(
            db,
            user=par_demande,
            organisme_public=syndicat,
            status=DemandeAccesStatusEnum.accepted,
        )
        await DemandeCreationOpFactory.create(
            db, requested_by=par_creation, status=DemandeCreationOpStatusEnum.accepted
        )
        await db.commit()

        def series(segmenter_par):
            return async_integration_client.get(
                partner_url("stats/activite"),
                params={"dateFin": "2026-11-29", "segmenterPar": segmenter_par},
                headers=_auth(stats_key),
            )

        r = await series("segment")
        assert r.status_code == 200
        retention = r.json()["retention"]
        assert retention["segmenterPar"] == "segment"
        tailles = {
            serie["valeur"]: _taille_semaine(serie["cohortes"], "2026-11-02")
            for serie in retention["series"]
        }
        assert tailles == {"syndicat": 2, "collectivite": 1, "autre": 3}
        assert _taille_semaine(retention["cohortes"], "2026-11-02") == 6

        r = await series("origine")
        assert r.status_code == 200
        tailles = {
            serie["valeur"]: _taille_semaine(serie["cohortes"], "2026-11-02")
            for serie in r.json()["retention"]["series"]
        }
        assert tailles == {
            "creation_op": 1,
            "demande_acces": 1,
            "rattachement_siret": 1,
            "admin_op": 1,
            "admin_ipper": 1,
            None: 1,
        }

    async def test_comptes_liste_jalons_et_origine(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN an account created in the period, attached to the commune of its
              ProConnect SIRET, which logged in, created a site, entered a
              consumption and gave a collection consent
        WHEN GET /stats/activite over that period
        THEN comptes.liste holds it with its segment, origin and the date of
             each milestone, and the funnel rebuilt from the list never grows
        """
        db = integration_db_session
        commune = await OrganismePublicFactory.create(
            db, id="210000002", type_op=TypeOpEnum.commune
        )
        lea = await UserFactory.create(
            db,
            prenom="Léa",
            nom="L",
            is_active=True,
            nombre_connexions=2,
            proconnect_siret="21000000200011",
            created_at=_paris(2026, 11, 2, 9),
        )
        tom = await UserFactory.create(db, created_at=_paris(2026, 11, 5))
        db.add_all(
            [
                UserRole(user_id=lea.id, op_id=commune.id, role=RoleEnum.admin),
                _login(lea, _paris(2026, 11, 2, 9)),
                _login(lea, _paris(2026, 11, 9)),
                _activity(
                    lea, "STATUS_CHANGE", "site", _paris(2026, 11, 3), op=commune
                ),
                _activity(lea, "CREATE", "site", _paris(2026, 11, 4), op=commune),
                _activity(lea, "DELETE", "pdl", _paris(2026, 11, 4, 13), op=commune),
                _activity(
                    lea, "CREATE", "consommation_eau", _paris(2026, 11, 5), op=commune
                ),
                _activity(
                    lea,
                    "CREATE",
                    "consentement_collecte",
                    _paris(2026, 11, 6),
                    op=commune,
                ),
                _login(tom, _paris(2026, 11, 5)),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"),
            params={"dateDebut": "2026-11-01", "dateFin": "2026-11-30"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        comptes = r.json()["comptes"]
        liste = comptes["liste"]
        assert len(liste) == comptes["creesSurPeriode"] == 2
        compte = liste[0]
        assert compte["userId"] == str(lea.id)
        assert compte["nom"] == "Léa L"
        assert compte["opId"] == commune.id
        assert compte["segment"] == "collectivite"
        assert compte["origine"] == "rattachement_siret"
        assert compte["nombreConnexions"] == 2
        assert compte["dateCreation"].startswith("2026-11-02T09:00:00")
        assert compte["premiereConnexion"].startswith("2026-11-02T09:00:00")
        assert compte["premierSite"].startswith("2026-11-03T12:00:00")
        # A deletion is not an entry: the first one is the water consumption.
        assert compte["premiereSaisie"].startswith("2026-11-05T12:00:00")
        assert compte["premierMandat"].startswith("2026-11-06T12:00:00")

        assert liste[1]["userId"] == str(tom.id)
        assert liste[1]["segment"] == "autre"
        assert liste[1]["premierSite"] is None
        funnel = [
            sum(1 for c in liste if c[jalon])
            for jalon in ("premiereConnexion", "premierSite", "premiereSaisie")
        ]
        assert funnel == sorted(funnel, reverse=True) == [2, 1, 1]

    async def test_par_source_totalise_les_actions(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN actions through the application, the MCP server, rows older than
              the source column, and a partner API write without account
        WHEN GET /stats/activite
        THEN actions.par_source adds up to actions.total, sorted by count with
             the unknown channel last on a tie, each ranked user carries its
             own split, and the partner write is counted in systeme only
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        hier = datetime.now(PARIS) - timedelta(days=1)
        db.add_all(
            [
                _activity(alice, "CREATE", "site", hier, source="ui"),
                _activity(alice, "UPDATE", "site", hier, source="ui"),
                _activity(alice, "UPDATE", "pdl", hier, source="mcp"),
                _activity(alice, "UPDATE", "batiment", hier),
                _login(alice, hier, source="ui"),
                _activity(None, "IMPORT", "site_import", hier, source="partner"),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/activite"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        actions = r.json()["actions"]
        assert actions["systeme"] == 1
        assert actions["parSource"] == [
            {"source": "ui", "nombreActions": 2, "utilisateursDistincts": 1},
            {"source": "mcp", "nombreActions": 1, "utilisateursDistincts": 1},
            {"source": None, "nombreActions": 1, "utilisateursDistincts": 1},
        ]
        assert sum(s["nombreActions"] for s in actions["parSource"]) == actions["total"]
        assert actions["parUtilisateur"][0]["parSource"] == [
            {"source": "ui", "nombreActions": 2},
            {"source": "mcp", "nombreActions": 1},
            {"source": None, "nombreActions": 1},
        ]


def _taille_semaine(cohortes, semaine):
    return next(c["taille"] for c in cohortes if c["semaine"] == semaine)


class TestPartnerStatsOrganismes:
    """``GET /stats/organismes``: global ``stats:read`` scope, perimeter (OPs
    with a direct role) and the per-OP activity and completion figures."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    async def test_op_scoped_key_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(full_key)
        )
        assert r.status_code == 403

    async def test_one_line_per_op_with_direct_role(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN op with two users (arrived in April and May), three sites (complete
             and verified with a PDL, incomplete, complete), four PDLs (manual
             consumption, Enedis-only consumption, off-network delivery, no
             data), vehicle consumptions for 2025 and 2024, user actions in
             April and June, an IPPER admin action in July and a system action
             in August; op2 only reached through an inherited role; a third OP
             with one user and no data
        WHEN GET /stats/organismes
        THEN only the OPs with a direct role are listed, sorted by op_id, with
             their arrival, first site created and last action ignoring the
             admin and system actions, and their site / PDL / consumption
             figures
        """
        db = integration_db_session
        sans_donnees = await OrganismePublicFactory.create(db)
        alice = await UserFactory.create(
            db, prenom="Alice", nom="A", created_at=_paris(2026, 4, 10)
        )
        bob = await UserFactory.create(
            db, prenom="Bob", nom="B", created_at=_paris(2026, 5, 1)
        )
        carl = await UserFactory.create(db, prenom="Carl", nom="C")
        dora = await UserFactory.create(
            db, prenom="Dora", nom="D", created_at=_paris(2026, 9, 1)
        )
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(user_id=bob.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(
                    user_id=bob.id,
                    op_id=op2.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
                UserRole(user_id=carl.id, op_id=None, role=RoleEnum.ipper_admin),
                UserRole(user_id=dora.id, op_id=sans_donnees.id, role=RoleEnum.reader),
            ]
        )

        complet_verifie = await SiteFactory.create(db, op=op, est_verifie=True)
        await SiteFactory.create(db, op=op, est_incomplet=True)
        await SiteFactory.create(db, op=op)
        await SiteFactory.create(db, op=op2)

        saisie = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(db, pdl=saisie, site=complet_verifie)
        await ConsommationPDLFactory.create(db, pdl=saisie)
        enedis = await PDLElectriciteFactory.create(db, op=op)
        await ConsommationPDLFactory.create(
            db,
            pdl=enedis,
            consommation=None,
            cout=None,
            consommation_api=1300.0,
            api_provider="enedis",
            api_updated_at=_paris(2026, 2, 1),
        )
        hors_reseau = await PDLOffNetworkFactory.create(
            db, op=op, type_energie=EnergyTypeEnum.fioul_domestique.value, unit="litre"
        )
        await LivraisonFactory.create(db, pdl=hors_reseau, pdl_id=hors_reseau.id)
        await PDLElectriciteFactory.create(db, op=op)

        await ConsommationVehiculeFactory.create(db, op_id=op.id, annee=2025)
        await ConsommationVehiculeFactory.create(db, op_id=op.id, annee=2024)
        await ConsommationEclairagePublicFactory.create(db, op_id=op2.id, annee=2024)

        db.add_all(
            [
                _activity(alice, "CREATE", "site", _paris(2026, 4, 12), op=op),
                _activity(alice, "CREATE", "site", _paris(2026, 4, 20), op=op),
                _activity(bob, "UPDATE", "batiment", _paris(2026, 6, 1), op=op),
                _activity(carl, "UPDATE", "site", _paris(2026, 7, 1), op=op),
                _activity(None, "UPDATE", "pdl", _paris(2026, 8, 1), op=op),
                _activity(bob, "UPDATE", "site", _paris(2026, 6, 2), op=op2),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()

        assert body["dateCalcul"]
        organismes = body["organismes"]
        assert [o["opId"] for o in organismes] == sorted([op.id, sans_donnees.id])
        lignes = {o["opId"]: o for o in organismes}

        ligne = lignes[op.id]
        assert ligne["opNom"] == op.nom
        assert ligne["typeOp"] == op.type_op
        assert ligne["utilisateurs"] == 2
        assert ligne["premiereConnexion"].startswith("2026-04-10T12:00:00")
        assert ligne["premiereAction"].startswith("2026-04-12T12:00:00")
        assert ligne["derniereAction"].startswith("2026-06-01T12:00:00")
        assert ligne["premierSiteCree"].startswith("2026-04-12T12:00:00")
        assert {
            k: ligne[k]
            for k in (
                "sites",
                "sitesComplets",
                "sitesVerifies",
                "sitesAvecPdl",
                "pdls",
                "pdlsAvecConsommation",
                "anneesConsommationVehicules",
                "anneesConsommationEclairagePublic",
            )
        } == {
            "sites": 3,
            "sitesComplets": 2,
            "sitesVerifies": 1,
            "sitesAvecPdl": 1,
            "pdls": 4,
            "pdlsAvecConsommation": 3,
            "anneesConsommationVehicules": [2024, 2025],
            "anneesConsommationEclairagePublic": [],
        }

        vide = lignes[sans_donnees.id]
        assert vide["utilisateurs"] == 1
        assert vide["premiereConnexion"].startswith("2026-09-01T12:00:00")
        assert vide["premiereAction"] is None
        assert vide["derniereAction"] is None
        assert vide["premierSiteCree"] is None
        assert vide["sites"] == 0
        assert vide["pdls"] == 0
        assert vide["anneesConsommationVehicules"] == []

    async def test_un_compteur_d_eau_avec_volume_compte_comme_pdl_avec_donnee(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN an OP with a water meter holding one annual volume and a second
             water meter without any volume
        WHEN GET /stats/organismes
        THEN both count as PDLs and only the one holding a year counts as a PDL
             with data: a water volume is data, not a monthly series
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        db.add(UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor))
        saisie = await PDLEauFactory.create(db, op=op, pdl_identifier="CPT-EAU-0001")
        await ConsommationEauFactory.create(db, pdl=saisie, annee=2024, volume=980.0)
        await PDLEauFactory.create(db, op=op, pdl_identifier="CPT-EAU-0002")
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        (ligne,) = r.json()["organismes"]
        assert ligne["pdls"] == 2
        assert ligne["pdlsAvecConsommation"] == 1

    async def test_arrivee_et_comptes_hors_compte_d_equipe_et_admin(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN op with its own agent (ProConnect SIRET of op, connected, July), a
             team account with direct roles on op and op2 (another SIRET,
             connected, June), an IPPER admin also holding a direct role on op
             (January) and a never-connected account (May); op2 reached by the
             team account only; a third OP with a never-connected account only
        WHEN GET /stats/organismes
        THEN op arrives with its agent, not with the older team, admin or
             never-connected accounts; op2 with the team account; the third OP
             still has a date; the admin is not one of op's users
        """
        db = integration_db_session
        jamais_vu = await OrganismePublicFactory.create(db)
        agent = await UserFactory.create(
            db,
            proconnect_siret=f"{op.id}00012",
            nombre_connexions=3,
            created_at=_paris(2026, 7, 1),
        )
        equipe = await UserFactory.create(
            db,
            proconnect_siret="97865712000016",
            nombre_connexions=40,
            created_at=_paris(2026, 6, 18),
        )
        admin = await UserFactory.create(
            db, nombre_connexions=12, created_at=_paris(2026, 1, 5)
        )
        dormant = await UserFactory.create(
            db, nombre_connexions=0, created_at=_paris(2026, 5, 2)
        )
        isole = await UserFactory.create(
            db, nombre_connexions=0, created_at=_paris(2026, 8, 3)
        )
        db.add_all(
            [
                UserRole(user_id=agent.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(user_id=equipe.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=equipe.id, op_id=op2.id, role=RoleEnum.editor),
                UserRole(user_id=admin.id, op_id=None, role=RoleEnum.ipper_admin),
                UserRole(user_id=admin.id, op_id=op.id, role=RoleEnum.reader),
                UserRole(user_id=dormant.id, op_id=op.id, role=RoleEnum.reader),
                UserRole(user_id=isole.id, op_id=jamais_vu.id, role=RoleEnum.reader),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        lignes = {o["opId"]: o for o in r.json()["organismes"]}

        assert lignes[op.id]["premiereConnexion"].startswith("2026-07-01T12:00:00")
        assert lignes[op.id]["utilisateurs"] == 3
        assert lignes[op2.id]["premiereConnexion"].startswith("2026-06-18T12:00:00")
        assert lignes[op2.id]["utilisateurs"] == 1
        assert lignes[jamais_vu.id]["premiereConnexion"].startswith(
            "2026-08-03T12:00:00"
        )

    async def test_sites_modifies_par_anciennete(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN op (with an account) and five sites whose own updated_at is recent
             for one and 400 days old for the others, then: a bâtiment modified
             100 days ago, a user consumption on a distributed PDL 200 days ago,
             a system action on a site 5 days ago, a user action on a child
             bâtiment 30 days ago; and a recent site of op2, without account
        WHEN GET /stats/organismes
        THEN each site counts in the windows of its latest modification, system
             actions are ignored, the counters are cumulative and op2 is not read
        """
        db = integration_db_session
        now = datetime.now(UTC)
        ancien = now - timedelta(days=400)
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        db.add(UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor))
        await SiteFactory.create(db, op=op, updated_at=now - timedelta(days=10))
        via_batiment = await SiteFactory.create(db, op=op, updated_at=ancien)
        await BatimentFactory.create(
            db, site=via_batiment, updated_at=now - timedelta(days=100)
        )
        via_consommation = await SiteFactory.create(db, op=op, updated_at=ancien)
        pdl = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(db, pdl=pdl, site=via_consommation)
        via_systeme = await SiteFactory.create(db, op=op, updated_at=ancien)
        via_enfant = await SiteFactory.create(db, op=op, updated_at=ancien)
        await SiteFactory.create(db, op=op2, updated_at=now)
        db.add_all(
            [
                _activity(
                    alice,
                    "UPDATE",
                    "consommation_pdl",
                    now - timedelta(days=200),
                    op=op,
                    parent_entity_type="pdl",
                    parent_entity_id=pdl.id,
                ),
                _activity(
                    None,
                    "UPDATE",
                    "site",
                    now - timedelta(days=5),
                    op=op,
                    entity_id=via_systeme.id,
                ),
                _activity(
                    alice,
                    "UPDATE",
                    "batiment",
                    now - timedelta(days=30),
                    op=op,
                    parent_entity_type="site",
                    parent_entity_id=via_enfant.id,
                ),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        lignes = {o["opId"]: o for o in r.json()["organismes"]}
        assert list(lignes) == [op.id]
        ligne = lignes[op.id]
        assert (
            ligne["sites"],
            ligne["sitesModifies3Mois"],
            ligne["sitesModifies6Mois"],
            ligne["sitesModifies12Mois"],
        ) == (5, 2, 3, 4)
        # Only user actions count (the PDL consumption and the child bâtiment),
        # neither updated_at bumps nor system actions.
        assert ligne["sitesTouchesParCollectivite"] == 2

    async def test_sites_touches_hors_administrateurs(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN an OP with an account and three sites: one edited by its user,
             one edited by an IPPER administrator only, one never edited
        WHEN GET /stats/organismes
        THEN only the site edited by the collectivité counts as touched
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        admin = await UserFactory.create(db, prenom="Ada", nom="Min")
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=admin.id, op_id=None, role=RoleEnum.ipper_admin),
            ]
        )
        par_collectivite = await SiteFactory.create(db, op=op)
        par_admin = await SiteFactory.create(db, op=op)
        await SiteFactory.create(db, op=op)
        now = datetime.now(UTC)
        db.add_all(
            [
                _activity(
                    alice, "UPDATE", "site", now, op=op, entity_id=par_collectivite.id
                ),
                _activity(admin, "UPDATE", "site", now, op=op, entity_id=par_admin.id),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        (ligne,) = r.json()["organismes"]
        assert ligne["sites"] == 3
        assert ligne["sitesTouchesParCollectivite"] == 1

    async def test_inclure_herites_adds_ops_covered_by_inheritance(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN op with a direct account and an inherited one; op2 only reached by
             two inherited accounts, with a site and an action; a third OP only
             reached by the inherited role of an IPPER administrator
        WHEN GET /stats/organismes, then with inclureHerites=true
        THEN the default response only lists op, which still shows its inherited
             account; with the parameter, op2 is added with its own figures and
             the arrival of its oldest inheriting account, the third OP stays out
        """
        db = integration_db_session
        par_admin = await OrganismePublicFactory.create(db)
        alice = await UserFactory.create(
            db, prenom="Alice", nom="A", created_at=_paris(2026, 4, 10)
        )
        bob = await UserFactory.create(
            db,
            prenom="Bob",
            nom="B",
            created_at=_paris(2026, 5, 1),
            nombre_connexions=1,
        )
        carl = await UserFactory.create(
            db,
            prenom="Carl",
            nom="C",
            created_at=_paris(2026, 6, 1),
            nombre_connexions=1,
        )
        admin = await UserFactory.create(db, prenom="Ada", nom="Min")
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(
                    user_id=bob.id, op_id=op.id, role=RoleEnum.reader, is_inherited=True
                ),
                UserRole(
                    user_id=bob.id,
                    op_id=op2.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
                UserRole(
                    user_id=carl.id,
                    op_id=op2.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
                UserRole(user_id=admin.id, op_id=None, role=RoleEnum.ipper_admin),
                UserRole(
                    user_id=admin.id,
                    op_id=par_admin.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
            ]
        )
        await SiteFactory.create(db, op=op2)
        db.add(_activity(bob, "UPDATE", "site", _paris(2026, 7, 1), op=op2))
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/organismes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        (ligne,) = r.json()["organismes"]
        assert ligne["opId"] == op.id
        assert ligne["couverture"] == "directe"
        assert ligne["utilisateurs"] == 1
        assert ligne["utilisateursHerites"] == 1

        r = await async_integration_client.get(
            partner_url("stats/organismes"),
            params={"inclureHerites": "true"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        organismes = r.json()["organismes"]
        assert [o["opId"] for o in organismes] == sorted([op.id, op2.id])
        lignes = {o["opId"]: o for o in organismes}
        assert lignes[op.id]["couverture"] == "directe"
        herite = lignes[op2.id]
        assert herite["couverture"] == "heritee"
        assert herite["utilisateurs"] == 0
        assert herite["utilisateursHerites"] == 2
        assert herite["premiereConnexion"].startswith("2026-05-01T12:00:00")
        assert herite["premiereAction"].startswith("2026-07-01T12:00:00")
        assert herite["sites"] == 1


# ---------------------------------------------------------------------------
# MCP tools built on the service of /stats/organismes
# ---------------------------------------------------------------------------


class TestMcpStatistiquesOrganismes:
    """``statistiques_par_organisme`` and ``statistiques_organisme``: same service
    as ``GET /stats/organismes``, so the same figures."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    @pytest.fixture
    async def toolbox_client(self, integration_db_session):
        """The toolbox called in-process like FastMCP does, as an IPPER
        administrator instead of the owner of an MCP key."""
        toolbox = create_mcp_toolbox_app()

        async def _get_db_override():
            yield integration_db_session

        toolbox.dependency_overrides[get_db] = _get_db_override
        async with AsyncClient(
            transport=ASGITransport(app=toolbox), base_url="http://test"
        ) as client:
            await _make_user_client(
                client,
                toolbox,
                integration_db_session,
                roles={
                    "global": UserRoleDetailResponse(
                        role=RoleEnum.ipper_admin, is_inherited=False, op_detail=None
                    )
                },
                email="mcp-stats@fnccr.asso.fr",
            )
            yield client

    @pytest.fixture
    async def comptes(self, integration_db_session, op, op2):
        """op has a direct account, op2 is only reached by an inherited one."""
        db = integration_db_session
        alice = await UserFactory.create(db)
        bob = await UserFactory.create(db)
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.admin),
                UserRole(
                    user_id=bob.id,
                    op_id=op2.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
            ]
        )
        await db.commit()

    async def test_par_organisme_matches_the_partner_route(
        self, async_integration_client, toolbox_client, stats_key, comptes, op, op2
    ):
        """
        GIVEN op with a direct account and op2 only reached by an inherited one
        WHEN statistiques_par_organisme and GET /stats/organismes, without then
             with inclureHerites
        THEN both return the same lines, op2 only with the parameter
        """
        for params, attendus in (
            ({}, [op.id]),
            ({"inclureHerites": "true"}, sorted([op.id, op2.id])),
        ):
            outil = await toolbox_client.get("/statistiques/organismes", params=params)
            route = await async_integration_client.get(
                partner_url("stats/organismes"),
                params=params,
                headers=_auth(stats_key),
            )
            assert outil.status_code == 200
            assert route.status_code == 200
            organismes = outil.json()["organismes"]
            assert organismes == route.json()["organismes"]
            assert [o["opId"] for o in organismes] == attendus

    async def test_organisme_keeps_the_default_perimeter(
        self, toolbox_client, comptes, op, op2
    ):
        """
        GIVEN op with a direct account and op2 only reached by an inherited one
        WHEN statistiques_organisme on each
        THEN op gets its line; op2 gets a 404, as an OP without any direct role
        """
        r = await toolbox_client.get(f"/statistiques/organismes/{op.id}")
        assert r.status_code == 200
        assert r.json()["opId"] == op.id
        assert r.json()["couverture"] == "directe"

        r = await toolbox_client.get(f"/statistiques/organismes/{op2.id}")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# Partner stats: account list (/stats/comptes)
# ---------------------------------------------------------------------------


class TestPartnerStatsComptes:
    """``GET /stats/comptes``: global ``stats:read`` scope, every account and its
    action days, optionally from a given day."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    async def test_missing_key_returns_401(self, async_integration_client):
        """
        GIVEN no partner key
        WHEN GET /stats/comptes
        THEN 401
        """
        r = await async_integration_client.get(partner_url("stats/comptes"))
        assert r.status_code == 401

    async def test_op_scoped_key_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key holding stats:read on one OP only
        WHEN GET /stats/comptes
        THEN 403: the route needs the global scope
        """
        full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
        r = await async_integration_client.get(
            partner_url("stats/comptes"), headers=_auth(full_key)
        )
        assert r.status_code == 403

    async def test_actions_depuis_before_minimum_returns_422(
        self, async_integration_client, stats_key
    ):
        """
        GIVEN a global stats:read key
        WHEN GET /stats/comptes with actionsDepuis before MIN_PERIODE_DATE
        THEN 422
        """
        r = await async_integration_client.get(
            partner_url("stats/comptes"),
            params={"actionsDepuis": "2019-12-31"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 422

    async def test_actions_depuis_in_the_future_returns_422(
        self, async_integration_client, stats_key
    ):
        """
        GIVEN a global stats:read key
        WHEN GET /stats/comptes with actionsDepuis in two days, then on the last
             representable year
        THEN 422 for both
        """
        # Two days ahead: clear of the gap between UTC and Europe/Paris.
        futur = date.today() + timedelta(days=2)
        for depuis in (futur.isoformat(), "9999-12-31"):
            r = await async_integration_client.get(
                partner_url("stats/comptes"),
                params={"actionsDepuis": depuis},
                headers=_auth(stats_key),
            )
            assert r.status_code == 422

    async def test_account_with_both_global_roles_shows_the_highest(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN an account holding both global roles, the editor one added first
        WHEN GET /stats/comptes
        THEN roleGlobal is the administrator one
        """
        db = integration_db_session
        compte = await UserFactory.create(db)
        db.add(UserRole(user_id=compte.id, op_id=None, role=RoleEnum.ipper_editor))
        await db.flush()
        db.add(UserRole(user_id=compte.id, op_id=None, role=RoleEnum.ipper_admin))
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/comptes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        (ligne,) = [c for c in r.json()["comptes"] if c["userId"] == str(compte.id)]
        assert ligne["roleGlobal"] == RoleEnum.ipper_admin.value

    async def test_every_account_with_its_action_days(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN Alice (direct role, session, two actions on one day and one on
             another, the late one at 23:30 UTC), Bob (never connected, no name,
             no action) and Ada (IPPER administrator, one action)
        WHEN GET /stats/comptes
        THEN all three are listed with their identity, OP and role; action days
             are distinct, sorted, in Europe/Paris; a never-connected account is
             listed too
        """
        db = integration_db_session
        alice = await UserFactory.create(
            db,
            prenom="Alice",
            nom="A",
            nombre_connexions=2,
            is_active=True,
            created_at=_paris(2026, 4, 10),
        )
        bob = await UserFactory.create(db, prenom=None, nom=None, nombre_connexions=0)
        ada = await UserFactory.create(db, prenom="Ada", nom="Min", nombre_connexions=1)
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=ada.id, op_id=None, role=RoleEnum.ipper_admin),
                _session(alice, _paris(2026, 8, 1)),
                _activity(alice, "UPDATE", "site", _paris(2026, 8, 2), op=op),
                _activity(alice, "UPDATE", "batiment", _paris(2026, 8, 2, 15), op=op),
                # 23:30 UTC on August 15 is already August 16 in Paris.
                _activity(
                    alice,
                    "CREATE",
                    "site",
                    datetime(2026, 8, 15, 23, 30, tzinfo=UTC),
                    op=op,
                ),
                _activity(ada, "UPDATE", "site", _paris(2026, 9, 1), op=op),
                _activity(None, "UPDATE", "pdl", _paris(2026, 9, 2), op=op),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/comptes"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["dateCalcul"]
        comptes = {c["userId"]: c for c in body["comptes"]}

        ligne = comptes[str(alice.id)]
        assert ligne["nom"] == "Alice A"
        assert ligne["email"] == alice.email
        assert ligne["opId"] == op.id
        assert ligne["opNom"] == op.nom
        assert ligne["typeOp"] == op.type_op
        assert ligne["roleGlobal"] is None
        assert ligne["actif"] is True
        assert ligne["creeLe"].startswith("2026-04-10T12:00:00")
        assert ligne["nombreConnexions"] == 2
        assert ligne["derniereConnexion"].startswith("2026-08-01T12:00:00")
        assert ligne["joursAction"] == ["2026-08-02", "2026-08-16"]

        ligne = comptes[str(bob.id)]
        assert ligne["nom"] == bob.email
        assert ligne["opId"] is None
        assert ligne["typeOp"] is None
        assert ligne["nombreConnexions"] == 0
        assert ligne["derniereConnexion"] is None
        assert ligne["joursAction"] == []

        ligne = comptes[str(ada.id)]
        assert ligne["roleGlobal"] == RoleEnum.ipper_admin.value
        assert ligne["joursAction"] == ["2026-09-01"]

    async def test_actions_depuis_keeps_recent_days_and_every_account(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN Alice with actions on August 2 and 16, Bob with one on August 2
        WHEN GET /stats/comptes?actionsDepuis=2026-08-16
        THEN Alice keeps the day of the bound, Bob stays listed without any day
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        bob = await UserFactory.create(db, prenom="Bob", nom="B")
        db.add_all(
            [
                _activity(alice, "UPDATE", "site", _paris(2026, 8, 2), op=op),
                _activity(alice, "UPDATE", "site", _paris(2026, 8, 16), op=op),
                _activity(bob, "UPDATE", "site", _paris(2026, 8, 2), op=op),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/comptes"),
            params={"actionsDepuis": "2026-08-16"},
            headers=_auth(stats_key),
        )
        assert r.status_code == 200
        comptes = {c["userId"]: c for c in r.json()["comptes"]}
        assert comptes[str(alice.id)]["joursAction"] == ["2026-08-16"]
        assert comptes[str(bob.id)]["joursAction"] == []


# ---------------------------------------------------------------------------
# Partner stats: crossed counters (/stats/croisements)
# ---------------------------------------------------------------------------


class TestPartnerStatsCroisements:
    """``GET /stats/croisements``: global ``stats:read`` scope, one line per
    observed combination of criteria."""

    @pytest.fixture
    async def stats_key(self, integration_db_session):
        full_key, _ = await _seed_key(
            integration_db_session, [], global_scopes=["stats:read"]
        )
        return full_key

    async def test_op_scoped_key_returns_403(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN a key holding stats:read on one OP only
        WHEN GET /stats/croisements
        THEN 403: the route needs the global scope
        """
        full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
        r = await async_integration_client.get(
            partner_url("stats/croisements"), headers=_auth(full_key)
        )
        assert r.status_code == 403

    async def test_sites_per_op_and_combination(
        self, async_integration_client, integration_db_session, stats_key, op, op2
    ):
        """
        GIVEN op (direct role) with: a complete, verified and revised site with
             a building and a PDL holding 3 months; two identical incomplete
             sites with a building and a PDL holding 2 months and a yearly total;
             a site with an off-network PDL holding a delivery; op2 (inherited
             role) with an empty site; a third OP without any role with a site
        WHEN GET /stats/croisements
        THEN each combination has its line, identical sites are summed, neither
             the yearly total nor a single delivery counts as a month, and the OP
             without a role lands under op_id None
        """
        db = integration_db_session
        sans_role = await OrganismePublicFactory.create(db)
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(
                    user_id=alice.id,
                    op_id=op2.id,
                    role=RoleEnum.reader,
                    is_inherited=True,
                ),
            ]
        )

        complet = await SiteFactory.create(
            db, op=op, est_incomplet=False, est_verifie=True
        )
        await BatimentFactory.create(db, site=complet)
        pdl_complet = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(db, pdl=pdl_complet, site=complet)
        for mois in (1, 2, 3):
            await ConsommationPDLFactory.create(db, pdl=pdl_complet, mois=mois)
        db.add(
            _activity(
                alice, "UPDATE", "site", _paris(2026, 8, 2), op=op, entity_id=complet.id
            )
        )

        for _ in range(2):
            incomplet = await SiteFactory.create(db, op=op, est_incomplet=True)
            await BatimentFactory.create(db, site=incomplet)
            pdl = await PDLElectriciteFactory.create(db, op=op)
            await DistributionPDLSitesFactory.create(db, pdl=pdl, site=incomplet)
            await ConsommationPDLFactory.create(db, pdl=pdl, annee=2025, mois=2)
            await ConsommationPDLFactory.create(db, pdl=pdl, annee=2025, mois=3)
            await ConsommationPDLFactory.create(
                db, pdl=pdl, annee=2024, mois=1, periodicite="annuelle"
            )

        livre = await SiteFactory.create(db, op=op, est_incomplet=True)
        hors_reseau = await PDLOffNetworkFactory.create(
            db, op=op, type_energie=EnergyTypeEnum.fioul_domestique.value, unit="litre"
        )
        await DistributionPDLSitesFactory.create(db, pdl=hors_reseau, site=livre)
        await LivraisonFactory.create(db, pdl=hors_reseau, pdl_id=hors_reseau.id)

        await SiteFactory.create(db, op=op2, est_incomplet=True)
        await SiteFactory.create(db, op=sans_role, est_incomplet=True)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/croisements"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["dateCalcul"]

        def ligne(op_id, **criteres):
            return {
                "opId": op_id,
                "complet": False,
                "avecBatiment": False,
                "avecPdl": False,
                "avecDonnee": False,
                "avecTroisMoisDonnee": False,
                "verifie": False,
                "revu": False,
                "sites": 1,
                "batiments": 0,
                **criteres,
            }

        sites = body["sites"]
        attendues = [
            ligne(
                op.id,
                complet=True,
                avecBatiment=True,
                avecPdl=True,
                avecDonnee=True,
                avecTroisMoisDonnee=True,
                verifie=True,
                revu=True,
                batiments=1,
            ),
            ligne(
                op.id,
                avecBatiment=True,
                avecPdl=True,
                avecDonnee=True,
                sites=2,
                batiments=2,
            ),
            ligne(op.id, avecPdl=True, avecDonnee=True),
            ligne(op2.id),
            ligne(None),
        ]
        assert len(sites) == len(attendues)
        for attendue in attendues:
            assert attendue in sites

    async def test_un_compteur_d_eau_donne_une_donnee_au_site_sans_trois_mois(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN two OPs, each with one site: the first one carries a water meter
             holding an annual volume, the second a water meter without any
        WHEN GET /stats/croisements
        THEN both sites are avecPdl, only the first is avecDonnee, and an annual
             water volume never counts as three months of data
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        for with_volume in (True, False):
            op = await OrganismePublicFactory.create(db)
            db.add(UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor))
            site = await SiteFactory.create(db, op=op)
            eau = await PDLEauFactory.create(db, op=op)
            await DistributionPDLSitesFactory.create(db, pdl=eau, site=site)
            if with_volume:
                await ConsommationEauFactory.create(db, pdl=eau, annee=2025)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/croisements"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        sites = r.json()["sites"]
        assert len(sites) == 2
        assert all(ligne["avecPdl"] for ligne in sites)
        assert sorted(ligne["avecDonnee"] for ligne in sites) == [False, True]
        assert not any(ligne["avecTroisMoisDonnee"] for ligne in sites)

    async def test_livraisons_couvrent_trois_mois(
        self, async_integration_client, integration_db_session, stats_key
    ):
        """
        GIVEN three OPs, each with an off-network PDL on one site: deliveries
             exactly 3 calendar months apart, one day short of it, and three
             deliveries within a single month
        WHEN GET /stats/croisements
        THEN only the first OP's site has three months of data, all have data
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        attendus = {}
        for dates, trois_mois in (
            ((date(2025, 1, 10), date(2025, 4, 10)), True),
            ((date(2025, 1, 10), date(2025, 4, 9)), False),
            ((date(2025, 1, 10), date(2025, 1, 15), date(2025, 1, 20)), False),
        ):
            op = await OrganismePublicFactory.create(db)
            db.add(UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor))
            site = await SiteFactory.create(db, op=op)
            pdl = await PDLOffNetworkFactory.create(
                db,
                op=op,
                type_energie=EnergyTypeEnum.fioul_domestique.value,
                unit="litre",
            )
            await DistributionPDLSitesFactory.create(db, pdl=pdl, site=site)
            for jour in dates:
                await LivraisonFactory.create(
                    db, pdl=pdl, pdl_id=pdl.id, date_livraison=jour
                )
            attendus[op.id] = trois_mois
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/croisements"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        sites = r.json()["sites"]
        assert {
            ligne["opId"]: ligne["avecTroisMoisDonnee"] for ligne in sites
        } == attendus
        assert all(ligne["avecDonnee"] for ligne in sites)

    async def test_batiments_per_combination(
        self, async_integration_client, integration_db_session, stats_key, op
    ):
        """
        GIVEN two identical buildings with a surface and one without, on a complete
             site revised by a user; a building with other raw values on an
             incomplete site
        WHEN GET /stats/croisements
        THEN identical buildings are summed under the raw values, the construction
             period uses the /stats ranges and no OP is exposed
        """
        db = integration_db_session
        alice = await UserFactory.create(db, prenom="Alice", nom="A")
        revu = await SiteFactory.create(db, op=op, est_incomplet=False)
        db.add(
            _activity(
                alice, "UPDATE", "site", _paris(2026, 8, 2), op=op, entity_id=revu.id
            )
        )
        for surface in (100.0, 50.5, None):
            await BatimentFactory.create(db, site=revu, surface_plancher=surface)
        autre = await SiteFactory.create(db, op=op, est_incomplet=True)
        await BatimentFactory.create(
            db,
            site=autre,
            usage_principal=None,
            annee_construction=None,
            est_chauffe_refroidi=None,
            niveau_hpe="atteint",
            source_surface_plancher=None,
            surface_plancher=None,
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/croisements"), headers=_auth(stats_key)
        )
        assert r.status_code == 200
        batiments = r.json()["batiments"]
        assert len(batiments) == 2
        assert {
            "siteComplet": True,
            "siteVerifie": False,
            "siteRevu": True,
            "typeOp": op.type_op,
            "usage": UsageBatimentEnum.ecole.value,
            "chauffeRefroidi": True,
            "niveauHpe": "non_renseigne",
            "periodeConstruction": "1971_2000",
            "sourceSurface": "utilisateur",
            "batiments": 3,
            "batimentsAvecSurface": 2,
            "surfaceM2": 150.5,
        } in batiments
        assert {
            "siteComplet": False,
            "siteVerifie": False,
            "siteRevu": False,
            "typeOp": op.type_op,
            "usage": None,
            "chauffeRefroidi": None,
            "niveauHpe": "atteint",
            "periodeConstruction": "non_renseigne",
            "sourceSurface": None,
            "batiments": 1,
            "batimentsAvecSurface": 0,
            "surfaceM2": 0.0,
        } in batiments


# ---------------------------------------------------------------------------
# Partner stats: reporting insights (collecte, territoires, flottes, intensite)
# ---------------------------------------------------------------------------


def _mois_relatif(decalage: int) -> tuple[int, int]:
    """(year, month) of the month ``decalage`` months before the current one."""
    today = today_paris()
    rang = today.year * 12 + today.month - 1 - decalage
    return rang // 12, rang % 12 + 1


@pytest.fixture
async def insights_key(integration_db_session):
    full_key, _ = await _seed_key(
        integration_db_session, [], global_scopes=["stats:read"]
    )
    return full_key


@pytest.mark.parametrize(
    "endpoint",
    ["stats/collecte", "stats/territoires", "stats/flottes", "stats/intensite"],
)
async def test_insights_endpoints_refuse_op_scoped_keys(
    async_integration_client, integration_db_session, op, endpoint
):
    full_key, _ = await _seed_key(integration_db_session, ["stats:read"], ops=[op])
    r = await async_integration_client.get(
        partner_url(endpoint), headers=_auth(full_key)
    )
    assert r.status_code == 403


class TestPartnerStatsInsightsPatrimoine:
    """``GET /stats``: construction periods, floor area per usage, per site
    class and per data origin, monthly consumptions."""

    async def test_surfaces_et_periodes(
        self, async_integration_client, integration_db_session, insights_key, op
    ):
        """
        GIVEN five bâtiments on one site (built 1900, 1960, 1980, 2010 and
             unknown; schools and town halls; surfaces entered, from OPERAT,
             from URBS or missing) and five more sites of 400 to 5 000 m²
        WHEN GET /stats
        THEN the bâtiments are bucketed by period with their m², the usages and
             sources sum their surfaces, and the sites fall in their class (the
             lower bound included, a site without surface apart)
        """
        db = integration_db_session
        site = await SiteFactory.create(db, op=op)
        for annee, usage, surface, source in (
            (1900, "ECOLE", 100.0, "utilisateur"),
            (1960, "MAIRIE", 200.0, "utilisateur"),
            (1980, "ECOLE", 300.0, "operat"),
            (2010, "ECOLE", None, None),
            (None, "MAIRIE", 50.0, "urbs"),
        ):
            await BatimentFactory.create(
                db,
                site=site,
                annee_construction=annee,
                usage_principal=usage,
                surface_plancher=surface,
                source_surface_plancher=source,
            )
        for surface in (400.0, 500.0, 1000.0, 4999.0, 5000.0):
            await SiteFactory.create(db, op=op, surface_totale=surface)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["batimentsParPeriodeConstruction"] == [
            {"periode": "avant_1948", "batiments": 1, "surfaceM2": 100.0},
            {"periode": "1948_1970", "batiments": 1, "surfaceM2": 200.0},
            {"periode": "1971_2000", "batiments": 1, "surfaceM2": 300.0},
            {"periode": "apres_2000", "batiments": 1, "surfaceM2": 0.0},
            {"periode": "non_renseigne", "batiments": 1, "surfaceM2": 50.0},
        ]
        assert body["surfacesParUsage"] == [
            {
                "usage": "ECOLE",
                "batiments": 3,
                "batimentsAvecSurface": 2,
                "surfaceM2": 400.0,
            },
            {
                "usage": "MAIRIE",
                "batiments": 2,
                "batimentsAvecSurface": 2,
                "surfaceM2": 250.0,
            },
        ]
        assert {
            s["source"]: (s["batiments"], s["surfaceM2"])
            for s in body["surfacesParSource"]
        } == {
            "utilisateur": (2, 300.0),
            "operat": (1, 300.0),
            "urbs": (1, 50.0),
        }
        assert body["sitesParClasseSurface"] == [
            {"classe": "moins_500", "sites": 1, "surfaceM2": 400.0},
            {"classe": "500_1000", "sites": 1, "surfaceM2": 500.0},
            {"classe": "1000_5000", "sites": 2, "surfaceM2": 5999.0},
            {"classe": "5000_plus", "sites": 1, "surfaceM2": 5000.0},
            {"classe": "non_renseigne", "sites": 1, "surfaceM2": 0.0},
        ]

    async def test_consommations_par_mois(
        self, async_integration_client, integration_db_session, insights_key, op
    ):
        """
        GIVEN electricity consumptions last month (one entered, one from Enedis
             only), a conflict settled in favour of Enedis two months ago, a gas
             consumption last month, a gas PDL counted in m3 last month, and
             rows of the current month and of 37 months ago
        WHEN GET /stats
        THEN only the 36 complete months are summed per month and energy, with
             the retained value and the share coming from Enedis, and the m3
             are left out of the kWh
        """
        db = integration_db_session
        m1, m2, en_cours, trop_ancien = (
            _mois_relatif(1),
            _mois_relatif(2),
            _mois_relatif(0),
            _mois_relatif(37),
        )
        api = {
            "api_provider": "enedis",
            "api_updated_at": datetime.now(UTC),
            "api_nature": "B",
        }
        saisie = await PDLElectriciteFactory.create(db, op=op)
        enedis = await PDLElectriciteFactory.create(db, op=op)
        gaz = await PDLGazNaturelFactory.create(db, op=op, type_energie="gaz_naturel")
        gaz_m3 = await PDLGazNaturelFactory.create(
            db, op=op, type_energie="gaz_naturel", unit="m3"
        )
        for pdl, (annee, mois), valeurs in (
            (saisie, m1, {"consommation": 100.0}),
            (enedis, m1, {"consommation": None, "consommation_api": 50.0, **api}),
            (
                saisie,
                m2,
                {
                    "consommation": 10.0,
                    "consommation_api": 20.0,
                    "source_retenue": "api",
                    **api,
                },
            ),
            (gaz, m1, {"consommation": 300.0}),
            (gaz_m3, m1, {"consommation": 7000.0}),
            (saisie, en_cours, {"consommation": 999.0}),
            (saisie, trop_ancien, {"consommation": 999.0}),
        ):
            await ConsommationPDLFactory.create(
                db, pdl=pdl, annee=annee, mois=mois, **valeurs
            )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        # The yearly total also counts the current month.
        annee_courante = today_paris().year
        lignes_annee = [
            (pdl, kwh)
            for pdl, (annee, _), kwh in (
                ("saisie", m1, 100.0),
                ("enedis", m1, 50.0),
                ("saisie", m2, 20.0),
                ("gaz", m1, 300.0),
                ("saisie", en_cours, 999.0),
            )
            if annee == annee_courante
        ]
        assert body["consommationsAnnee"] == {
            "annee": annee_courante,
            "kwhTotal": sum(kwh for _, kwh in lignes_annee),
            "pdlsAvecConsommation": len({pdl for pdl, _ in lignes_annee}),
        }
        mois_1, mois_2 = (f"{date(*m, 1):%Y-%m}" for m in (m1, m2))
        assert [
            (c["mois"], c["energie"], c["kwh"], c["kwhTelereleves"], c["pdls"])
            for c in body["consommationsParMois"]
        ] == [
            (mois_2, "electricite", 20.0, 20.0, 1),
            (mois_1, "electricite", 150.0, 50.0, 2),
            (mois_1, "gaz_naturel", 300.0, 0.0, 1),
        ]


class TestPartnerStatsCollecte:
    """``GET /stats/collecte``: consents, Enedis PDL chain, failures and the
    weekly volume of readings written by the collection."""

    async def test_collecte(
        self, async_integration_client, integration_db_session, insights_key, op, op2
    ):
        """
        GIVEN op with active Enedis and GRDF consents, op2 with a revoked Enedis
             consent; five electricity PDLs: recognised by Enedis and synced
             with its history (op), recognised but rejected after the consent
             was revoked (op2), recognised and covered but failing (op), a
             non-PRM identifier, a PRM never recognised whose last attempt
             failed without code; Enedis readings this week and three weeks
             ago, plus a user action, another system actor and an old reading
        WHEN GET /stats/collecte
        THEN the consents are counted per provider and month, the PDL counters
             narrow down step by step, failures of covered PDLs only are grouped
             by SGE code and the 26 weeks list only the Enedis readings of the
             window
        """
        db = integration_db_session
        db.add_all(
            [
                ConsentementCollecte(
                    op_id=op.id, provider="enedis", granted_at=_paris(2026, 9, 10)
                ),
                ConsentementCollecte(
                    op_id=op.id, provider="grdf", granted_at=_paris(2026, 9, 12)
                ),
                ConsentementCollecte(
                    op_id=op2.id,
                    provider="enedis",
                    status="revoked",
                    granted_at=_paris(2026, 8, 5),
                    revoked_at=_paris(2026, 8, 20),
                ),
            ]
        )
        synchronise = await PDLElectriciteFactory.create(
            db, op=op, pdl_identifier="12345678901234", distributeur="enedis"
        )
        rejete = await PDLElectriciteFactory.create(
            db, op=op2, pdl_identifier="12345678901235", distributeur="enedis"
        )
        en_echec = await PDLElectriciteFactory.create(
            db, op=op, pdl_identifier="12345678901237", distributeur="enedis"
        )
        await PDLElectriciteFactory.create(db, op=op, pdl_identifier="ABC")
        jamais_reconnu = await PDLElectriciteFactory.create(
            db, op=op, pdl_identifier="12345678901236"
        )
        now = datetime.now(UTC)
        db.add_all(
            [
                PDLSyncState(
                    pdl_id=synchronise.id,
                    provider="enedis",
                    last_attempt_at=now,
                    last_success_at=now,
                    backfill_completed_at=now,
                ),
                PDLSyncState(
                    pdl_id=rejete.id,
                    provider="enedis",
                    last_attempt_at=now,
                    last_error="refus",
                    last_sge_code="SGT4G2",
                ),
                PDLSyncState(
                    pdl_id=en_echec.id,
                    provider="enedis",
                    last_attempt_at=now,
                    last_error="introuvable",
                    last_sge_code="SGT4F6",
                ),
                PDLSyncState(
                    pdl_id=jamais_reconnu.id,
                    provider="enedis",
                    last_attempt_at=now,
                    last_error="erreur",
                ),
            ]
        )
        alice = await UserFactory.create(db, prenom="Alice", nom="A")

        def releve(created_at, user_name="Système (Enedis)", user=None):
            ligne = _activity(user, "CREATE", "consommation_pdl", created_at, op=op)
            if user is None:
                ligne.user_name = user_name
            return ligne

        db.add_all(
            [
                releve(now),
                releve(now),
                releve(now - timedelta(weeks=3)),
                releve(now, user=alice),
                releve(now, user_name="Système (GRDF)"),
                releve(now - timedelta(weeks=30)),
            ]
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/collecte"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        consentements = {c["provider"]: c for c in body["consentements"]}
        assert consentements["enedis"] == {
            "provider": "enedis",
            "actifs": 1,
            "revoques": 1,
            "organismes": 1,
            "parMois": [
                {"mois": "2026-08", "accordes": 1},
                {"mois": "2026-09", "accordes": 1},
            ],
        }
        assert consentements["grdf"]["actifs"] == 1
        assert body["pdlElectricite"] == {
            "total": 5,
            "avecPrm": 4,
            "reconnusEnedis": 3,
            "couvertsConsentement": 2,
            "synchronises": 1,
            "historiqueComplet": 1,
        }
        # le refus d'op2 (consentement révoqué) et l'échec du PRM jamais
        # reconnu sortent du périmètre de la collecte
        assert {e["code"]: e["pdls"] for e in body["echecs"]} == {"SGT4F6": 1}
        semaines = body["relevesParSemaine"]
        assert len(semaines) == 26
        lundi = today_paris() - timedelta(days=today_paris().weekday())
        assert semaines[-1] == {"semaine": lundi.isoformat(), "releves": 2}
        assert semaines[-4]["releves"] == 1
        assert sum(s["releves"] for s in semaines) == 3


class TestPartnerStatsTerritoires:
    """``GET /stats/territoires``: sites placed by their address, OPs with an
    account in the département holding most of their sites."""

    async def test_territoires(
        self, async_integration_client, integration_db_session, insights_key, op, op2
    ):
        """
        GIVEN op (with an account, two PDLs, an active consent) owning two sites
             in Isère and one in the Rhône; op2 (no account) owning sites in the
             Rhône, La Réunion, Corse-du-Sud and one without address; a third OP
             with an account but no localised site
        WHEN GET /stats/territoires
        THEN each département sums its sites and m², op is attached to Isère
             with its PDLs and consent, and the unplaceable sites and OPs are
             counted apart
        """
        db = integration_db_session
        sans_site = await OrganismePublicFactory.create(db)
        alice = await UserFactory.create(db)
        db.add_all(
            [
                UserRole(user_id=alice.id, op_id=op.id, role=RoleEnum.editor),
                UserRole(user_id=alice.id, op_id=sans_site.id, role=RoleEnum.reader),
                ConsentementCollecte(op_id=op.id, provider="enedis"),
            ]
        )

        async def site(owner, code_insee, surface):
            adresse = await AdresseFactory.create(db, code_insee=code_insee)
            return await SiteFactory.create(
                db, op=owner, adresse_principale=adresse, surface_totale=surface
            )

        await site(op, "38185", 100.0)
        await site(op, "38421", 200.0)
        await site(op, "69123", 300.0)
        await site(op2, "69123", 400.0)
        await site(op2, "97411", 50.0)
        await site(op2, "2A004", 10.0)
        await SiteFactory.create(db, op=op2, adresse_principale_id=None)
        await PDLElectriciteFactory.create(db, op=op)
        await PDLElectriciteFactory.create(db, op=op)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/territoires"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["departements"] == [
            {
                "code": "2A",
                "sites": 1,
                "surfaceM2": 10.0,
                "sitesOrganismesAvecCompte": 0,
                "organismesAvecCompte": 0,
                "pdls": 0,
                "consentements": 0,
            },
            {
                "code": "38",
                "sites": 2,
                "surfaceM2": 300.0,
                "sitesOrganismesAvecCompte": 2,
                "organismesAvecCompte": 1,
                "pdls": 2,
                "consentements": 1,
            },
            {
                "code": "69",
                "sites": 2,
                "surfaceM2": 700.0,
                "sitesOrganismesAvecCompte": 1,
                "organismesAvecCompte": 0,
                "pdls": 0,
                "consentements": 0,
            },
            {
                "code": "974",
                "sites": 1,
                "surfaceM2": 50.0,
                "sitesOrganismesAvecCompte": 0,
                "organismesAvecCompte": 0,
                "pdls": 0,
                "consentements": 0,
            },
        ]
        assert body["sitesSansDepartement"] == 1
        assert body["organismesSansDepartement"] == 1


class TestPartnerStatsFlottes:
    """``GET /stats/flottes``: declared vehicles per year, and over the OPs that
    declared every year."""

    async def test_flottes(
        self, async_integration_client, integration_db_session, insights_key, op, op2
    ):
        """
        GIVEN op declaring its fleet every year since 2021 and this year too,
             op2 declaring only last year, a third OP with an all-zero row, a
             fourth one entering 5 000 kWh of diesel without vehicle count
        WHEN GET /stats/flottes
        THEN every declaration counts per year, the all-zero row does not, the
             kWh without vehicle count are kept without counting the OP, and the
             constant perimeter keeps op alone over 2021 to last year
        """
        db = integration_db_session
        derniere = today_paris().year - 1
        for annee in range(2021, derniere + 2):
            await ConsommationVehiculeFactory.create(db, op_id=op.id, annee=annee)
        await ConsommationVehiculeFactory.create(db, op_id=op2.id, annee=derniere)
        vide = await OrganismePublicFactory.create(db)
        await ConsommationVehiculeZeroFactory.create(db, op_id=vide.id, annee=derniere)
        sans_nombre = await OrganismePublicFactory.create(db)
        await ConsommationVehiculeZeroFactory.create(
            db, op_id=sans_nombre.id, annee=derniere, diesel_kwh=5000.0
        )
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/flottes"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        une = {"essence": 10, "diesel": 12, "gaz": 4, "electrique": 8}
        par_annee = {a["annee"]: a for a in body["parAnnee"]}
        assert sorted(par_annee) == list(range(2021, derniere + 2))
        assert par_annee[2021]["organismes"] == 1
        assert par_annee[2021]["vehicules"] == une
        assert par_annee[derniere]["organismes"] == 2
        assert par_annee[derniere]["vehicules"] == {k: 2 * v for k, v in une.items()}
        assert par_annee[derniere]["kwh"]["diesel"] == 2 * 14550.0 + 5000.0
        perimetre = body["perimetreConstant"]
        assert (perimetre["anneeDebut"], perimetre["anneeFin"]) == (2021, derniere)
        assert perimetre["organismes"] == 1
        assert [a["annee"] for a in perimetre["parAnnee"]] == list(
            range(2021, derniere + 1)
        )
        assert all(a["vehicules"] == une for a in perimetre["parAnnee"])


class TestPartnerStatsIntensite:
    """``GET /stats/intensite``: kWh/m² quartiles per usage over the sites
    fully measured last year."""

    async def test_intensite(
        self, async_integration_client, integration_db_session, insights_key, op
    ):
        """
        GIVEN last year: two schools of 1 000 and 500 m² whose electricity PDL
             has 12 months of 1 000 kWh, a town hall of 100 m² with 12 months of
             100 kWh, a town hall whose bâtiments have no surface (declared site
             surface of 200 m²) with 12 months of 1 000 kWh of gas; and schools
             left out: 11 months only, no surface, a fuel PDL beside a complete
             one, a gas PDL counted in m3 beside a complete one, a bâtiment
             without surface beside a known one, one bâtiment of two supplied
        WHEN GET /stats/intensite
        THEN only the four measured sites count, with the quartiles of their
             kWh/m² per usage and the all-electric ones apart
        """
        db = integration_db_session
        annee = today_paris().year - 1

        async def site_mesure(
            usage, surface, kwh_par_mois, mois=12, hors_reseau=False, eau=False
        ):
            site = await SiteFactory.create(
                db, op=op, usage_principal=usage, surface_totale=surface
            )
            pdl = await PDLElectriciteFactory.create(db, op=op)
            await DistributionPDLSitesFactory.create(
                db, pdl=pdl, site=site, percentage=100
            )
            for m in range(1, mois + 1):
                await ConsommationPDLFactory.create(
                    db, pdl=pdl, annee=annee, mois=m, consommation=kwh_par_mois
                )
            if eau:
                # A water meter is not an energy: beside a complete electric
                # meter it neither makes the site incomplete nor breaks its
                # all-electric reading.
                compteur_eau = await PDLEauFactory.create(db, op=op)
                await DistributionPDLSitesFactory.create(
                    db, pdl=compteur_eau, site=site, percentage=100
                )
            if hors_reseau:
                fioul = await PDLOffNetworkFactory.create(
                    db,
                    op=op,
                    type_energie=EnergyTypeEnum.fioul_domestique.value,
                    unit="L",
                )
                await DistributionPDLSitesFactory.create(
                    db, pdl=fioul, site=site, percentage=100
                )

        await site_mesure("ECOLE", 1000.0, 1000.0, eau=True)
        await site_mesure("ECOLE", 500.0, 1000.0)
        await site_mesure("MAIRIE", 100.0, 100.0)
        await site_mesure("ECOLE", 2000.0, 1000.0, mois=11)
        await site_mesure("ECOLE", 0.0, 1000.0)
        await site_mesure("ECOLE", 1000.0, 1000.0, hors_reseau=True)

        # gaz réseau en m3 : pas de facteur kWh, le site n'est pas mesurable
        site_m3 = await SiteFactory.create(
            db, op=op, usage_principal="ECOLE", surface_totale=1000.0
        )
        for fabrique, unit in (
            (PDLElectriciteFactory, "kwh"),
            (PDLGazNaturelFactory, "m3"),
        ):
            pdl = await fabrique.create(db, op=op, unit=unit)
            await DistributionPDLSitesFactory.create(
                db, pdl=pdl, site=site_m3, percentage=100
            )
            for m in range(1, 13):
                await ConsommationPDLFactory.create(
                    db, pdl=pdl, annee=annee, mois=m, consommation=1000.0
                )

        async def douze_mois(pdl, kwh_par_mois):
            for m in range(1, 13):
                await ConsommationPDLFactory.create(
                    db, pdl=pdl, annee=annee, mois=m, consommation=kwh_par_mois
                )

        # surface partielle : un bâtiment sur deux sans surface
        partiel = await SiteFactory.create(
            db,
            op=op,
            usage_principal="ECOLE",
            surface_totale=1000.0,
            surfaces_manquantes=1,
        )
        await BatimentFactory.create(db, site=partiel, surface_plancher=1000.0)
        await BatimentFactory.create(db, site=partiel, surface_plancher=None)
        pdl = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(
            db, pdl=pdl, site=partiel, percentage=100
        )
        await douze_mois(pdl, 1000.0)

        # mode bâtiments : un seul des deux bâtiments desservi
        moitie = await SiteFactory.create(
            db,
            op=op,
            usage_principal="ECOLE",
            surface_totale=2000.0,
            surfaces_manquantes=0,
        )
        desservi = await BatimentFactory.create(
            db, site=moitie, surface_plancher=1000.0
        )
        await BatimentFactory.create(db, site=moitie, surface_plancher=1000.0)
        pdl = await PDLElectriciteFactory.create(db, op=op)
        await DistributionPDLBatimentsFactory.create(
            db, pdl=pdl, batiment=desservi, percentage=100
        )
        await douze_mois(pdl, 1000.0)

        # repli sur la surface déclarée du site : aucun bâtiment n'a de surface
        repli = await SiteFactory.create(
            db,
            op=op,
            usage_principal="MAIRIE",
            surface_totale=200.0,
            surfaces_manquantes=2,
        )
        await BatimentFactory.create(db, site=repli, surface_plancher=None)
        await BatimentFactory.create(db, site=repli, surface_plancher=None)
        gaz = await PDLGazNaturelFactory.create(db, op=op)
        await DistributionPDLSitesFactory.create(
            db, pdl=gaz, site=repli, percentage=100
        )
        await douze_mois(gaz, 1000.0)
        await db.commit()

        r = await async_integration_client.get(
            partner_url("stats/intensite"), headers=_auth(insights_key)
        )
        assert r.status_code == 200
        body = r.json()
        assert body["annee"] == annee
        assert body["sitesMesurables"] == 4
        assert body["parUsage"] == [
            {
                "usage": "ECOLE",
                "sites": 2,
                "sitesToutElectriques": 2,
                "q1": 15.0,
                "mediane": 18.0,
                "q3": 21.0,
            },
            {
                "usage": "MAIRIE",
                "sites": 2,
                "sitesToutElectriques": 1,
                "q1": 24.0,
                "mediane": 36.0,
                "q3": 48.0,
            },
        ]


class TestPartnerPDLWaterMeter:
    """``GET /pdl`` and ``GET /pdl/{id}``: the water meter variant of the
    contract (type ``eau``, m³ and the water operator)."""

    async def test_a_water_meter_is_returned_by_the_pdl_routes(
        self, async_integration_client, integration_db_session, op
    ):
        """
        GIVEN an OP holding an electricity PDL and a water meter
        WHEN GET /pdl?opId= then GET /pdl/{id} on the water meter
        THEN the water meter comes back as the eau variant, with its unit and
             its water operator, and the electricity one is untouched
        """
        await PDLElectriciteFactory.create(
            session=integration_db_session, op=op, pdl_identifier="12345678901234"
        )
        eau = await PDLEauFactory.create(
            session=integration_db_session,
            op=op,
            pdl_identifier="CPT-EAU-0001",
            distributeur_eau="Veolia",
        )
        full_key, _ = await _seed_key(
            integration_db_session, ["energies_pdl:read"], ops=[op]
        )

        listing = await async_integration_client.get(
            partner_url("pdl"), params={"opId": op.id}, headers=_auth(full_key)
        )
        assert listing.status_code == 200
        by_type = {item["typeEnergie"]: item for item in listing.json()["items"]}
        assert by_type["eau"]["pdlIdentifier"] == "CPT-EAU-0001"
        assert by_type["eau"]["unit"] == "m3"
        assert by_type["eau"]["distributeurEau"] == "Veolia"
        assert by_type["eau"]["mandatStatus"] == "not_applicable"
        assert by_type["electricite"]["unit"] == "kwh"

        detail = await async_integration_client.get(
            partner_url(f"pdl/{eau.id}"), headers=_auth(full_key)
        )
        assert detail.status_code == 200
        assert detail.json()["typeEnergie"] == "eau"
        assert detail.json()["distributeurEau"] == "Veolia"
