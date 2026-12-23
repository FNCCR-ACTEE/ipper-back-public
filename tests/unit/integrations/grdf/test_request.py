"""Unit tests of the pure ADICT request builders."""

from datetime import date

import pytest

from app.constants.grdf import GRDF_ADICT_MAX_PREUVE_BYTES
from app.integrations.grdf import request as rq
from app.integrations.grdf.model import (
    DemandeDroitAcces,
    ListeAccesIn,
    PeriodeQuery,
    PreuveFichier,
    RoleTiers,
)


PCE = "09999999900617"


def _demande() -> DemandeDroitAcces:
    return DemandeDroitAcces(
        role_tiers=RoleTiers.AUTORISE_CONTRAT_FOURNITURE,
        nom_titulaire="Test",
        code_postal="13400",
        courriel_titulaire="t@example.com",
        date_debut_droit_acces=date(2026, 1, 1),
        date_fin_droit_acces=date(2027, 1, 1),
    )


class TestPcePath:
    @pytest.mark.parametrize("pce", ["09999999900617", "GI999055", " GI999055 "])
    def test_accepts_the_two_pce_formats_and_strips(self, pce):
        spec = rq.donnees_techniques(pce)

        assert spec.path == f"/pce/{pce.strip()}/donnees_techniques"
        assert spec.identifiant == pce.strip()

    @pytest.mark.parametrize("pce", ["", "0999999999999", "GI99905", "gi999055", "abc"])
    def test_refuses_an_invalid_pce_before_any_call(self, pce):
        with pytest.raises(ValueError, match="PCE invalide"):
            rq.donnees_techniques(pce)


class TestBuilders:
    def test_lister_droits_acces_accepts_ndjson(self):
        spec = rq.lister_droits_acces()

        assert (spec.method, spec.path, spec.accept) == (
            "GET",
            "/droits_acces",
            rq.NDJSON,
        )
        assert spec.endpoint is rq.Endpoint.DROITS_ACCES

    def test_consulter_droits_acces_posts_the_filter(self):
        spec = rq.consulter_droits_acces(ListeAccesIn(id_pce=[PCE]))

        assert (spec.method, spec.path, spec.accept) == (
            "POST",
            "/droits_acces",
            rq.NDJSON,
        )
        assert spec.json_body == {"id_pce": [PCE]}

    def test_demander_droit_acces_puts_the_payload(self):
        spec = rq.demander_droit_acces(PCE, _demande())

        assert (spec.method, spec.path) == ("PUT", f"/pce/{PCE}/droit_acces")
        assert spec.json_body["perim_donnees_publiees"] == "Vrai"
        assert spec.accept == rq.JSON

    def test_revoquer_droit_acces_patches_without_body(self):
        spec = rq.revoquer_droit_acces(" abc-123 ")

        assert (spec.method, spec.path) == ("PATCH", "/droit_acces/abc-123")
        assert spec.json_body is None and spec.identifiant == "abc-123"

    def test_revoquer_refuses_an_empty_id(self):
        with pytest.raises(ValueError, match="vide"):
            rq.revoquer_droit_acces("  ")

    def test_periode_endpoints_send_the_period_as_query_params(self):
        periode = PeriodeQuery(date_debut=date(2024, 1, 1), date_fin=date(2024, 12, 31))

        publiees = rq.consos_publiees(PCE, periode)
        informatives = rq.consos_informatives(PCE, PeriodeQuery(periode="2024"))
        injections = rq.injections_publiees(PCE, PeriodeQuery(periode="2024-W03"))

        assert publiees.path.endswith("/donnees_consos_publiees")
        assert publiees.params == (
            ("date_debut", "2024-01-01"),
            ("date_fin", "2024-12-31"),
        )
        assert publiees.accept == rq.NDJSON
        assert informatives.params == (("periode", "2024"),)
        assert informatives.endpoint is rq.Endpoint.CONSOS_INFORMATIVES
        assert injections.params_list() == [("periode", "2024-W03")]
        assert injections.endpoint is rq.Endpoint.INJECTIONS_PUBLIEES

    def test_donnees_contractuelles_repeats_the_filtre_param(self):
        spec = rq.donnees_contractuelles(PCE, ["cja", "car"])

        assert spec.params == (("filtre", "cja"), ("filtre", "car"))
        assert rq.donnees_contractuelles(PCE).params == ()


class TestTransmettrePreuves:
    def test_builds_one_multipart_part_per_file(self):
        fichiers = [
            PreuveFichier("a.pdf", b"a"),
            PreuveFichier("b.png", b"b", "image/png"),
        ]

        spec = rq.transmettre_preuves("id-1", fichiers)

        assert (spec.method, spec.path) == ("PUT", "/droit_acces/id-1/preuves")
        assert spec.files == (
            ("preuves", ("a.pdf", b"a", "application/pdf")),
            ("preuves", ("b.png", b"b", "image/png")),
        )
        assert spec.endpoint is rq.Endpoint.PREUVES

    def test_refuses_zero_or_more_than_three_files(self):
        with pytest.raises(ValueError, match="entre 1 et 3"):
            rq.transmettre_preuves("id-1", [])
        with pytest.raises(ValueError, match="entre 1 et 3"):
            rq.transmettre_preuves(
                "id-1", [PreuveFichier(f"{i}.pdf", b"x") for i in range(4)]
            )

    def test_refuses_a_file_over_4_mib(self):
        with pytest.raises(ValueError, match="4 Mo"):
            rq.transmettre_preuves(
                "id-1",
                [PreuveFichier("big.pdf", b"x" * (GRDF_ADICT_MAX_PREUVE_BYTES + 1))],
            )

    def test_refuses_a_nameless_file(self):
        with pytest.raises(ValueError, match="nom de fichier"):
            rq.transmettre_preuves("id-1", [PreuveFichier(" ", b"x")])


def test_token_request_is_a_client_credentials_form():
    req = rq.token_request("https://t/token", "id", "secret", "/adict/bas/v6")

    assert req.url == "https://t/token"
    assert req.data == {
        "grant_type": "client_credentials",
        "client_id": "id",
        "client_secret": "secret",
        "scope": "/adict/bas/v6",
    }
