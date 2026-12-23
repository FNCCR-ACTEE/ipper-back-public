"""Unit tests of the GRDF consent proof document (IS-2074) and of its
automatic transmission and alerts (IS-2054)."""

from datetime import UTC, date, datetime
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from pypdf import PdfReader
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.grdf import GRDF_ADICT_MAX_PREUVE_BYTES
from app.enums.email_queue_result import EmailQueueResultEnum
from app.enums.grdf_preuve_alerte_motif import GrdfPreuveAlerteMotifEnum
from app.exceptions.consentement import (
    ConsentementPreuveGenerationError,
    ConsentementPreuveNotFoundError,
)
from app.exceptions.grdf import (
    GrdfDroitAccesConflictError,
    GrdfDroitAccesIntrouvableError,
    GrdfDroitAccesNonDeclareError,
    GrdfTimeoutError,
)
from app.integrations.grdf.model import StatutTraitement
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.services import grdf_preuve as service


GENERATED_AT = datetime(2026, 12, 2, 13, 30, tzinfo=UTC)
PCE_AJOUTE = ("98765432109876", "01000", datetime(2026, 11, 20, 8, 0, tzinfo=UTC))


def _preuve(**overrides) -> dict:
    preuve = {
        "provider": "grdf",
        "op": {"id": "219400801", "nom": "Commune d'Exempleville"},
        "texte_consentement_version": "grdf-v1",
        "champs": {
            "data_collection_accepted": True,
            "privacy_notice_acknowledged": True,
        },
        "titulaire": {
            "raison_sociale": "Commune d'Exempleville",
            "courriel": "energie@exempleville.fr",
            "telephone": "0712345678",
        },
        "date_debut": "2026-11-12",
        "date_fin": "2027-11-12",
        "perimetre": {
            "perim_donnees_conso_debut": "2023-11-12",
            "perim_donnees_conso_fin": "2027-11-12",
            "perim_donnees_contractuelles": True,
            "perim_donnees_techniques": True,
            "perim_donnees_informatives": True,
            "perim_donnees_publiees": True,
        },
        "pce": [
            {"pce": "01234567890123", "code_postal": "01000"},
            {"pce": "GI012345", "code_postal": None},
        ],
        "signataire": {
            "nom": "Dupont",
            "prenom": "Camille",
            "email": "camille.dupont@exempleville.fr",
        },
        # 09:42 UTC is 10:42 in Paris in November.
        "accepte_le": "2026-11-12T09:42:10.123456+00:00",
        "ip": "203.0.113.7",
        "user_agent": "Mozilla/5.0 (IS-2074 test)",
    }
    preuve.update(overrides)
    return preuve


def _pdf_text(pdf: bytes) -> str:
    """Text of the PDF on one line: the layout wraps sentences anywhere."""
    reader = PdfReader(io.BytesIO(pdf))
    return " ".join(" ".join(page.extract_text() for page in reader.pages).split())


def _consentement(**overrides) -> ConsentementCollecte:
    values = {
        "id": uuid.uuid4(),
        "op_id": "219400801",
        "provider": "grdf",
        "status": "active",
        "preuve": _preuve(),
    }
    values.update(overrides)
    return ConsentementCollecte(**values)


@pytest.fixture
def db():
    return AsyncMock(spec=AsyncSession)


def _db_with_rows(db, rows):
    result = MagicMock()
    result.all.return_value = rows
    db.execute.return_value = result
    return db


