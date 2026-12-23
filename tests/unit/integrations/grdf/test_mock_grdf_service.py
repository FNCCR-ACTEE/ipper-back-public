"""Unit tests of the fixtures-backed ADICT mock transport."""

from datetime import date, timedelta
import json
from unittest.mock import patch

import httpx
from pydantic import SecretStr
import pytest

from app.exceptions.grdf import (
    GrdfApiError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesRequiredError,
    GrdfHistoryDepthError,
    GrdfRestitutionRetryError,
    GrdfTimeoutError,
)
from app.integrations.grdf.auth import TokenProvider
from app.integrations.grdf.client import GrdfAdictClient
from app.integrations.grdf.mock import mock_grdf_service
from app.integrations.grdf.mock.mock_grdf_service import (
    build_mock_transport,
    get_scenario,
    handle_request,
    mock_droit_id,
    reset_fixtures_cache,
)
from app.integrations.grdf.model import (
    DemandeDroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    PreuveFichier,
    RoleTiers,
)


SHIPPED_FIXTURES = "app/integrations/grdf/mock/fixtures.json"
BASE_URL = "https://mock.test/adict/bas/v6"

_FIXTURES = {
    "token": {"access_token": "mock-token", "expires_in": 3600},
    "consos_publiees": {
        "default_scenario": "success",
        "ids": {
            "54": "stream_retry",
            "44": "timeout",
            "12": "no_right",
            "18": "history_depth",
            "70": "revoked",
        },
        "scenarios": {
            "success": {
                "status": 200,
                "ndjson": [
                    {
                        "pce": {"id_pce": "{pce}"},
                        "consommation": {"energie": 10},
                        "statut_restitution": None,
                    }
                ],
            },
            "stream_retry": {
                "status": 200,
                "ndjson": [
                    {
                        "pce": {"id_pce": "{pce}"},
                        "statut_restitution": {"code": "2000100"},
                    }
                ],
            },
            "no_right": {
                "status": 403,
                "json": {"statut_restitution": {"code": "1000002"}},
            },
            "revoked": {
                "status": 200,
                "ndjson": [
                    {
                        "pce": {"id_pce": "{pce}"},
                        "statut_restitution": {"code": "1000014"},
                    }
                ],
            },
            "history_depth": {
                "status": 400,
                "json": {"statut_restitution": {"code": "1000010"}},
            },
            "future_end": {
                "status": 400,
                "json": {"statut_restitution": {"code": "1000016"}},
            },
            "timeout": {"timeout": True},
        },
    },
    "droit_acces": {
        "default_scenario": "created",
        "ids": {"12": "cp_mismatch"},
        "scenarios": {
            "created": {
                "status": 201,
                "json": {"code_statut_traitement": "0000000002", "id_pce": "{pce}"},
            },
            "cp_mismatch": {
                "status": 409,
                "json": {"code_statut_traitement": "1000000005"},
            },
        },
    },
    "droits_acces": {
        "default_scenario": "list",
        "scenarios": {
            "list": {
                "status": 200,
                "ndjson": [
                    {"id_droit_acces": "d1", "id_pce": "09999999900617"},
                    {"id_droit_acces": "d2", "id_pce": "GI999055"},
                    {"code_statut_traitement": "0000000000"},
                ],
            }
        },
    },
    "revocation": {
        "default_scenario": "ok",
        "ids": {},
        "scenarios": {
            "ok": {"status": 200, "json": {"code_statut_traitement": "0000000000"}}
        },
    },
    "donnees_techniques": {"default_scenario": "missing", "ids": {}, "scenarios": {}},
    "preuves": {
        "default_scenario": "ok",
        "ids": {"20": "too_big"},
        "scenarios": {
            "ok": {"status": 200, "json": {"code_statut_traitement": "0000000000"}},
            "too_big": {
                "status": 409,
                "json": {"code_statut_traitement": "2000000005"},
            },
        },
    },
}


