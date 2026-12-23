"""Unit tests for the Enedis SGE distributor service.

The parser turns the SOAP envelope returned by ``consulter-dtc`` into a
``PDLEnedisDataResponse`` payload. Tests here build minimal point elements with
``lxml.etree`` and exercise each extractor independently, then cover the
asynchronous verification (``verify_pdl_distributor``) with a mocked SGE call.
"""

from unittest.mock import AsyncMock, patch
import uuid

from lxml import etree
import pytest

from app.exceptions.enedis import EnedisSgeTimeoutError
from app.models.pdl import PDLElectricite
from app.schemas.pdl_distributor import PDLVerifyDistributorResponse
from app.schemas.pdl_enedis import PDLEnedisDataResponse
from app.services.pdl_enedis import (
    _build_description,
    _parse_adresse_installation,
    _parse_communicant,
    _parse_point_payload,
    _parse_puissance_souscrite,
    _parse_segment,
    _parse_type_comptage,
    verify_pdl_distributor,
)


_SGE_NS = "http://www.enedis.fr/sge/b2b/services/consulterdonneestechniquescontractuelles/v1.0"


def _q(local: str) -> str:
    return f"{{{_SGE_NS}}}{local}"


def _empty_point() -> etree._Element:
    return etree.Element(_q("point"), attrib={"id": "12345678901234"})


class TestParseTypeComptage:
    def test_returns_libelle_when_present(self):
        point = _empty_point()
        sit = etree.SubElement(point, _q("situationComptage"))
        disp = etree.SubElement(sit, _q("dispositifComptage"))
        tc = etree.SubElement(disp, _q("typeComptage"), attrib={"code": "AMM"})
        etree.SubElement(tc, _q("libelle")).text = "CCB+ (Linky)"

        assert _parse_type_comptage(point) == "CCB+ (Linky)"

    def test_falls_back_to_code_when_no_libelle(self):
        point = _empty_point()
        sit = etree.SubElement(point, _q("situationComptage"))
        disp = etree.SubElement(sit, _q("dispositifComptage"))
        etree.SubElement(disp, _q("typeComptage"), attrib={"code": "AMM"})

        assert _parse_type_comptage(point) == "AMM"

    def test_returns_none_when_absent(self):
        assert _parse_type_comptage(_empty_point()) is None


class TestParseSegment:
    def test_returns_code_attribute(self):
        point = _empty_point()
        donnees = etree.SubElement(point, _q("donneesGenerales"))
        etree.SubElement(donnees, _q("segment"), attrib={"code": "C5"})

        assert _parse_segment(point) == "C5"

    def test_falls_back_to_libelle(self):
        point = _empty_point()
        donnees = etree.SubElement(point, _q("donneesGenerales"))
        seg = etree.SubElement(donnees, _q("segment"))
        etree.SubElement(seg, _q("libelle")).text = "Résidentiel"

        assert _parse_segment(point) == "Résidentiel"

    def test_returns_none_when_absent(self):
        assert _parse_segment(_empty_point()) is None