class TestConstruireContexte:
    def test_maps_the_frozen_proof(self):
        contexte = service.construire_contexte(_preuve(), [PCE_AJOUTE], GENERATED_AT)

        assert contexte["titulaire"]["raison_sociale"] == "Commune d'Exempleville"
        assert contexte["tiers"]["denomination_sociale"] == "SASU FNCCR"
        assert contexte["donnees"] == {
            "publiees": True,
            "informatives": True,
            "contractuelles": True,
            "techniques": True,
        }
        assert contexte["periode"] == {"debut": "12/11/2023", "fin": "12/11/2027"}
        assert contexte["pces"] == [
            {"numero": "01234567890123", "code_postal": "01000"},
            {"numero": "GI012345", "code_postal": None},
        ]
        assert contexte["pces_ajoutes"] == [
            {
                "numero": "98765432109876",
                "code_postal": "01000",
                "declare_le": "20/11/2026",
            }
        ]
        assert contexte["date_debut"] == "12/11/2026"
        assert contexte["date_fin"] == "12/11/2027"
        assert contexte["accepte_le_date"] == "12/11/2026"
        assert contexte["accepte_le_heure"] == "10:42"
        assert contexte["texte_version"] == "grdf-v1"
        assert contexte["genere_le"] == "02/12/2026 à 14:30"
        assert [champ["coche"] for champ in contexte["champs"]] == [True, True]

    def test_unticked_perimeter_is_not_ticked(self):
        preuve = _preuve()
        preuve["perimetre"]["perim_donnees_informatives"] = False

        contexte = service.construire_contexte(preuve, [], GENERATED_AT)

        assert contexte["donnees"]["informatives"] is False
        assert contexte["donnees"]["publiees"] is True


class TestRendrePreuvePdf:
    def test_pdf_holds_the_grdf_criteria_and_the_trace(self):
        pdf = service.rendre_preuve_pdf(_preuve(), [], GENERATED_AT)
        text = _pdf_text(pdf)

        assert pdf.startswith(b"%PDF")
        assert len(pdf) < GRDF_ADICT_MAX_PREUVE_BYTES
        # 1. Holder and meters
        assert "Commune d'Exempleville" in text
        assert "01234567890123 / CP : 01000" in text
        assert "GI012345" in text
        # 2. Requester
        assert "SASU FNCCR" in text
        # 3. Period
        assert "12/11/2026" in text
        assert "Date de fin du consentement : 12/11/2027" in text
        # 4. Purpose: explicit consent given to GRDF for the transfer
        assert "vous autorisez GRDF" in text
        assert "Communiquer directement au Tiers Autorisé" in text
        # 5. Perimeter
        assert "Les données publiées" in text
        assert "Les données techniques" in text
        # Trace of the electronic consent
        assert "Camille Dupont (camille.dupont@exempleville.fr)" in text
        assert "12/11/2026 à 10:42 (heure de Paris)" in text
        assert "203.0.113.7" in text
        assert "Mozilla/5.0 (IS-2074 test)" in text
        assert "grdf-v1" in text
        assert "Document généré le 02/12/2026 à 14:30" in text

    def test_meter_added_after_signature_is_listed_with_its_date(self):
        text = _pdf_text(
            service.rendre_preuve_pdf(_preuve(), [PCE_AJOUTE], GENERATED_AT)
        )

        assert "98765432109876 / CP : 01000 – déclaré le 20/11/2026" in text

    def test_no_added_meter_section_without_added_meter(self):
        html = service.rendre_preuve_html(_preuve(), [], GENERATED_AT)

        assert "PCE ajouté(s)" not in html

    def test_values_are_escaped(self):
        preuve = _preuve()
        preuve["titulaire"]["raison_sociale"] = "<b>Commune</b> & Cie"

        html = service.rendre_preuve_html(preuve, [], GENERATED_AT)

        assert "&lt;b&gt;Commune&lt;/b&gt; &amp; Cie" in html

    def test_unknown_text_version_fails(self):
        with pytest.raises(ConsentementPreuveGenerationError, match="grdf-v0"):
            service.rendre_preuve_pdf(
                _preuve(texte_consentement_version="grdf-v0"), [], GENERATED_AT
            )

    def test_proof_over_the_grdf_limit_fails(self, monkeypatch):
        monkeypatch.setattr(service, "GRDF_ADICT_MAX_PREUVE_BYTES", 100)

        with pytest.raises(ConsentementPreuveGenerationError, match="GRDF limit"):
            service.rendre_preuve_pdf(_preuve(), [], GENERATED_AT)