def _use_fixtures(path: str):
    fake_settings = type("FakeSettings", (), {"mock_fixtures_path": path})()
    return patch(
        "app.integrations.grdf.mock.mock_grdf_service.get_grdf_adict_settings",
        return_value=fake_settings,
    )


@pytest.fixture
def temp_fixtures(tmp_path):
    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(_FIXTURES), encoding="utf-8")
    with _use_fixtures(str(path)):
        reset_fixtures_cache()
        yield
    reset_fixtures_cache()


@pytest.fixture
def shipped_fixtures():
    with _use_fixtures(SHIPPED_FIXTURES):
        reset_fixtures_cache()
        yield
    reset_fixtures_cache()


def _client() -> GrdfAdictClient:
    transport = build_mock_transport()
    provider = TokenProvider(
        token_url="https://mock.test/oauth2/token",
        client_id="mock",
        client_secret=SecretStr("mock"),
        scope="/adict/bas/v6",
        timeout=5,
        transport=transport,
    )
    return GrdfAdictClient(
        base_url=BASE_URL, token_provider=provider, timeout=5, transport=transport
    )


def _get(path: str, method: str = "GET", content: bytes = b"") -> httpx.Response:
    return handle_request(httpx.Request(method, f"{BASE_URL}{path}", content=content))


class TestScenarioSelection:
    def test_suffix_selects_the_scenario_per_family(self, temp_fixtures):
        assert get_scenario("consos_publiees", "09999999900654")[0] == "stream_retry"
        assert get_scenario("consos_publiees", "09999999900612")[0] == "no_right"
        assert get_scenario("droit_acces", "09999999900612")[0] == "cp_mismatch"

    def test_unknown_suffix_falls_back_to_the_default(self, temp_fixtures):
        assert get_scenario("consos_publiees", "09999999900699")[0] == "success"

    def test_unknown_family_or_scenario_raises(self, temp_fixtures):
        with pytest.raises(GrdfApiError, match="Famille mock"):
            get_scenario("nope", "x")
        with pytest.raises(GrdfApiError, match="Scénario mock"):
            get_scenario("donnees_techniques", "x")

    def test_missing_fixtures_file(self):
        with _use_fixtures("/nonexistent/fixtures.json"):
            reset_fixtures_cache()
            with pytest.raises(GrdfApiError, match="introuvable"):
                get_scenario("consos_publiees", "x")

    def test_fixtures_are_cached_until_reset(self, temp_fixtures, tmp_path):
        get_scenario("consos_publiees", "x")
        (tmp_path / "fixtures.json").write_text("{}", encoding="utf-8")

        assert get_scenario("consos_publiees", "x")[0] == "success"
        reset_fixtures_cache()
        with pytest.raises(GrdfApiError):
            get_scenario("consos_publiees", "x")