class TestParsePuissanceSouscrite:
    def test_returns_float(self):
        point = _empty_point()
        contractuelle = etree.SubElement(point, _q("situationContractuelle"))
        structure = etree.SubElement(contractuelle, _q("structureTarifaire"))
        puissance = etree.SubElement(structure, _q("puissanceSouscriteMax"))
        etree.SubElement(puissance, _q("valeur")).text = "12"
        etree.SubElement(puissance, _q("unite")).text = "kVA"

        assert _parse_puissance_souscrite(point) == 12.0

    def test_returns_none_when_situation_contractuelle_absent(self):
        # This mirrors the partial-consent case where SGE does not return
        # contract-side data nor a connection power.
        assert _parse_puissance_souscrite(_empty_point()) is None

    def test_falls_back_to_puissance_raccordement_without_consent(self):
        # Without consent there is no situationContractuelle, but SGE still
        # returns the connection power under situationAlimentation.
        point = _empty_point()
        alim = etree.SubElement(point, _q("situationAlimentation"))
        principale = etree.SubElement(alim, _q("alimentationPrincipale"))
        raccordement = etree.SubElement(
            principale, _q("puissanceRaccordementSoutirage")
        )
        etree.SubElement(raccordement, _q("valeur")).text = "9"
        etree.SubElement(raccordement, _q("unite")).text = "kVA"

        assert _parse_puissance_souscrite(point) == 9.0

    def test_prefers_contractual_over_raccordement(self):
        point = _empty_point()
        contractuelle = etree.SubElement(point, _q("situationContractuelle"))
        structure = etree.SubElement(contractuelle, _q("structureTarifaire"))
        puissance = etree.SubElement(structure, _q("puissanceSouscriteMax"))
        etree.SubElement(puissance, _q("valeur")).text = "12"
        alim = etree.SubElement(point, _q("situationAlimentation"))
        principale = etree.SubElement(alim, _q("alimentationPrincipale"))
        raccordement = etree.SubElement(
            principale, _q("puissanceRaccordementSoutirage")
        )
        etree.SubElement(raccordement, _q("valeur")).text = "9"

        assert _parse_puissance_souscrite(point) == 12.0

    def test_returns_none_when_valeur_not_a_number(self):
        point = _empty_point()
        contractuelle = etree.SubElement(point, _q("situationContractuelle"))
        structure = etree.SubElement(contractuelle, _q("structureTarifaire"))
        puissance = etree.SubElement(structure, _q("puissanceSouscriteMax"))
        etree.SubElement(puissance, _q("valeur")).text = "n/a"

        assert _parse_puissance_souscrite(point) is None


class TestParseCommunicant:
    def _point_with_tic(self, tic_activee: str) -> etree._Element:
        point = _empty_point()
        sit = etree.SubElement(point, _q("situationComptage"))
        disp = etree.SubElement(sit, _q("dispositifComptage"))
        compteurs = etree.SubElement(disp, _q("compteurs"))
        compteur = etree.SubElement(compteurs, _q("compteur"))
        etree.SubElement(compteur, _q("ticActivee")).text = tic_activee
        return point

    def test_true_when_tic_activee_true(self):
        assert _parse_communicant(self._point_with_tic("true")) is True

    def test_false_when_all_tic_indicators_false(self):
        assert _parse_communicant(self._point_with_tic("false")) is False

    def test_none_when_no_compteurs(self):
        assert _parse_communicant(_empty_point()) is None

    def test_true_when_any_tic_indicator_true(self):
        point = _empty_point()
        sit = etree.SubElement(point, _q("situationComptage"))
        disp = etree.SubElement(sit, _q("dispositifComptage"))
        compteurs = etree.SubElement(disp, _q("compteurs"))
        compteur = etree.SubElement(compteurs, _q("compteur"))
        etree.SubElement(compteur, _q("ticActivee")).text = "false"
        etree.SubElement(compteur, _q("ticStandard")).text = "true"
        assert _parse_communicant(point) is True

    def _point_with_releve(
        self, mode_code=None, mode_libelle=None, media_code=None, tic=None
    ) -> etree._Element:
        point = _empty_point()
        sit = etree.SubElement(point, _q("situationComptage"))
        if tic is not None:
            disp = etree.SubElement(sit, _q("dispositifComptage"))
            compteurs = etree.SubElement(disp, _q("compteurs"))
            compteur = etree.SubElement(compteurs, _q("compteur"))
            etree.SubElement(compteur, _q("ticActivee")).text = tic
        if mode_code is not None or mode_libelle is not None:
            mode = etree.SubElement(
                sit, _q("modeReleve"), attrib={"code": mode_code} if mode_code else {}
            )
            if mode_libelle:
                etree.SubElement(mode, _q("libelle")).text = mode_libelle
        if media_code is not None:
            etree.SubElement(sit, _q("mediaReleve"), attrib={"code": media_code})
        return point

    def test_tic_activable_alone_is_not_communicant(self):
        """« activable » only means the TIC could be enabled."""
        point = self._point_with_tic("false")
        compteur = point.find(f".//{_q('compteur')}")
        etree.SubElement(compteur, _q("ticActivable")).text = "true"
        assert _parse_communicant(point) is False

    def test_tele_acces_block_without_tic_is_communicant(self):
        """C1-C4 meters read through a tele-access line carry no TIC."""
        point = self._point_with_tic("false")
        compteur = point.find(f".//{_q('compteur')}")
        acces = etree.SubElement(compteur, _q("parametresTeleAcces"))
        etree.SubElement(acces, _q("numeroTelephone")).text = "0102030405"
        etree.SubElement(acces, _q("etatLigneTelephonique")).text = "Partagée"
        assert _parse_communicant(point) is True

    def test_mode_releve_trlv_code_without_compteurs(self):
        point = self._point_with_releve(mode_code="trlv")
        assert _parse_communicant(point) is True

    def test_mode_releve_libelle_without_code(self):
        point = self._point_with_releve(mode_libelle="Télérelevé")
        assert _parse_communicant(point) is True

    def test_media_releve_remote_code(self):
        point = self._point_with_releve(mode_code="PLAC", media_code="GSM")
        assert _parse_communicant(point) is True

    def test_plac_with_inactive_tic_is_false(self):
        point = self._point_with_releve(
            mode_code="PLAC", mode_libelle="Sur place", tic="false"
        )
        assert _parse_communicant(point) is False

    def test_nrlv_alone_is_false_not_none(self):
        """A modeReleve is a signal source: not the no-consent ``None``."""
        point = self._point_with_releve(mode_code="NRLV")
        assert _parse_communicant(point) is False


