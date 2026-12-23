"""Unit tests of the GRDF ADICT pydantic models, on the sandbox dataset bodies."""

from datetime import date
import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from app.integrations.grdf.model import (
    DemandeDroitAcces,
    DemandeDroitAccesResult,
    DonneesContractuellesResponse,
    DonneesTechniquesResponse,
    DroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    ReleveConso,
    RoleTiers,
    StatutRestitution,
    StatutTraitement,
)


FIXTURES = json.loads(
    Path("app/integrations/grdf/mock/fixtures.json").read_text(encoding="utf-8")
)


def _scenario(family: str, name: str) -> dict:
    return FIXTURES[family]["scenarios"][name]


class TestReleveConso:
    def test_parses_the_published_1m_blocks_of_the_jdd(self):
        records = _scenario("consos_publiees", "success_1M")["ndjson"]

        releves = [ReleveConso.model_validate(r) for r in records]

        assert len(releves) == 6
        first = releves[0]
        assert first.pce.id_pce == "{pce}"
        assert first.periode.date_debut == date(2021, 1, 1)
        assert first.consommation is not None and first.injection is None
        assert first.mesure is first.consommation
        assert first.consommation.statut_conso == "Définitive"
        assert first.releve_fin.index_brut_fin.valeur_index == 111
        assert first.releve_fin.index_brut_fin.horodate_index is not None
        assert first.statut_restitution is None

    def test_parses_the_injection_blocks_and_the_bordereau(self):
        record = _scenario("injections_publiees", "success_JJ")["ndjson"][0]

        releve = ReleveConso.model_validate(record)

        assert releve.consommation is None
        assert releve.mesure is releve.injection
        assert releve.injection.energie == 24016
        assert releve.injection.coeff_calcul.coeff_pta == 4.342
        assert releve.bordereau_publication.nb_jour_gazier == 31

    def test_parses_the_informative_daily_blocks(self):
        record = _scenario("consos_informatives", "success_MM")["ndjson"][0]

        releve = ReleveConso.model_validate(record)

        assert releve.consommation.type_conso == "Informative Journalier"
        assert releve.consommation.journee_gaziere == date(2023, 2, 26)

    def test_status_block_keeps_its_code(self):
        record = _scenario("consos_publiees", "expired")["ndjson"][0]

        releve = ReleveConso.model_validate(record)

        assert releve.consommation is None
        assert releve.statut_restitution == StatutRestitution(
            code="1000001", message=record["statut_restitution"]["message"]
        )

    def test_numeric_codes_are_read_as_strings(self):
        assert StatutRestitution.model_validate({"code": 2000100}).code == "2000100"
        assert (
            StatutTraitement.model_validate(
                {"code_statut_traitement": 0}
            ).code_statut_traitement
            == "0"
        )


class TestDroitAcces:
    def test_parses_the_listing_of_the_jdd_with_vrai_faux_booleans(self):
        records = [
            r for r in _scenario("droits_acces", "list")["ndjson"] if "id_pce" in r
        ]

        droits = [DroitAcces.model_validate(r) for r in records]

        assert len(droits) == 4
        assert droits[0].perim_donnees_contractuelles is True
        assert droits[1].perim_donnees_contractuelles is False
        assert droits[0].date_creation.year == 2023
        assert droits[0].etat_droit_acces == "Active"
        assert droits[0].date_limite_transmission_preuve == date(2023, 11, 17)
        assert droits[0].date_revocation is None

    def test_rejects_an_unknown_vrai_faux_value(self):
        with pytest.raises(ValidationError, match="Vrai"):
            DroitAcces.model_validate(
                {
                    "id_droit_acces": "x",
                    "id_pce": "y",
                    "perim_donnees_publiees": "Peut-être",
                }
            )

    def test_parses_the_201_of_a_request(self):
        body = _scenario("droit_acces", "created")["json"]

        result = DemandeDroitAccesResult.model_validate(body)

        assert result.code_statut_traitement == "0000000002"
        assert result.id_droit_acces == "90494e79-bfee-474e-888a-ea653f48cac6"
        assert result.etat_droit_acces == "A valider"
        assert result.perim_donnees_informatives is True


class TestDonnees:
    def test_contractuelles_of_the_jdd(self):
        body = _scenario("donnees_contractuelles", "success")["json"]

        response = DonneesContractuellesResponse.model_validate(body)

        dc = response.donnees_contractuelles
        assert dc.date_mes == date(2021, 8, 2)
        assert dc.tarif_acheminement == "T1"
        assert dc.car.car_actuelle == 2667
        assert dc.profil.profil_type_actuel == "P011"
        assert dc.cja.cja is None
        assert response.statut_restitution is None

    def test_techniques_of_the_jdd(self):
        body = _scenario("donnees_techniques", "success")["json"]

        response = DonneesTechniquesResponse.model_validate(body)

        dt = response.donnees_techniques
        assert dt.caracteristiques_compteur.frequence == "6M"
        assert dt.situation_compteur.commune == "PARIS"
        assert dt.pitd.identifiant_pitd == "GD1057"

    def test_out_of_perimeter_answer_keeps_the_status(self):
        body = _scenario("donnees_techniques", "hors_perimetre")["json"]

        response = DonneesTechniquesResponse.model_validate(body)

        assert response.donnees_techniques is None
        assert response.statut_restitution.code == "1000021"