class TestRoutes:
    def test_token_route(self, temp_fixtures):
        response = handle_request(
            httpx.Request("POST", "https://mock.test/oauth2/v1/token")
        )

        assert response.json()["access_token"] == "mock-token"

    def test_ndjson_rendering_fills_the_pce(self, temp_fixtures):
        response = _get("/pce/09999999900617/donnees_consos_publiees?periode=2024")

        assert response.headers["content-type"] == "application/x-ndjson"
        assert (
            json.loads(response.text.splitlines()[0])["pce"]["id_pce"]
            == "09999999900617"
        )

    def test_json_rendering(self, temp_fixtures):
        response = _get(
            "/pce/09999999900617/droit_acces", "PUT", b'{"code_postal": "13400"}'
        )

        assert response.status_code == 201
        assert response.json()["id_pce"] == "09999999900617"

    def test_mismatching_postal_code_is_refused(self, temp_fixtures):
        response = _get(
            "/pce/09999999900617/droit_acces", "PUT", b'{"code_postal": "00000"}'
        )

        assert response.status_code == 409

    def test_post_droits_acces_filters_on_the_pce(self, temp_fixtures):
        listing = _get("/droits_acces")
        filtered = _get("/droits_acces", "POST", b'{"id_pce": ["GI999055"]}')

        assert len(listing.text.strip().splitlines()) == 3
        lines = [json.loads(line) for line in filtered.text.strip().splitlines()]
        assert [r.get("id_pce") for r in lines] == ["GI999055", None]

    @pytest.mark.parametrize(
        ("date_fin", "etat"),
        [
            (date.today() - timedelta(days=1), "Obsolète"),
            (date.today(), "Active"),
            (date.today() + timedelta(days=30), "Active"),
        ],
    )
    def test_registered_right_past_its_end_date_is_listed_obsolete(
        self, temp_fixtures, date_fin, etat
    ):
        """GRDF ends a right by itself the day after its end date."""
        pce = "GI000000"
        body = json.dumps({"date_fin_droit_acces": date_fin.isoformat()}).encode()
        assert _get(f"/pce/{pce}/droit_acces", "PUT", body).status_code == 201

        listing = _get("/droits_acces")

        droits = {
            r["id_droit_acces"]: r
            for r in map(json.loads, listing.text.strip().splitlines())
            if "id_droit_acces" in r
        }
        assert droits[mock_droit_id(pce)]["etat_droit_acces"] == etat
        registered = mock_grdf_service._droits_registry[mock_droit_id(pce)]
        assert registered["etat_droit_acces"] == "Active"

    def test_revocation_and_proof_routes(self, temp_fixtures):
        assert _get("/droit_acces/abc", "PATCH").status_code == 200
        assert _get("/droit_acces/abc/preuves", "PUT").status_code == 200
        assert _get("/droit_acces/abc20/preuves", "PUT").status_code == 409

    def test_unknown_route_is_404(self, temp_fixtures):
        response = _get("/pce/09999999900617/unknown")

        assert response.status_code == 404

    def test_timeout_scenario_raises_a_read_timeout(self, temp_fixtures):
        with pytest.raises(httpx.ReadTimeout):
            _get("/pce/09999999900644/donnees_consos_publiees")

    def test_period_rules_of_the_bas(self, temp_fixtures):
        old = "2015-01-01"  # before the 5 years of history of the dataset's « today »
        future = f"{date.today().year + 1}-01-01"

        too_old = _get(
            f"/pce/09999999900617/donnees_consos_publiees?date_debut={old}&date_fin={old}"
        )
        too_late = _get(
            f"/pce/09999999900617/donnees_consos_publiees?date_debut=2024-01-01&date_fin={future}"
        )

        assert too_old.status_code == 400 and "1000010" in too_old.text
        assert too_late.status_code == 400 and "1000016" in too_late.text

    def test_period_rules_do_not_override_a_refusal_suffix(self, temp_fixtures):
        # JDD CONSO INFORMATIVES case 7: a revoked PCE asked with 2019 dates
        # still answers « revoked », the BAS does not apply the history rule.
        old = "2015-01-01"

        revoked = _get(
            f"/pce/09999999900670/donnees_consos_publiees?date_debut={old}&date_fin={old}"
        )

        assert revoked.status_code == 200 and "1000014" in revoked.text


class TestEndToEnd:
    async def test_real_client_over_the_mock_transport(self, temp_fixtures):
        async with _client() as client:
            releves = await client.consos_publiees(
                "09999999900617", PeriodeQuery(periode="2024")
            )
            droits = await client.consulter_droits_acces(
                ListeAccesIn(id_pce=["GI999055"])
            )
            with pytest.raises(GrdfRestitutionRetryError):
                await client.consos_publiees(
                    "09999999900654", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfDroitAccesRequiredError):
                await client.consos_publiees(
                    "09999999900612", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfTimeoutError):
                await client.consos_publiees(
                    "09999999900644", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfDroitAccesConflictError):
                await client.transmettre_preuves(
                    "abc20", [PreuveFichier("p.pdf", b"x")]
                )

        assert [r.consommation.energie for r in releves] == [10]
        assert [d.id_droit_acces for d in droits] == ["d2"]


