"""Unit tests of the GRDF technical and contractual data service."""

from contextlib import asynccontextmanager
from datetime import date
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.grdf import (
    GrdfDroitAccesRequiredError,
    GrdfPceNotFoundError,
    GrdfTimeoutError,
)
from app.integrations.grdf.model import (
    DonneesContractuellesResponse,
    DonneesTechniquesResponse,
)
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.models.pdl import PDLGazNaturel
from app.services import pdl_grdf as service


SERVICE = "app.services.pdl_grdf"
DROITS = "app.services.grdf_droit_acces"
PCE = "09999999900617"
OP_ID = "219400801"


@pytest.fixture
def db():
    session = AsyncMock(spec=AsyncSession)
    session.add = MagicMock()
    return session


def _contractuelles(**overrides) -> DonneesContractuellesResponse:
    donnees = {
        "date_mes": "2021-08-02",
        "tarif_acheminement": "T1",
        "car": {"car_actuelle": "2667", "car_future": "2008"},
        "profil": {"profil_type_actuel": "P011", "profil_type_futur": None},
    }
    donnees.update(overrides)
    return DonneesContractuellesResponse.model_validate(
        {"pce": {"id_pce": PCE}, "donnees_contractuelles": donnees}
    )


def _techniques(frequence: str | None = "1M", **compteur) -> DonneesTechniquesResponse:
    return DonneesTechniquesResponse.model_validate(
        {
            "pce": {"id_pce": PCE},
            "donnees_techniques": {
                "situation_compteur": {
                    "numero_rue": "6",
                    "nom_rue": "RUE CONDORCET",
                    "code_postal": "75009",
                    "commune": "PARIS",
                },
                "caracteristiques_compteur": {
                    "frequence": frequence,
                    "matricule_compteur": "117",
                    **compteur,
                },
            },
        }
    )


def _client(contractuelles=None, techniques=None) -> AsyncMock:
    client = AsyncMock()
    if isinstance(contractuelles, Exception):
        client.donnees_contractuelles.side_effect = contractuelles
    else:
        client.donnees_contractuelles.return_value = contractuelles or _contractuelles()
    if isinstance(techniques, Exception):
        client.donnees_techniques.side_effect = techniques
    else:
        client.donnees_techniques.return_value = techniques or _techniques()
    return client


def _droit(**overrides) -> GrdfDroitAcces:
    values = {"id_droit_acces": "id-1", "etat": "active"}
    values.update(overrides)
    return GrdfDroitAcces(**values)


def _hors_perimetre(code: str) -> GrdfDroitAccesRequiredError:
    return GrdfDroitAccesRequiredError(
        pce=PCE, code=code, message="hors périmètre", upstream_status=200
    )


def _pdl(**overrides) -> PDLGazNaturel:
    values = {
        "id": uuid.uuid4(),
        "op_id": OP_ID,
        "pdl_identifier": PCE,
        "est_communicant": False,
    }
    values.update(overrides)
    return PDLGazNaturel(**values)


@asynccontextmanager
async def _client_cm(client):
    yield client


class TestIsPceIdentifier:
    @pytest.mark.parametrize("identifier", ["09999999900617", "GI999947"])
    def test_pce_formats_are_accepted(self, identifier):
        assert service.is_pce_identifier(identifier) is True

    @pytest.mark.parametrize(
        "identifier", ["ABC-12345", "0999999990061", "099999999006170", "GI99994", ""]
    )
    def test_other_identifiers_are_rejected(self, identifier):
        assert service.is_pce_identifier(identifier) is False