class TestParseAdresseInstallationAndDescription:
    def test_parses_all_fields(self):
        point = _empty_point()
        donnees = etree.SubElement(point, _q("donneesGenerales"))
        adresse = etree.SubElement(donnees, _q("adresseInstallation"))
        etree.SubElement(adresse, _q("batiment")).text = "Bat A"
        etree.SubElement(adresse, _q("numeroEtNomVoie")).text = "10 RUE DE LA PAIX"
        etree.SubElement(adresse, _q("commune")).text = "PARIS"

        parsed = _parse_adresse_installation(point)
        assert parsed is not None
        assert parsed.batiment == "Bat A"
        assert parsed.numero_et_nom_voie == "10 RUE DE LA PAIX"
        assert parsed.commune == "PARIS"
        # description concatenates non-empty parts in display order
        assert _build_description(parsed) == "Bat A, 10 RUE DE LA PAIX"

    def test_returns_none_when_block_absent(self):
        assert _parse_adresse_installation(_empty_point()) is None
        assert _build_description(None) is None


class TestParsePointPayloadIntegration:
    def test_full_payload(self):
        point = _empty_point()
        donnees = etree.SubElement(point, _q("donneesGenerales"))
        adresse = etree.SubElement(donnees, _q("adresseInstallation"))
        etree.SubElement(adresse, _q("numeroEtNomVoie")).text = "1 RUE TEST"
        etree.SubElement(adresse, _q("commune")).text = "PARIS"
        etree.SubElement(donnees, _q("segment"), attrib={"code": "C5"})

        sit = etree.SubElement(point, _q("situationComptage"))
        disp = etree.SubElement(sit, _q("dispositifComptage"))
        tc = etree.SubElement(disp, _q("typeComptage"))
        etree.SubElement(tc, _q("libelle")).text = "CCB+"
        compteurs = etree.SubElement(disp, _q("compteurs"))
        compteur = etree.SubElement(compteurs, _q("compteur"))
        etree.SubElement(compteur, _q("ticActivee")).text = "true"

        contractuelle = etree.SubElement(point, _q("situationContractuelle"))
        structure = etree.SubElement(contractuelle, _q("structureTarifaire"))
        puissance = etree.SubElement(structure, _q("puissanceSouscriteMax"))
        etree.SubElement(puissance, _q("valeur")).text = "9"

        data = _parse_point_payload(point)
        assert data.marque_modele == "CCB+"
        assert data.tarif == "C5"
        assert data.puissance_souscrite == 9.0
        assert data.est_communicant is True
        assert data.description == "1 RUE TEST"
        assert data.adresse_installation.commune == "PARIS"

    def test_returns_empty_when_no_point(self):
        # Envelope without any <point> child still returns an empty payload.
        envelope = etree.Element("{http://schemas.xmlsoap.org/soap/envelope/}Envelope")
        data = _parse_point_payload(envelope)
        assert data.marque_modele is None
        assert data.puissance_souscrite is None

    def test_parses_real_enedis_no_namespace_shape(self):
        # Real Enedis responses put <point> and its children in NO namespace
        # (only the SOAP wrapper is namespaced) and nest the commune name in a
        # <libelle> child. The parser must populate fields from this shape.
        point = etree.Element("point", attrib={"id": "22303762578841"})
        donnees = etree.SubElement(point, "donneesGenerales")
        adresse = etree.SubElement(donnees, "adresseInstallation")
        etree.SubElement(adresse, "numeroEtNomVoie").text = "38T RUE DU REVEILLON"
        commune = etree.SubElement(adresse, "commune", attrib={"code": "91114"})
        etree.SubElement(commune, "libelle").text = "BRUNOY"

        alim = etree.SubElement(point, "situationAlimentation")
        principale = etree.SubElement(alim, "alimentationPrincipale")
        raccordement = etree.SubElement(principale, "puissanceRaccordementSoutirage")
        etree.SubElement(raccordement, "valeur").text = "9"

        sit = etree.SubElement(point, "situationComptage")
        disp = etree.SubElement(sit, "dispositifComptage")
        tc = etree.SubElement(disp, "typeComptage", attrib={"code": "LINKY"})
        etree.SubElement(tc, "libelle").text = "Compteur Linky"
        compteurs = etree.SubElement(disp, "compteurs")
        compteur = etree.SubElement(compteurs, "compteur")
        etree.SubElement(compteur, "ticActivee").text = "true"

        data = _parse_point_payload(point)
        assert data.marque_modele == "Compteur Linky"
        assert data.est_communicant is True
        assert data.description == "38T RUE DU REVEILLON"
        assert data.adresse_installation.commune == "BRUNOY"
        assert data.puissance_souscrite == 9.0