class TestShippedFixtures:
    def test_every_referenced_scenario_exists(self, shipped_fixtures):
        fixtures = json.loads(open(SHIPPED_FIXTURES, encoding="utf-8").read())

        for family, config in fixtures.items():
            if not isinstance(config, dict) or "scenarios" not in config:
                continue
            assert config["default_scenario"] in config["scenarios"], family
            for suffix, scenario in config.get("ids", {}).items():
                assert len(suffix) == 2, (family, suffix)
                assert scenario in config["scenarios"], (family, scenario)

    async def test_jdd_scenarios_through_the_real_client(self, shipped_fixtures):
        demande = DemandeDroitAcces(
            role_tiers=RoleTiers.AUTORISE_CONTRAT_FOURNITURE,
            nom_titulaire="Test 1",
            code_postal="13400",
            courriel_titulaire="bas@example.com",
            date_debut_droit_acces=date(2026, 1, 1),
            date_fin_droit_acces=date(2027, 1, 1),
        )
        async with _client() as client:
            publiees = await client.consos_publiees(
                "09999999900617", PeriodeQuery(periode="2024")
            )
            six_months = await client.consos_publiees(
                "09999999975102", PeriodeQuery(periode="2024")
            )
            informatives = await client.consos_informatives(
                "GI999947", PeriodeQuery(periode="2024")
            )
            injections = await client.injections_publiees(
                "GI999150", PeriodeQuery(periode="2024")
            )
            contractuelles = await client.donnees_contractuelles("09999999900617")
            techniques = await client.donnees_techniques("09999999975102")
            droits = await client.lister_droits_acces()
            created = await client.demander_droit_acces("09999999900617", demande)
            with pytest.raises(GrdfRestitutionRetryError):
                await client.consos_publiees("GI999054", PeriodeQuery(periode="2024"))
            with pytest.raises(GrdfDroitAccesRequiredError) as expired:
                await client.consos_publiees(
                    "09999999900615", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfHistoryDepthError):
                await client.consos_informatives(
                    "09999999900630", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfDroitAccesConflictError) as exists:
                await client.demander_droit_acces("GI999159", demande)
            # JDD CONSO PUBLIEES 10 (meter out of service), INJ PUBLIEES 2
            # (right not active), GDA 11 (supply contract expired).
            with pytest.raises(GrdfDroitAccesRequiredError) as obsolete:
                await client.consos_publiees("GI999092", PeriodeQuery(periode="2024"))
            with pytest.raises(GrdfDroitAccesRequiredError) as inactive:
                await client.injections_publiees(
                    "GI999602", PeriodeQuery(periode="2024")
                )
            with pytest.raises(GrdfDroitAccesConflictError) as contract:
                await client.demander_droit_acces("09999999988256", demande)
            # JDD CONSO INFORMATIVES 7: the refusal of the suffix wins over the
            # history-depth rule, like the BAS.
            with pytest.raises(GrdfDroitAccesRequiredError) as revoked:
                await client.consos_informatives(
                    "09999999932770",
                    PeriodeQuery(
                        date_debut=date(2019, 9, 1), date_fin=date(2019, 10, 1)
                    ),
                )

        assert len(publiees) == 6 and publiees[0].pce.id_pce == "09999999900617"
        assert len(six_months) == 2  # the 1000008 block of the JDD is dropped
        assert informatives[0].consommation.type_conso == "Informative Journalier"
        assert injections[0].injection.energie == 24016
        assert contractuelles.donnees_contractuelles.tarif_acheminement == "T1"
        assert techniques.donnees_techniques.caracteristiques_compteur.frequence == "6M"
        assert len(droits) == 4
        assert created.etat_droit_acces == "A valider"
        assert expired.value.code == "1000001"
        assert exists.value.code == "1000000003"
        assert obsolete.value.code == "1000012"
        assert inactive.value.code == "1000002"
        assert contract.value.code == "1000000004"
        assert revoked.value.code == "1000014"


def test_module_exposes_the_reset_hook():
    assert callable(mock_grdf_service.reset_fixtures_cache)