class TestFetchData:
    async def test_full_mapping(self):
        data, answered = await service._fetch_data(_client(), PCE, _droit())

        assert answered is True
        # GRDF sends the CAR as a string: it comes out as a float.
        assert data.consommation_annuelle_reference == 2667.0
        assert isinstance(data.consommation_annuelle_reference, float)
        assert data.profil_consommation == "P011"
        assert data.option_tarifaire == "T1"
        assert data.date_mes == date(2021, 8, 2)
        assert data.frequence_releve == "1M"
        assert data.est_communicant is True
        assert data.matricule_compteur == "117"
        assert data.adresse_installation.nom_rue == "RUE CONDORCET"
        assert data.adresse_installation.code_postal == "75009"

    @pytest.mark.parametrize(
        ("frequence", "est_communicant"),
        [("6M", False), ("1M", True), ("MM", True), ("JJ", True)],
    )
    async def test_est_communicant_follows_the_frequency(
        self, frequence, est_communicant
    ):
        client = _client(techniques=_techniques(frequence))

        data, _ = await service._fetch_data(client, PCE, _droit())

        assert data.frequence_releve == frequence
        assert data.est_communicant is est_communicant

    @pytest.mark.parametrize("frequence", [None, "XX"])
    async def test_missing_or_unknown_frequency_stays_none(self, frequence):
        client = _client(techniques=_techniques(frequence))

        data, answered = await service._fetch_data(client, PCE, _droit())

        assert answered is True
        assert data.frequence_releve is None
        assert data.est_communicant is None
        assert data.matricule_compteur == "117"

    async def test_absent_fields_stay_none(self):
        client = _client(
            contractuelles=_contractuelles(car=None, profil=None, date_mes=None)
        )

        data, _ = await service._fetch_data(client, PCE, _droit())

        assert data.consommation_annuelle_reference is None
        assert data.profil_consommation is None
        assert data.date_mes is None
        assert data.option_tarifaire == "T1"

    async def test_contractual_data_out_of_perimeter_1000020(self):
        client = _client(contractuelles=_hors_perimetre("1000020"))

        data, answered = await service._fetch_data(client, PCE, _droit())

        assert answered is True
        assert data.consommation_annuelle_reference is None
        assert data.option_tarifaire is None
        assert data.frequence_releve == "1M"

    async def test_technical_data_out_of_perimeter_1000021(self):
        client = _client(techniques=_hors_perimetre("1000021"))

        data, answered = await service._fetch_data(client, PCE, _droit())

        assert answered is True
        assert data.frequence_releve is None
        assert data.adresse_installation is None
        assert data.option_tarifaire == "T1"

    async def test_both_families_out_of_perimeter_is_not_answered(self):
        client = _client(
            contractuelles=_hors_perimetre("1000020"),
            techniques=_hors_perimetre("1000021"),
        )

        data, answered = await service._fetch_data(client, PCE, _droit())

        assert answered is False
        assert data == service.PDLGrdfDataResponse()

    async def test_family_outside_the_right_perimeter_is_not_called(self):
        client = _client()
        droit = _droit(a_perimetre_contractuelles=False, a_perimetre_techniques=True)

        data, answered = await service._fetch_data(client, PCE, droit)

        client.donnees_contractuelles.assert_not_awaited()
        client.donnees_techniques.assert_awaited_once_with(PCE)
        assert answered is True
        assert data.option_tarifaire is None


class TestFetchGrdfData:
    @staticmethod
    def _patches(client, *, consent=True, droit=None):
        return (
            patch(
                f"{DROITS}.get_active_grdf_consentement",
                AsyncMock(return_value=SimpleNamespace() if consent else None),
            ),
            patch(f"{DROITS}.get_active_droit_by_pce", AsyncMock(return_value=droit)),
            patch(f"{SERVICE}.get_grdf_adict_client", return_value=_client_cm(client)),
        )

    async def _fetch(self, db, client, **kwargs):
        p1, p2, p3 = self._patches(client, **kwargs)
        with p1, p2, p3:
            return await service.fetch_grdf_data(db, PCE, OP_ID)

    @pytest.mark.parametrize(
        ("consent", "droit"), [(False, None), (False, _droit()), (True, None)]
    )
    async def test_without_consent_or_active_right_grdf_is_not_called(
        self, db, consent, droit
    ):
        client = _client()

        response = await self._fetch(db, client, consent=consent, droit=droit)

        assert response.exists is None
        assert response.consent_given is False
        assert response.code == service.CODE_DROIT_ACCES_REQUIS
        assert response.distributeur == "grdf"
        assert response.data is None
        client.donnees_contractuelles.assert_not_awaited()
        client.donnees_techniques.assert_not_awaited()

    async def test_active_right_returns_the_full_payload(self, db):
        response = await self._fetch(db, _client(), droit=_droit())

        assert response.exists is True
        assert response.consent_given is True
        assert response.distributeur == "grdf"
        assert response.data.option_tarifaire == "T1"
        assert response.data.frequence_releve == "1M"
        db.commit.assert_not_awaited()

    async def test_unknown_pce_is_exists_false(self, db):
        client = _client(contractuelles=GrdfPceNotFoundError(PCE, code="1000006"))

        response = await self._fetch(db, client, droit=_droit())

        assert response.exists is False
        assert response.consent_given is True
        assert response.code == "1000006"

    async def test_right_refused_by_grdf_is_reported_as_required(self, db):
        client = _client(
            contractuelles=_hors_perimetre("1000002"),
            techniques=_hors_perimetre("1000002"),
        )

        response = await self._fetch(db, client, droit=_droit())

        assert response.exists is None
        assert response.code == service.CODE_DROIT_ACCES_REQUIS

    async def test_timeout_is_raised_for_the_route(self, db):
        client = _client(contractuelles=GrdfTimeoutError())

        with pytest.raises(GrdfTimeoutError):
            await self._fetch(db, client, droit=_droit())