@pytest.mark.parametrize(
    "tic_value,expected",
    [("true", True), ("True", True), ("false", False), ("", False)],
)
def test_communicant_case_insensitive(tic_value, expected):
    point = _empty_point()
    sit = etree.SubElement(point, _q("situationComptage"))
    disp = etree.SubElement(sit, _q("dispositifComptage"))
    compteurs = etree.SubElement(disp, _q("compteurs"))
    compteur = etree.SubElement(compteurs, _q("compteur"))
    if tic_value:
        etree.SubElement(compteur, _q("ticActivee")).text = tic_value
    assert _parse_communicant(point) is expected


def _electricity_pdl(**overrides) -> PDLElectricite:
    pdl = PDLElectricite(
        id=uuid.uuid4(),
        op_id="123456789",
        pdl_identifier="12345678901234",
        est_communicant=False,
        distributeur=None,
        puissance_souscrite=9,
        tarif="C5",
        marque_modele="Ancien compteur",
    )
    for key, value in overrides.items():
        setattr(pdl, key, value)
    return pdl


def _dtc(
    exists: bool,
    est_communicant: bool | None = None,
    consent_given: bool = True,
    code: str | None = "unset",
):
    if code == "unset":
        code = "SGT200" if exists else "SGT4F8"
    return PDLVerifyDistributorResponse(
        exists=exists,
        consent_given=consent_given,
        code=code,
        libelle="Succès" if exists else "Point inconnu",
        data=PDLEnedisDataResponse(
            est_communicant=est_communicant, puissance_souscrite=36
        )
        if exists
        else None,
    )