class TestListerPcesAjoutes:
    @pytest.mark.asyncio
    async def test_keeps_first_declaration_of_meters_absent_from_the_proof(self, db):
        later = datetime(2026, 11, 25, 8, 0, tzinfo=UTC)
        _db_with_rows(
            db,
            [
                # In the frozen proof: not an added meter.
                ("01234567890123", "01000", PCE_AJOUTE[2]),
                PCE_AJOUTE,
                # Declared again later: the first declaration wins.
                ("98765432109876", "01000", later),
            ],
        )

        ajoutes = await service.lister_pces_ajoutes(db, _consentement())

        assert ajoutes == [PCE_AJOUTE]


class TestGenererPreuve:
    @pytest.mark.asyncio
    async def test_generates_the_pdf_of_a_grdf_consent(self, db):
        _db_with_rows(db, [PCE_AJOUTE])

        pdf = await service.generer_preuve(db, _consentement())

        text = _pdf_text(pdf)
        assert "Commune d'Exempleville" in text
        assert "98765432109876" in text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "overrides",
        [{"provider": "enedis", "preuve": None}, {"preuve": None}],
        ids=["enedis", "grdf_without_proof"],
    )
    async def test_consent_without_proof_is_not_found(self, db, overrides):
        with pytest.raises(ConsentementPreuveNotFoundError):
            await service.generer_preuve(db, _consentement(**overrides))

        db.execute.assert_not_called()


class TestTransmettrePreuve:
    @pytest.mark.asyncio
    async def test_sends_the_pdf_of_the_proof_and_stamps_the_right(self, db):
        consentement = _consentement()
        _db_with_rows(db, [])
        db.get.return_value = consentement
        droit = GrdfDroitAcces(
            id=uuid.uuid4(),
            consentement_id=consentement.id,
            id_droit_acces="34ed04b3-1371-4418-93fe-0467760c7919",
            preuve_alertes={
                "echec": "2026-12-02T02:00:00+00:00",
                "controle_rouvert": "2026-12-02T02:00:00+00:00",
            },
        )
        client = MagicMock()
        client.transmettre_preuves = AsyncMock(
            return_value=StatutTraitement(
                code_statut_traitement="0000000000",
                message_retour_traitement="OK",
            )
        )

        statut = await service.transmettre_preuve(db, client, droit)

        id_droit, fichiers = client.transmettre_preuves.await_args.args
        assert id_droit == "34ed04b3-1371-4418-93fe-0467760c7919"
        assert len(fichiers) == 1
        assert fichiers[0].filename == "preuve.pdf"
        assert fichiers[0].content_type == "application/pdf"
        text = _pdf_text(fichiers[0].content)
        assert "Commune d'Exempleville" in text
        assert "01234567890123 / CP : 01000" in text
        assert statut.code_statut_traitement == "0000000000"
        assert droit.preuve_transmise_at is not None
        assert droit.last_code_statut == "0000000000"
        assert droit.last_message == "OK"
        # The alerts of before this transmission are settled: GRDF asking
        # again after it must reach the CSM.
        assert droit.preuve_alertes is None
        db.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_grdf_refusal_propagates_and_leaves_the_right_untouched(self, db):
        consentement = _consentement()
        _db_with_rows(db, [])
        db.get.return_value = consentement
        droit = GrdfDroitAcces(
            id=uuid.uuid4(),
            consentement_id=consentement.id,
            id_droit_acces="34ed04b3-1371-4418-93fe-0467760c7921",
            preuve_alertes={"echec": "2026-12-02T02:00:00+00:00"},
        )
        client = MagicMock()
        client.transmettre_preuves = AsyncMock(
            side_effect=GrdfDroitAccesConflictError.__new__(GrdfDroitAccesConflictError)
        )

        with pytest.raises(GrdfDroitAccesConflictError):
            await service.transmettre_preuve(db, client, droit)

        assert droit.preuve_transmise_at is None
        assert list(droit.preuve_alertes) == ["echec"]
        db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_right_never_declared_is_rejected(self, db):
        droit = GrdfDroitAcces(id=uuid.uuid4(), consentement_id=uuid.uuid4())
        client = MagicMock()
        client.transmettre_preuves = AsyncMock()

        with pytest.raises(GrdfDroitAccesNonDeclareError):
            await service.transmettre_preuve(db, client, droit)

        client.transmettre_preuves.assert_not_awaited()