class TestSyncDonneesContractuellesTechniques:
    async def _sync(self, db, client, pdl, droit):
        with patch(f"{DROITS}.get_active_droit", AsyncMock(return_value=droit)):
            return await service.sync_donnees_contractuelles_techniques(db, client, pdl)

    async def test_fills_the_pdl_and_commits(self, db):
        pdl = _pdl()

        result = await self._sync(db, _client(), pdl, _droit())

        assert result["status"] == "synced"
        assert pdl.consommation_annuelle_reference == 2667.0
        assert pdl.profil_consommation == "P011"
        assert pdl.option_tarifaire == "T1"
        assert pdl.date_mes == date(2021, 8, 2)
        assert pdl.frequence_releve == "1M"
        assert pdl.matricule_compteur == "117"
        assert pdl.est_communicant is True
        assert pdl.distributeur == "grdf"
        assert pdl.distributeur_verifie_at is not None
        assert pdl.donnees_ct_synced_at == pdl.distributeur_verifie_at
        db.commit.assert_awaited_once()

    async def test_user_entered_commissioning_date_is_untouched(self, db):
        pdl = _pdl(date_mise_en_service=date(2019, 5, 1))

        await self._sync(db, _client(), pdl, _droit())

        assert pdl.date_mise_en_service == date(2019, 5, 1)
        assert pdl.date_mes == date(2021, 8, 2)

    async def test_missing_grdf_value_never_erases_the_stored_one(self, db):
        pdl = _pdl(
            consommation_annuelle_reference=5000.0,
            profil_consommation="P012",
            frequence_releve="6M",
        )
        client = _client(
            contractuelles=_contractuelles(car=None, profil=None),
            techniques=_hors_perimetre("1000021"),
        )

        result = await self._sync(db, client, pdl, _droit())

        assert result["status"] == "synced"
        assert pdl.consommation_annuelle_reference == 5000.0
        assert pdl.profil_consommation == "P012"
        assert pdl.frequence_releve == "6M"
        assert pdl.est_communicant is False
        assert pdl.option_tarifaire == "T1"

    async def test_without_active_right_nothing_is_called(self, db):
        client, pdl = _client(), _pdl()

        result = await self._sync(db, client, pdl, None)

        assert result == {"status": "skipped_no_active_right"}
        client.donnees_contractuelles.assert_not_awaited()
        db.commit.assert_not_awaited()

    async def test_both_families_out_of_perimeter_writes_nothing(self, db):
        pdl = _pdl()
        client = _client(
            contractuelles=_hors_perimetre("1000020"),
            techniques=_hors_perimetre("1000021"),
        )

        result = await self._sync(db, client, pdl, _droit())

        assert result == {"status": "hors_perimetre"}
        assert pdl.distributeur is None
        assert pdl.donnees_ct_synced_at is None
        db.commit.assert_not_awaited()

    async def test_unknown_pce_writes_nothing(self, db):
        pdl = _pdl()
        client = _client(contractuelles=GrdfPceNotFoundError(PCE, code="1000006"))

        result = await self._sync(db, client, pdl, _droit())

        assert result["status"] == "not_found"
        db.commit.assert_not_awaited()

    async def test_transient_failure_is_raised_for_the_worker(self, db):
        client = _client(techniques=GrdfTimeoutError())

        with pytest.raises(GrdfTimeoutError):
            await self._sync(db, client, _pdl(), _droit())
        db.commit.assert_not_awaited()


class TestSyncCtAll:
    async def test_defers_one_spaced_job_per_active_right(self, db):
        pdl_ids = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
        defer = AsyncMock(side_effect=[True, False, True])
        with (
            patch(
                f"{DROITS}.list_active_droit_pdl_ids",
                AsyncMock(return_value=pdl_ids),
            ),
            patch(f"{DROITS}.defer_sync_ct_pdl", defer),
            patch(
                f"{SERVICE}.get_grdf_adict_settings",
                return_value=SimpleNamespace(sync_defer_spacing_seconds=2),
            ),
        ):
            result = await service.sync_ct_all(db)

        assert result == {"status": "fanned_out", "total": 3, "deferred": 2}
        assert [call.args[0] for call in defer.await_args_list] == pdl_ids
        assert [
            call.kwargs["schedule_in_seconds"] for call in defer.await_args_list
        ] == [0, 2, 4]