class TestPeriodeQuery:
    def test_periode_form(self):
        query = PeriodeQuery(periode="2023-W03")

        assert query.to_params() == {"periode": "2023-W03"}
        assert str(query) == "periode=2023-W03"

    def test_dates_form(self):
        query = PeriodeQuery(date_debut=date(2024, 1, 1), date_fin=date(2024, 12, 31))

        assert query.to_params() == {
            "date_debut": "2024-01-01",
            "date_fin": "2024-12-31",
        }

    def test_both_forms_are_refused(self):
        with pytest.raises(ValidationError, match="pas les deux"):
            PeriodeQuery(
                periode="2024", date_debut=date(2024, 1, 1), date_fin=date(2024, 2, 1)
            )

    def test_no_form_is_refused(self):
        with pytest.raises(ValidationError, match="Renseigner"):
            PeriodeQuery()

    def test_a_single_date_is_refused(self):
        with pytest.raises(ValidationError, match="ensemble"):
            PeriodeQuery(date_debut=date(2024, 1, 1))

    def test_reversed_dates_are_refused(self):
        with pytest.raises(ValidationError, match="précéder"):
            PeriodeQuery(date_debut=date(2024, 2, 1), date_fin=date(2024, 1, 1))


def _demande(**overrides):
    values = {
        "role_tiers": RoleTiers.AUTORISE_CONTRAT_FOURNITURE,
        "nom_titulaire": "Test 1",
        "code_postal": "13400",
        "courriel_titulaire": "bas@example.com",
        "date_debut_droit_acces": date(2026, 1, 1),
        "date_fin_droit_acces": date(2027, 1, 1),
        "perim_donnees_conso_debut": date(2023, 1, 1),
        "perim_donnees_conso_fin": date(2027, 1, 1),
    }
    values.update(overrides)
    return DemandeDroitAcces(**values)


class TestDemandeDroitAcces:
    def test_payload_uses_vrai_faux_iso_dates_and_omits_unset_fields(self):
        payload = _demande(numero_telephone_mobile_titulaire="0600000000").to_payload()

        assert payload["role_tiers"] == "AUTORISE_CONTRAT_FOURNITURE"
        assert payload["perim_donnees_contractuelles"] == "Vrai"
        assert payload["perim_donnees_informatives"] == "Faux"
        assert payload["date_debut_droit_acces"] == "2026-01-01"
        assert payload["numero_telephone_mobile_titulaire"] == "0600000000"
        assert "raison_sociale" not in payload
        assert "perim_donnees_inj_debut" not in payload

    def test_injection_perimeter_is_sent_when_set(self):
        payload = _demande(
            perim_donnees_inj_debut=date(2023, 1, 1),
            perim_donnees_inj_fin=date(2027, 1, 1),
        ).to_payload()

        assert payload["perim_donnees_inj_debut"] == "2023-01-01"

    def test_exactly_one_titulaire(self):
        with pytest.raises(ValidationError, match="exactement un"):
            _demande(raison_sociale="ACME SAS")
        with pytest.raises(ValidationError, match="exactement un"):
            _demande(nom_titulaire=None)
        assert (
            _demande(nom_titulaire=None, raison_sociale="ACME").raison_sociale == "ACME"
        )

    def test_reversed_right_dates_are_refused(self):
        with pytest.raises(ValidationError, match="précéder"):
            _demande(date_fin_droit_acces=date(2025, 1, 1))


class TestListeAccesIn:
    def test_payload_omits_unset_filters(self):
        assert ListeAccesIn(id_pce=["GI999055"]).to_payload() == {
            "id_pce": ["GI999055"]
        }

    def test_refuses_more_than_1000_pce(self):
        with pytest.raises(ValidationError, match="1000"):
            ListeAccesIn(id_pce=[f"{n:014d}" for n in range(1001)])

    def test_refuses_an_invalid_pce(self):
        with pytest.raises(ValidationError, match="invalides"):
            ListeAccesIn(id_pce=["GI999055", "abc"])

    def test_role_filter(self):
        payload = ListeAccesIn(
            role_tiers=RoleTiers.DETENTEUR_CONTRAT_INJECTION
        ).to_payload()

        assert payload == {"role_tiers": "DETENTEUR_CONTRAT_INJECTION"}