def _droit(**overrides) -> SimpleNamespace:
    """An access right under GRDF control, as ``verifier_preuves`` loads it."""
    values = {
        "id": uuid.uuid4(),
        "id_droit_acces": "34ed04b3-1371-4418-93fe-0467760c7919",
        "date_limite_transmission_preuve": date(2026, 12, 31),
        "preuve_transmise_at": None,
        "synced_at": datetime(2026, 12, 3, 2, 0, tzinfo=UTC),
        "preuve_alertes": None,
        "pdl": SimpleNamespace(
            pdl_identifier="01234567890123",
            op=SimpleNamespace(nom="Commune d'Exempleville"),
        ),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _db_with_droits(db, droits):
    result = MagicMock()
    result.scalars.return_value.all.return_value = droits
    db.execute.return_value = result
    return db


@pytest.fixture
def queue_email():
    with patch.object(
        service,
        "queue_transactional_email",
        AsyncMock(return_value=EmailQueueResultEnum.queued),
    ) as mock:
        yield mock


class TestJoursOuvresRestants:
    def test_a_plain_week(self):
        # Thursday 3 -> Thursday 10 December 2026: Fri, Mon, Tue, Wed, Thu.
        assert service.jours_ouvres_restants(date(2026, 12, 10), date(2026, 12, 3)) == 5

    def test_the_weekend_does_not_count(self):
        # Friday -> Monday: Monday only.
        assert service.jours_ouvres_restants(date(2026, 12, 7), date(2026, 12, 4)) == 1

    def test_a_public_holiday_does_not_count(self):
        # Wednesday 23 -> Monday 28 December 2026: Thursday 24 and Monday 28,
        # Friday 25 is Christmas.
        assert (
            service.jours_ouvres_restants(date(2026, 12, 28), date(2026, 12, 23)) == 2
        )

    def test_a_moving_holiday_does_not_count(self):
        # Easter Monday is 6 April 2026: Friday 3 -> Tuesday 7 leaves Tuesday.
        assert service.jours_ouvres_restants(date(2026, 4, 7), date(2026, 4, 3)) == 1

    def test_the_deadline_day_itself_leaves_nothing(self):
        assert service.jours_ouvres_restants(date(2026, 12, 3), date(2026, 12, 3)) == 0

    def test_a_passed_deadline_is_negative(self):
        assert service.jours_ouvres_restants(date(2026, 12, 1), date(2026, 12, 3)) == -2

    def test_a_deadline_passed_over_a_weekend_only_is_zero(self):
        # Friday 4 December 2026 seen on Sunday 6: no working day went by.
        assert service.jours_ouvres_restants(date(2026, 12, 4), date(2026, 12, 6)) == 0


class TestAlerterPreuve:
    @pytest.mark.asyncio
    async def test_mail_goes_to_the_csm_with_the_right_of_the_alert(self, queue_email):
        droit = _droit()

        sent = await service.alerter_preuve(
            droit, GrdfPreuveAlerteMotifEnum.echec, "La transmission a échoué."
        )

        assert sent is True
        kwargs = queue_email.await_args.kwargs
        assert kwargs["template_id"] == service.BREVO_TEMPLATE_GRDF_PREUVE_ALERTE
        assert kwargs["params"] == {
            "op": "Commune d'Exempleville",
            "pce": "01234567890123",
            "echeance": "31/12/2026",
            "motif": "La transmission a échoué.",
        }
        assert kwargs["queueing_lock"] == f"grdf-preuve-alerte-{droit.id}-echec"
        assert list(droit.preuve_alertes) == ["echec"]

    @pytest.mark.asyncio
    async def test_a_reason_is_mailed_once(self, queue_email):
        droit = _droit(preuve_alertes={"echec": "2026-12-02T02:00:00+00:00"})

        sent = await service.alerter_preuve(
            droit, GrdfPreuveAlerteMotifEnum.echec, "La transmission a échoué."
        )

        assert sent is False
        queue_email.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_another_reason_is_still_mailed(self, queue_email):
        droit = _droit(preuve_alertes={"echec": "2026-12-02T02:00:00+00:00"})

        sent = await service.alerter_preuve(
            droit, GrdfPreuveAlerteMotifEnum.echeance, "Il reste 3 jours."
        )

        assert sent is True
        assert set(droit.preuve_alertes) == {"echec", "echeance"}

    @pytest.mark.asyncio
    async def test_a_mail_not_queued_is_not_recorded(self, queue_email):
        queue_email.return_value = EmailQueueResultEnum.failed
        droit = _droit()

        sent = await service.alerter_preuve(
            droit, GrdfPreuveAlerteMotifEnum.echec, "La transmission a échoué."
        )

        assert sent is False
        assert droit.preuve_alertes is None


class TestVerifierPreuves:
    TODAY = date(2026, 12, 3)

    @pytest.mark.asyncio
    async def test_a_pending_proof_is_sent_without_any_mail(self, db, queue_email):
        droit = _droit()
        _db_with_droits(db, [droit])
        client = MagicMock()

        with patch.object(service, "transmettre_preuve", AsyncMock()) as transmettre:
            result = await service.verifier_preuves(db, client, today=self.TODAY)

        transmettre.assert_awaited_once_with(db, client, droit)
        queue_email.assert_not_awaited()
        assert result == {
            "status": "checked",
            "en_attente": 1,
            "transmises": 1,
            "echecs": 0,
            "alertes": 0,
        }

    @pytest.mark.asyncio
    async def test_a_proof_already_sent_is_never_sent_again(self, db, queue_email):
        droit = _droit(preuve_transmise_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC))
        _db_with_droits(db, [droit])

        with patch.object(service, "transmettre_preuve", AsyncMock()) as transmettre:
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        transmettre.assert_not_awaited()
        # GRDF still awaits a proof: the CSM is told, and decides.
        assert "20/11/2026" in queue_email.await_args.kwargs["params"]["motif"]
        assert list(droit.preuve_alertes) == ["controle_rouvert"]
        assert result["transmises"] == 0
        assert result["alertes"] == 1

    @pytest.mark.asyncio
    async def test_a_proof_just_sent_waits_for_the_next_sync(self, db, queue_email):
        # Sent after the last mirror of GRDF's state: ``en_attente`` is the
        # state from before the transmission, not a control opened again.
        droit = _droit(preuve_transmise_at=datetime(2026, 12, 3, 2, 5, tzinfo=UTC))
        _db_with_droits(db, [droit])

        with patch.object(service, "transmettre_preuve", AsyncMock()) as transmettre:
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        transmettre.assert_not_awaited()
        queue_email.assert_not_awaited()
        assert result["alertes"] == 0

    @pytest.mark.asyncio
    async def test_a_proof_already_sent_still_alerts_on_a_near_deadline(
        self, db, queue_email
    ):
        # GRDF still awaits a proof 5 working days before its deadline: the
        # right is at stake whether or not a proof was sent before.
        droit = _droit(
            preuve_transmise_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
            date_limite_transmission_preuve=date(2026, 12, 10),
        )
        _db_with_droits(db, [droit])

        with patch.object(service, "transmettre_preuve", AsyncMock()) as transmettre:
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        transmettre.assert_not_awaited()
        assert list(droit.preuve_alertes) == ["controle_rouvert", "echeance"]
        assert result["alertes"] == 2
        motif = queue_email.await_args_list[-1].kwargs["params"]["motif"]
        assert "5 jour(s) ouvré(s)" in motif
        assert "n'est pas transmise" not in motif

    @pytest.mark.asyncio
    async def test_a_proof_already_sent_alerts_on_a_passed_deadline(
        self, db, queue_email
    ):
        droit = _droit(
            preuve_transmise_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
            date_limite_transmission_preuve=date(2026, 12, 1),
            preuve_alertes={"controle_rouvert": "2026-11-25T02:00:00+00:00"},
        )
        _db_with_droits(db, [droit])

        with patch.object(service, "transmettre_preuve", AsyncMock()):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert set(droit.preuve_alertes) == {"controle_rouvert", "echeance"}
        assert result["alertes"] == 1
        assert "dépassée" in queue_email.await_args.kwargs["params"]["motif"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "today",
        [
            pytest.param(date(2026, 12, 5), id="saturday"),
            pytest.param(date(2026, 12, 6), id="sunday"),
        ],
    )
    async def test_a_deadline_passed_on_a_weekend_is_told_passed(
        self, db, queue_email, today
    ):
        # Deadline on Friday 4 December 2026: no working day went by since,
        # the mail must still not say that 0 working day is left.
        droit = _droit(date_limite_transmission_preuve=date(2026, 12, 4))
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(side_effect=GrdfTimeoutError())

        with patch.object(service, "transmettre_preuve", transmettre):
            await service.verifier_preuves(db, MagicMock(), today=today)

        motif = queue_email.await_args_list[-1].kwargs["params"]["motif"]
        assert "l'échéance est dépassée" in motif
        assert "jour(s) ouvré(s)" not in motif

    @pytest.mark.asyncio
    async def test_the_deadline_day_itself_is_not_passed(self, db, queue_email):
        droit = _droit(date_limite_transmission_preuve=self.TODAY)
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(side_effect=GrdfTimeoutError())

        with patch.object(service, "transmettre_preuve", transmettre):
            await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        motif = queue_email.await_args_list[-1].kwargs["params"]["motif"]
        assert "il reste 0 jour(s) ouvré(s)" in motif

    @pytest.mark.asyncio
    async def test_the_alerts_of_a_right_are_committed_before_the_next_one(
        self, db, queue_email
    ):
        # The mail is queued outside of the transaction: a crash on a later
        # right must not roll the recorded alert back, or the retry of the
        # task would mail it again.
        alerte, plante = _droit(), _droit()
        _db_with_droits(db, [alerte, plante])
        commits_before_crash = []

        async def _transmettre(_db, _client, droit):
            if droit is alerte:
                raise GrdfTimeoutError()
            commits_before_crash.append(db.commit.await_count)
            raise RuntimeError("unexpected")

        with (
            patch.object(service, "transmettre_preuve", _transmettre),
            pytest.raises(RuntimeError),
        ):
            await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert list(alerte.preuve_alertes) == ["echec"]
        assert commits_before_crash == [1]

    @pytest.mark.asyncio
    async def test_a_proof_already_sent_mails_nothing_the_next_day(
        self, db, queue_email
    ):
        droit = _droit(
            preuve_transmise_at=datetime(2026, 11, 20, 8, 0, tzinfo=UTC),
            date_limite_transmission_preuve=date(2026, 12, 10),
            preuve_alertes={
                "controle_rouvert": "2026-12-02T02:00:00+00:00",
                "echeance": "2026-12-02T02:00:00+00:00",
            },
        )
        _db_with_droits(db, [droit])

        with patch.object(service, "transmettre_preuve", AsyncMock()):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        queue_email.assert_not_awaited()
        assert result["alertes"] == 0

    @pytest.mark.asyncio
    async def test_a_failure_alerts_and_does_not_stop_the_other_rights(
        self, db, queue_email
    ):
        ko, ok = _droit(), _droit()
        _db_with_droits(db, [ko, ok])
        transmettre = AsyncMock(side_effect=[GrdfTimeoutError(), None])

        with patch.object(service, "transmettre_preuve", transmettre):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert transmettre.await_count == 2
        assert list(ko.preuve_alertes) == ["echec"]
        assert ok.preuve_alertes is None
        assert result["transmises"] == 1
        assert result["echecs"] == 1
        assert result["alertes"] == 1
        db.commit.assert_awaited()

    @pytest.mark.asyncio
    async def test_a_consent_without_frozen_proof_alerts(self, db, queue_email):
        droit = _droit()
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(
            side_effect=ConsentementPreuveNotFoundError(consentement_id=uuid.uuid4())
        )

        with patch.object(service, "transmettre_preuve", transmettre):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert list(droit.preuve_alertes) == ["echec"]
        assert result["echecs"] == 1

    @pytest.mark.asyncio
    async def test_a_near_deadline_alerts_on_top_of_the_failure(self, db, queue_email):
        # 5 working days left on Thursday 3 December 2026.
        droit = _droit(date_limite_transmission_preuve=date(2026, 12, 10))
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(side_effect=GrdfTimeoutError())

        with patch.object(service, "transmettre_preuve", transmettre):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert set(droit.preuve_alertes) == {"echec", "echeance"}
        assert result["alertes"] == 2
        motifs = [
            call.kwargs["params"]["motif"] for call in queue_email.await_args_list
        ]
        assert any("5 jour(s) ouvré(s)" in motif for motif in motifs)

    @pytest.mark.asyncio
    async def test_a_far_deadline_does_not_alert(self, db, queue_email):
        # 6 working days left: Friday 11 December 2026.
        droit = _droit(date_limite_transmission_preuve=date(2026, 12, 11))
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(side_effect=GrdfTimeoutError())

        with patch.object(service, "transmettre_preuve", transmettre):
            await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        assert list(droit.preuve_alertes) == ["echec"]

    @pytest.mark.asyncio
    async def test_the_same_failure_the_next_day_mails_nothing(self, db, queue_email):
        droit = _droit(
            date_limite_transmission_preuve=date(2026, 12, 10),
            preuve_alertes={
                "echec": "2026-12-02T02:00:00+00:00",
                "echeance": "2026-12-02T02:00:00+00:00",
            },
        )
        _db_with_droits(db, [droit])
        transmettre = AsyncMock(side_effect=GrdfTimeoutError())

        with patch.object(service, "transmettre_preuve", transmettre):
            result = await service.verifier_preuves(db, MagicMock(), today=self.TODAY)

        queue_email.assert_not_awaited()
        assert result["echecs"] == 1
        assert result["alertes"] == 0