class TestVerifyPdlDistributor:
    """The verification writes ``distributeur``/``est_communicant`` only."""

    @staticmethod
    def _patches(fetch_result=None, *, fetch_side_effect=None, pending=True):
        fetch = AsyncMock(return_value=fetch_result, side_effect=fetch_side_effect)
        pending_mock = AsyncMock(return_value=pending)
        defer = AsyncMock(return_value=True)
        return (
            patch("app.services.pdl_enedis.fetch_enedis_data", fetch),
            patch("app.services.enedis_sync.is_backfill_pending", pending_mock),
            patch("app.services.enedis_sync.defer_pdl_backfill", defer),
            fetch,
            defer,
        )

    async def test_non_prm_identifier_skips_sge_call(self):
        db = AsyncMock()
        pdl = _electricity_pdl(pdl_identifier="LOCAL-1234")
        p_fetch, p_pending, p_defer, fetch, defer = self._patches()

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert outcome.status == "skipped_invalid_format"
        fetch.assert_not_awaited()
        defer.assert_not_awaited()
        db.commit.assert_not_awaited()
        assert pdl.distributeur is None

    async def test_point_found_communicating_sets_fields_and_defers_backfill(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, fetch, defer = self._patches(
            _dtc(exists=True, est_communicant=True)
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        fetch.assert_awaited_once_with(db, "12345678901234", "123456789")
        assert pdl.distributeur == "enedis"
        assert pdl.est_communicant is True
        db.commit.assert_awaited()
        defer.assert_awaited_once_with(pdl.id, "123456789")
        assert outcome.status == "verified"
        assert outcome.est_communicant is True
        assert outcome.backfill_deferred is True
        assert outcome.as_dict()["code"] == "SGT200"

    async def test_user_entered_fields_are_never_overwritten(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, _ = self._patches(
            _dtc(exists=True, est_communicant=True)
        )

        with p_fetch, p_pending, p_defer:
            await verify_pdl_distributor(db, pdl)

        assert pdl.puissance_souscrite == 9
        assert pdl.tarif == "C5"
        assert pdl.marque_modele == "Ancien compteur"

    async def test_point_found_without_meter_block_keeps_declared_communicant(self):
        """Without consent SGE omits the meter block: the user's value stays."""
        db = AsyncMock()
        pdl = _electricity_pdl(est_communicant=True)
        p_fetch, p_pending, p_defer, _, defer = self._patches(
            _dtc(exists=True, est_communicant=None, consent_given=False)
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur == "enedis"
        assert pdl.est_communicant is True
        assert outcome.est_communicant is None
        assert outcome.consent_given is False
        # Connected to Enedis → backfill deferred if pending
        defer.assert_awaited_once()

    def test_outcome_dict_is_json_friendly(self):
        from app.services.pdl_enedis import PDLVerificationOutcome

        assert PDLVerificationOutcome(status="not_found").as_dict() == {
            "status": "not_found",
            "consent_given": False,
            "code": None,
            "libelle": None,
            "est_communicant": None,
            "backfill_deferred": False,
        }

    async def test_non_communicating_meter_is_still_backfilled(self):
        """``est_communicant`` is informational: a point found by Enedis is
        backfilled whatever its meter reads like (SGE decides per point)."""
        db = AsyncMock()
        pdl = _electricity_pdl(est_communicant=True)
        p_fetch, p_pending, p_defer, _, defer = self._patches(
            _dtc(exists=True, est_communicant=False)
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur == "enedis"
        assert pdl.est_communicant is False
        defer.assert_awaited_once_with(pdl.id, "123456789")
        assert outcome.backfill_deferred is True

    async def test_backfill_not_deferred_when_not_pending(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, defer = self._patches(
            _dtc(exists=True, est_communicant=True), pending=False
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        defer.assert_not_awaited()
        assert outcome.backfill_deferred is False

    async def test_point_not_found_clears_distributeur_keeps_communicant(self):
        db = AsyncMock()
        pdl = _electricity_pdl(est_communicant=True, distributeur="enedis")
        p_fetch, p_pending, p_defer, _, defer = self._patches(_dtc(exists=False))

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur is None
        assert pdl.est_communicant is True
        db.commit.assert_awaited()
        defer.assert_not_awaited()
        assert outcome.status == "not_found"
        assert outcome.code == "SGT4F8"

    async def test_transport_error_propagates_without_writing(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, defer = self._patches(
            fetch_side_effect=EnedisSgeTimeoutError()
        )

        with p_fetch, p_pending, p_defer, pytest.raises(EnedisSgeTimeoutError):
            await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur is None
        db.commit.assert_not_awaited()
        defer.assert_not_awaited()

    @pytest.mark.parametrize("code", ["SGT4F6", "SGT4F7", "SGT4F8"])
    async def test_known_rejection_codes_are_definitive(self, code):
        """Point inexistant / critères insuffisants / trop de résultats."""
        db = AsyncMock()
        pdl = _electricity_pdl(distributeur="enedis")
        p_fetch, p_pending, p_defer, _, _ = self._patches(_dtc(exists=False, code=code))

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert outcome.status == "not_found"
        assert pdl.distributeur is None
        assert pdl.distributeur_verifie_at is not None
        db.commit.assert_awaited()

    @pytest.mark.parametrize("code", [None, "SGT4G2", "SGT500"])
    async def test_unrecognized_rejection_is_inconclusive_and_writes_nothing(
        self, code
    ):
        """A SOAP fault (no code) or a non-point SGT code is not a rejection
        of the point: the PDL stays untouched so the daily sweep retries."""
        db = AsyncMock()
        pdl = _electricity_pdl(est_communicant=True, distributeur="enedis")
        p_fetch, p_pending, p_defer, _, defer = self._patches(
            _dtc(exists=False, code=code)
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert outcome.status == "inconclusive"
        assert outcome.code == code
        assert pdl.distributeur == "enedis"
        assert pdl.est_communicant is True
        assert pdl.distributeur_verifie_at is None
        db.commit.assert_not_awaited()
        defer.assert_not_awaited()


class TestVerificationStamp:
    """``distributeur_verifie_at`` records every definitive SGE answer."""

    async def test_point_found_stamps_verification(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, _ = TestVerifyPdlDistributor._patches(
            _dtc(exists=True, est_communicant=True)
        )

        with p_fetch, p_pending, p_defer:
            await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur_verifie_at is not None

    async def test_point_rejected_stamps_verification(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, _ = TestVerifyPdlDistributor._patches(
            _dtc(exists=False)
        )

        with p_fetch, p_pending, p_defer:
            outcome = await verify_pdl_distributor(db, pdl)

        assert outcome.status == "not_found"
        assert pdl.distributeur_verifie_at is not None

    async def test_non_prm_identifier_is_not_stamped(self):
        db = AsyncMock()
        pdl = _electricity_pdl(pdl_identifier="LOCAL-1234")
        p_fetch, p_pending, p_defer, _, _ = TestVerifyPdlDistributor._patches()

        with p_fetch, p_pending, p_defer:
            await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur_verifie_at is None

    async def test_transport_error_is_not_stamped(self):
        db = AsyncMock()
        pdl = _electricity_pdl()
        p_fetch, p_pending, p_defer, _, _ = TestVerifyPdlDistributor._patches(
            fetch_side_effect=EnedisSgeTimeoutError()
        )

        with p_fetch, p_pending, p_defer, pytest.raises(EnedisSgeTimeoutError):
            await verify_pdl_distributor(db, pdl)

        assert pdl.distributeur_verifie_at is None
