"""Integration tests for the Enedis consumption retrieval endpoints.

``POST /pdl/{pdl_id}/fetch-consommations`` defers the ingestion to the
Procrastinate worker, so the queue is replaced by an in-memory connector
(``procrastinate.testing.InMemoryConnector``) — the test lifespan never
opens the real connector. The execution core
(``fetch_and_upsert_consommations_enedis``) is exercised directly against
the real DB with the SGE wrapper patched, covering rows creation,
idempotence and manual-value preservation.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.role import RoleEnum
from app.exceptions.enedis import (
    EnedisSgeApiError,
    EnedisSgeConsentRefusedError,
    EnedisSgeHistoryDepthError,
    EnedisSgePointNotFoundError,
    EnedisSgeTimeoutError,
)
from app.integrations.enedis.mesures_service import MesureMensuelle, history_floor
from app.models.consentement_collecte import ConsentementCollecte
from app.models.consommation_pdl import ConsommationPDL
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.services.consommation_pdl_enedis import (
    fetch_and_upsert_consommations_enedis,
    fetch_consommations_lock,
)

from tests.factory.consommation_pdl import ConsommationPDLFactory
from tests.factory.pdl import PDLGazNaturelFactory, PDLRCURFUFactory
from tests.factory.user_role import UserRoleFactory
from tests.utils import build_api_url


_WRAPPER_PATH = "app.services.consommation_pdl_enedis.consulter_mesures_mensuelles"


def _mesure(
    annee: int, mois: int, kwh: float = 350.0, nature: str = "B"
) -> MesureMensuelle:
    fin = date(annee + (mois == 12), (mois % 12) + 1, 1)
    return MesureMensuelle(
        annee=annee,
        mois=mois,
        valeur_kwh=kwh,
        unite="kwh",
        nature=nature,
        date_debut=date(annee, mois, 1),
        date_fin=fin,
    )


def _q1_2025() -> list[MesureMensuelle]:
    return [
        _mesure(2025, 1, 350.0),
        _mesure(2025, 2, 351.0, nature="E"),
        _mesure(2025, 3, 352.0),
    ]


_Q1_PARAMS = {"dateDebut": "2025-01-01", "dateFin": "2025-03-31"}


async def _grant_enedis_consent(integration_db_session, *, op_id: str, granted_by_id):
    consent = ConsentementCollecte(
        op_id=op_id,
        provider=ConsentementProviderEnum.enedis.value,
        status=ConsentementCollecteStatutEnum.active.value,
        granted_by_id=granted_by_id,
    )
    integration_db_session.add(consent)
    await integration_db_session.commit()


async def _grant_role(
    integration_db_session, pdl_hierarchy, new_user, role: RoleEnum = RoleEnum.editor
):
    _ = await UserRoleFactory.create(
        session=integration_db_session,
        organisme_public=pdl_hierarchy["op"],
        user=new_user,
        role=role,
    )


async def _get_conso_rows(integration_db_session, pdl_id) -> list[ConsommationPDL]:
    result = await integration_db_session.execute(
        select(ConsommationPDL)
        .where(ConsommationPDL.pdl_id == pdl_id)
        .order_by(ConsommationPDL.annee, ConsommationPDL.mois)
    )
    return list(result.scalars().all())


def _url(pdl_id) -> str:
    return build_api_url(f"pdls/{pdl_id}/fetch-consommations")


class TestPDLFetchConsommationsQueue:
    """POST: validations + defer (no ingestion in the request)."""

    async def test_nominal_queues_job_and_returns_202(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 202
        body = response.json()
        assert isinstance(body["jobId"], int)
        assert body["status"] == "queued"
        assert body["dateDebutEffective"] == "2025-01-01"
        assert body["dateFinEffective"] == "2025-03-31"
        assert body["avertissements"] == []

        job = procrastinate_in_memory.jobs[body["jobId"]]
        assert job["args"] == {
            "pdl_id": str(pdl.id),
            "date_debut": "2025-01-01",
            "date_fin": "2025-03-31",
        }
        assert job["queueing_lock"] == fetch_consommations_lock(pdl.id)
        assert job["lock"] == fetch_consommations_lock(pdl.id)
        assert job["status"] == "todo"

        # Nothing ingested in the request: the worker does it later.
        assert await _get_conso_rows(integration_db_session, pdl.id) == []

    async def test_second_post_while_queued_returns_409(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        first = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)
        second = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)

        assert first.status_code == 202
        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1

    async def test_post_while_running_returns_409(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
        simulate_running_job,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        first = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)
        assert first.status_code == 202
        # Simulate the worker picking the job up on a live worker: the
        # queueing_lock no longer applies (it only covers status='todo') and
        # the stalled-job filter does not kick in (the worker is alive), so
        # the explicit doing check must reject.
        simulate_running_job(first.json()["jobId"])

        second = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)

        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1

    async def test_without_consent_returns_403_and_no_job(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 403
        assert procrastinate_in_memory.jobs == {}

    async def test_non_electricite_pdl_returns_400(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        """Neither Enedis nor GRDF serves a heating network PDL."""
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        rcu_pdl = await PDLRCURFUFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            type_energie="rcu",
            pdl_identifier="98765432109876",
        )

        response = await authenticated_async_client.post(
            _url(rcu_pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 400
        assert procrastinate_in_memory.jobs == {}

    async def test_unknown_pdl_returns_404(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)

        response = await authenticated_async_client.post(
            _url(uuid4()), params=_Q1_PARAMS
        )

        assert response.status_code == 404
        assert procrastinate_in_memory.jobs == {}

    async def test_reader_role_returns_404(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        # load_and_authorize hides unauthorized resources behind a 404
        # (non-disclosure), same behavior as the PDL delete endpoint.
        await _grant_role(
            integration_db_session, pdl_hierarchy, new_user, role=RoleEnum.reader
        )
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 404
        assert procrastinate_in_memory.jobs == {}

    async def test_date_debut_before_history_floor_truncated_with_warning(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id), params={"dateDebut": "2020-06-01"}
        )

        assert response.status_code == 202
        body = response.json()
        assert body["dateDebutEffective"] == history_floor(date.today()).isoformat()
        assert any("dateDebut" in w for w in body["avertissements"])
        # The job carries the original request; bounds are recomputed at
        # execution time.
        job = procrastinate_in_memory.jobs[body["jobId"]]
        assert job["args"]["date_debut"] == "2020-06-01"

    async def test_range_entirely_outside_history_depth_returns_422(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id),
            params={"dateDebut": "2020-06-01", "dateFin": "2021-01-31"},
        )

        assert response.status_code == 422
        assert procrastinate_in_memory.jobs == {}

    async def test_date_debut_after_date_fin_returns_422(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = pdl_hierarchy["pdl"]

        response = await authenticated_async_client.post(
            _url(pdl.id),
            params={"dateDebut": "2025-06-01", "dateFin": "2025-02-01"},
        )

        assert response.status_code == 422
        assert procrastinate_in_memory.jobs == {}


class TestPDLFetchConsommationsJobStatus:
    """GET /pdl/{pdl_id}/fetch-consommations/{job_id}."""

    async def _queue_job(
        self, integration_db_session, pdl_hierarchy, client, new_user
    ) -> int:
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=new_user.id,
        )
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        response = await client.post(_url(pdl_hierarchy["pdl"].id), params=_Q1_PARAMS)
        assert response.status_code == 202
        return response.json()["jobId"]

    async def test_queued_job_status(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        job_id = await self._queue_job(
            integration_db_session,
            pdl_hierarchy,
            authenticated_async_client,
            new_user,
        )

        response = await authenticated_async_client.get(
            _url(pdl_hierarchy["pdl"].id), params={"jobId": job_id}
        )

        assert response.status_code == 200
        assert response.json() == {"jobId": job_id, "status": "queued"}

    async def test_failed_job_status(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        job_id = await self._queue_job(
            integration_db_session,
            pdl_hierarchy,
            authenticated_async_client,
            new_user,
        )
        procrastinate_in_memory.jobs[job_id]["status"] = "failed"

        response = await authenticated_async_client.get(
            _url(pdl_hierarchy["pdl"].id), params={"jobId": job_id}
        )

        assert response.status_code == 200
        assert response.json()["status"] == "failed"

    async def test_unknown_job_returns_404(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)

        response = await authenticated_async_client.get(
            _url(pdl_hierarchy["pdl"].id), params={"jobId": 999}
        )

        assert response.status_code == 404

    async def test_job_of_another_pdl_returns_404(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        job_id = await self._queue_job(
            integration_db_session,
            pdl_hierarchy,
            authenticated_async_client,
            new_user,
        )
        other_pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            type_energie="gaz_naturel",
            pdl_identifier="98765432109876",
        )

        response = await authenticated_async_client.get(
            _url(other_pdl.id), params={"jobId": job_id}
        )

        assert response.status_code == 404


class TestFetchAndUpsertConsommationsEnedisCore:
    """Execution core against the real DB (what the worker runs)."""

    async def _setup(self, integration_db_session, pdl_hierarchy, user_token):
        await _grant_enedis_consent(
            integration_db_session,
            op_id=pdl_hierarchy["op"].id,
            granted_by_id=user_token["user"].id,
        )
        return pdl_hierarchy["pdl"]

    async def test_creates_rows_with_api_fields(
        self, pdl_hierarchy, integration_db_session, user_token
    ):
        pdl = await self._setup(integration_db_session, pdl_hierarchy, user_token)

        with patch(_WRAPPER_PATH, AsyncMock(return_value=_q1_2025())):
            summary = await fetch_and_upsert_consommations_enedis(
                integration_db_session,
                pdl,
                date_debut=date(2025, 1, 1),
                date_fin=date(2025, 3, 31),
            )

        assert summary.mois_recuperes == 3
        assert summary.mois_crees == 3
        assert summary.mois_mis_a_jour == 0
        assert summary.date_debut_effective == date(2025, 1, 1)
        assert summary.date_fin_effective == date(2025, 3, 31)

        rows = await _get_conso_rows(integration_db_session, pdl.id)
        assert [(r.annee, r.mois) for r in rows] == [(2025, 1), (2025, 2), (2025, 3)]
        assert [r.consommation_api for r in rows] == [350.0, 351.0, 352.0]
        assert all(r.api_provider == "enedis" for r in rows)
        assert all(r.api_updated_at is not None for r in rows)
        assert [r.api_nature for r in rows] == ["B", "E", "B"]
        # Manual fields untouched on API-created rows
        assert all(r.consommation is None and r.cout is None for r in rows)

    async def test_zero_reading_is_persisted_negative_is_dropped(
        self, pdl_hierarchy, integration_db_session, user_token
    ):
        """ER_040 on the on-demand path: a 0 kWh month (unoccupied building)
        is stored like any other reading, only a negative one is dropped."""
        pdl = await self._setup(integration_db_session, pdl_hierarchy, user_token)
        mesures = [
            _mesure(2025, 1, 0.0),
            _mesure(2025, 2, -5.0),
            _mesure(2025, 3, 352.0),
        ]

        with patch(_WRAPPER_PATH, AsyncMock(return_value=mesures)):
            summary = await fetch_and_upsert_consommations_enedis(
                integration_db_session,
                pdl,
                date_debut=date(2025, 1, 1),
                date_fin=date(2025, 3, 31),
            )

        assert summary.mois_recuperes == 2
        assert summary.mois_crees == 2
        assert len(summary.avertissements) == 1
        assert "02/2025" in summary.avertissements[0]
        assert "01/2025" not in summary.avertissements[0]

        rows = await _get_conso_rows(integration_db_session, pdl.id)
        assert [(r.annee, r.mois) for r in rows] == [(2025, 1), (2025, 3)]
        assert [r.consommation_api for r in rows] == [0.0, 352.0]

    async def test_second_run_is_idempotent(
        self, pdl_hierarchy, integration_db_session, user_token
    ):
        pdl = await self._setup(integration_db_session, pdl_hierarchy, user_token)

        with patch(_WRAPPER_PATH, AsyncMock(return_value=_q1_2025())):
            await fetch_and_upsert_consommations_enedis(
                integration_db_session,
                pdl,
                date_debut=date(2025, 1, 1),
                date_fin=date(2025, 3, 31),
            )
        updated = [
            _mesure(2025, 1, 360.0),
            _mesure(2025, 2, 361.0),
            _mesure(2025, 3, 362.0),
        ]
        with patch(_WRAPPER_PATH, AsyncMock(return_value=updated)):
            second = await fetch_and_upsert_consommations_enedis(
                integration_db_session,
                pdl,
                date_debut=date(2025, 1, 1),
                date_fin=date(2025, 3, 31),
            )

        assert second.mois_crees == 0
        assert second.mois_mis_a_jour == 3

        rows = await _get_conso_rows(integration_db_session, pdl.id)
        assert len(rows) == 3
        assert [r.consommation_api for r in rows] == [360.0, 361.0, 362.0]

    async def test_manual_entry_preserved_on_existing_row(
        self, pdl_hierarchy, integration_db_session, user_token
    ):
        pdl = await self._setup(integration_db_session, pdl_hierarchy, user_token)
        manual = await ConsommationPDLFactory.create(
            session=integration_db_session,
            pdl=pdl,
            pdl_id=pdl.id,
            annee=2025,
            mois=1,
            consommation=1234.56,
            cout=185.50,
            saisie_user_name="Jane Doe",
        )

        with patch(_WRAPPER_PATH, AsyncMock(return_value=_q1_2025())):
            summary = await fetch_and_upsert_consommations_enedis(
                integration_db_session,
                pdl,
                date_debut=date(2025, 1, 1),
                date_fin=date(2025, 3, 31),
            )

        assert summary.mois_crees == 2
        assert summary.mois_mis_a_jour == 1

        await integration_db_session.refresh(manual)
        assert manual.consommation == 1234.56
        assert manual.cout == 185.50
        assert manual.saisie_user_name == "Jane Doe"
        assert manual.consommation_api == 350.0
        assert manual.api_provider == "enedis"

    @pytest.mark.parametrize(
        "exception",
        [
            EnedisSgeConsentRefusedError("12345678901234"),
            EnedisSgePointNotFoundError("12345678901234"),
            EnedisSgeHistoryDepthError("SGT4L8", "profondeur dépassée"),
            EnedisSgeApiError("proxy unreachable"),
            EnedisSgeTimeoutError(),
        ],
    )
    async def test_sge_errors_propagate_without_writes(
        self, pdl_hierarchy, integration_db_session, user_token, exception
    ):
        pdl = await self._setup(integration_db_session, pdl_hierarchy, user_token)

        with patch(_WRAPPER_PATH, AsyncMock(side_effect=exception)):
            with pytest.raises(type(exception)):
                await fetch_and_upsert_consommations_enedis(
                    integration_db_session,
                    pdl,
                    date_debut=date(2025, 1, 1),
                    date_fin=date(2025, 3, 31),
                )

        assert await _get_conso_rows(integration_db_session, pdl.id) == []


_GRDF_TASK = "app.worker.tasks.consommation_pdl_grdf.fetch_consommations_grdf"


class TestPDLFetchConsommationsGrdf:
    """Same endpoints on a natural gas PDL: dispatched to GRDF (IS-2053)."""

    @pytest.fixture(autouse=True)
    def grdf_sync_enabled(self):
        with patch(
            "app.services.consommation_pdl_grdf.get_grdf_adict_settings",
            return_value=SimpleNamespace(sync_enabled=True),
        ):
            yield

    @staticmethod
    async def _gaz_pdl(
        integration_db_session,
        pdl_hierarchy,
        new_user,
        *,
        etat=None,
        consent_status=ConsentementCollecteStatutEnum.active.value,
        unit="kwh",
    ):
        """Gas PDL of the OP, with an access right in ``etat`` when given,
        under a GRDF consent in ``consent_status``."""
        await _grant_role(integration_db_session, pdl_hierarchy, new_user)
        pdl = await PDLGazNaturelFactory.create(
            session=integration_db_session,
            op=pdl_hierarchy["op"],
            type_energie="gaz_naturel",
            pdl_identifier="09999999900617",
            unit=unit,
        )
        if etat is not None:
            consent = ConsentementCollecte(
                op_id=pdl_hierarchy["op"].id,
                provider=ConsentementProviderEnum.grdf.value,
                status=consent_status,
                granted_by_id=new_user.id,
            )
            integration_db_session.add(consent)
            await integration_db_session.flush()
            integration_db_session.add(
                GrdfDroitAcces(
                    pdl_id=pdl.id,
                    consentement_id=consent.id,
                    id_droit_acces="droit-1",
                    etat=etat,
                )
            )
            await integration_db_session.commit()
        return pdl

    async def test_active_right_queues_the_grdf_job(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        pdl = await self._gaz_pdl(
            integration_db_session, pdl_hierarchy, new_user, etat="active"
        )

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 202
        body = response.json()
        assert body["status"] == "queued"
        assert body["dateDebutEffective"] == "2025-01-01"
        assert body["dateFinEffective"] == "2025-03-31"
        job = procrastinate_in_memory.jobs[body["jobId"]]
        assert job["task_name"] == _GRDF_TASK
        assert job["queueing_lock"] == fetch_consommations_lock(pdl.id)
        assert job["lock"] == fetch_consommations_lock(pdl.id)
        # Ahead of the sweep jobs of the PDL waiting under the same lock.
        assert job["priority"] == 1
        assert job["args"] == {
            "pdl_id": str(pdl.id),
            "date_debut": "2025-01-01",
            "date_fin": "2025-03-31",
        }

        status = await authenticated_async_client.get(
            _url(pdl.id), params={"jobId": body["jobId"]}
        )
        assert status.status_code == 200
        assert status.json() == {"jobId": body["jobId"], "status": "queued"}

    async def test_pdl_in_m3_returns_400_and_no_job(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        # GRDF readings are kWh: they cannot land on a PDL counted in m3
        pdl = await self._gaz_pdl(
            integration_db_session, pdl_hierarchy, new_user, etat="active", unit="m3"
        )

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 400
        assert procrastinate_in_memory.jobs == {}

    @pytest.mark.parametrize("etat", [None, "a_valider", "revoquee"])
    async def test_without_an_active_right_returns_403(
        self,
        etat,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        pdl = await self._gaz_pdl(
            integration_db_session, pdl_hierarchy, new_user, etat=etat
        )

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 403
        assert procrastinate_in_memory.jobs == {}

    async def test_revoked_consent_returns_403_while_the_right_is_still_active(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        """The consent is revoked at once, the right at GRDF asynchronously:
        in between, the right still reads ``active`` and must serve nothing."""
        pdl = await self._gaz_pdl(
            integration_db_session,
            pdl_hierarchy,
            new_user,
            etat="active",
            consent_status=ConsentementCollecteStatutEnum.revoked.value,
        )

        response = await authenticated_async_client.post(
            _url(pdl.id), params=_Q1_PARAMS
        )

        assert response.status_code == 403
        assert procrastinate_in_memory.jobs == {}

    async def test_second_request_while_queued_returns_409(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        pdl = await self._gaz_pdl(
            integration_db_session, pdl_hierarchy, new_user, etat="active"
        )

        first = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)
        second = await authenticated_async_client.post(_url(pdl.id), params=_Q1_PARAMS)

        assert first.status_code == 202
        assert second.status_code == 409
        assert len(procrastinate_in_memory.jobs) == 1

    async def test_disabled_collection_returns_503(
        self,
        pdl_hierarchy,
        integration_db_session,
        authenticated_async_client,
        new_user,
        procrastinate_in_memory,
    ):
        pdl = await self._gaz_pdl(
            integration_db_session, pdl_hierarchy, new_user, etat="active"
        )

        with patch(
            "app.services.consommation_pdl_grdf.get_grdf_adict_settings",
            return_value=SimpleNamespace(sync_enabled=False),
        ):
            response = await authenticated_async_client.post(
                _url(pdl.id), params=_Q1_PARAMS
            )

        assert response.status_code == 503
        assert procrastinate_in_memory.jobs == {}