class TestTransmettrePreuveAdmin:
    @pytest.mark.asyncio
    async def test_disabled_sync_sends_nothing(self, db):
        with patch.object(
            service,
            "get_grdf_adict_settings",
            return_value=SimpleNamespace(sync_enabled=False),
        ):
            result = await service.transmettre_preuve_admin(db, str(uuid.uuid4()))

        assert result == {"status": "skipped_sync_disabled"}
        db.get.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unknown_right_fails_the_run(self, db):
        db.get.return_value = None
        with (
            patch.object(
                service,
                "get_grdf_adict_settings",
                return_value=SimpleNamespace(sync_enabled=True),
            ),
            pytest.raises(GrdfDroitAccesIntrouvableError),
        ):
            await service.transmettre_preuve_admin(db, str(uuid.uuid4()))


class TestGetDroitTransmissible:
    @pytest.mark.asyncio
    async def test_returns_a_right_declared_to_grdf(self, db):
        droit = GrdfDroitAcces(id=uuid.uuid4(), id_droit_acces="id-1")
        db.get.return_value = droit

        assert await service.get_droit_transmissible(db, droit.id) is droit

    @pytest.mark.asyncio
    async def test_unknown_right_is_a_404(self, db):
        db.get.return_value = None

        with pytest.raises(GrdfDroitAccesIntrouvableError) as exc:
            await service.get_droit_transmissible(db, uuid.uuid4())

        assert exc.value.status_code == 404

    @pytest.mark.asyncio
    async def test_right_never_declared_is_a_409(self, db):
        # A declaration that did not go through: the row has no GRDF id.
        droit = GrdfDroitAcces(id=uuid.uuid4(), id_droit_acces=None)
        db.get.return_value = droit

        with pytest.raises(GrdfDroitAccesNonDeclareError) as exc:
            await service.get_droit_transmissible(db, droit.id)

        assert exc.value.status_code == 409
