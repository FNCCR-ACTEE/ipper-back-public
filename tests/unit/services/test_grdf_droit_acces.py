"""Unit tests of the GRDF ADICT access rights service."""

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import uuid

from procrastinate.exceptions import AlreadyEnqueued
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.grdf import GRDF_DROIT_ECHU_GRACE_DAYS
from app.enums.grdf_droit_acces_etat import GrdfDroitAccesEtatEnum
from app.enums.pdl_class import PDLClassEnum
from app.exceptions.grdf import (
    GrdfApiError,
    GrdfDroitAccesConflictError,
    GrdfDroitAccesNotFoundError,
    GrdfPceNotFoundError,
)
from app.integrations.grdf.model import (
    DemandeDroitAccesResult,
    DroitAcces,
    RoleTiers,
    StatutTraitement,
)
from app.models.consentement_collecte import ConsentementCollecte
from app.models.grdf_droit_acces import GrdfDroitAcces
from app.services import grdf_droit_acces as service


SERVICE = "app.services.grdf_droit_acces"
PCE = "09999999900617"


@pytest.fixture
def db():
    session = AsyncMock(spec=AsyncSession)
    session.add = MagicMock()
    return session


def _pdl(
    energy_class: str = PDLClassEnum.gaz_naturel.value,
    identifier: str = PCE,
    unit: str = "kwh",
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        op_id="219400801",
        energy_class=energy_class,
        pdl_identifier=identifier,
        unit=unit,
    )


def _consentement(**overrides) -> ConsentementCollecte:
    values = {
        "id": uuid.uuid4(),
        "op_id": "219400801",
        "provider": "grdf",
        "status": "active",
        "titulaire_raison_sociale": "Commune de Test",
        "titulaire_courriel": "energie@commune.fr",
        "titulaire_telephone": "0612345678",
        "date_debut": date.today() - timedelta(days=10),
        "date_fin": date.today() + timedelta(days=365),
    }
    values.update(overrides)
    return ConsentementCollecte(**values)


_CONSENTEMENT_ACTIF = _consentement()


def _patch_preconditions(consentement, *, live=None, code_postal="75001"):
    return (
        patch(
            f"{SERVICE}.get_active_grdf_consentement",
            AsyncMock(return_value=consentement),
        ),
        patch(f"{SERVICE}.get_non_terminal_droit", AsyncMock(return_value=live)),
        patch(f"{SERVICE}.resolve_code_postal", AsyncMock(return_value=code_postal)),
    )


async def _declare(db, client, pdl, consentement, **kwargs):
    db.get.return_value = pdl
    p1, p2, p3 = _patch_preconditions(consentement, **kwargs)
    with p1, p2, p3:
        return await service.declarer_droit_pdl(db, client, pdl.id)


def _added_droit(db) -> GrdfDroitAcces:
    return db.add.call_args.args[0]


class TestParseEtat:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("A valider", GrdfDroitAccesEtatEnum.a_valider),
            ("Active", GrdfDroitAccesEtatEnum.active),
            ("Révoquée", GrdfDroitAccesEtatEnum.revoquee),
            ("REVOQUEE", GrdfDroitAccesEtatEnum.revoquee),
            ("a reverifier", GrdfDroitAccesEtatEnum.a_reverifier),
            ("Obsolète", GrdfDroitAccesEtatEnum.obsolete),
            ("Refusée", GrdfDroitAccesEtatEnum.refusee),
        ],
    )
    def test_known_states_tolerate_case_and_accents(self, raw, expected):
        assert service.parse_etat(raw) is expected

    @pytest.mark.parametrize("raw", [None, "", "Inconnu"])
    def test_empty_or_unknown_is_none(self, raw):
        assert service.parse_etat(raw) is None

    @pytest.mark.parametrize("etat", list(GrdfDroitAccesEtatEnum))
    def test_grdf_label_round_trip(self, etat):
        assert service.parse_etat(etat.libelle_grdf) is etat

    def test_terminal_states(self):
        assert not GrdfDroitAccesEtatEnum.active.is_terminal
        assert GrdfDroitAccesEtatEnum.revoquee.is_terminal
        assert GrdfDroitAccesEtatEnum.refusee.is_terminal


class TestDeclarerDroitPdl:
    async def test_declares_and_stores_a_valider(self, db):
        """GIVEN a GRDF PCE under an active consent
        WHEN the right is declared
        THEN GRDF receives the holder and period, and the row is A valider."""
        client = AsyncMock()
        client.demander_droit_acces.return_value = DemandeDroitAccesResult(
            code_statut_traitement="0000000002",
            message_retour_traitement="En attente de validation du titulaire.",
            id_droit_acces="0b6c2c9e-0000-4000-8000-000000000001",
            etat_droit_acces="A valider",
        )
        consentement = _consentement()

        result = await _declare(db, client, _pdl(), consentement)

        assert result == {"status": "declared", "etat": "a_valider"}
        pce, demande = client.demander_droit_acces.await_args.args
        assert pce == PCE
        assert demande.role_tiers is RoleTiers.AUTORISE_CONTRAT_FOURNITURE
        assert demande.raison_sociale == "Commune de Test"
        assert demande.courriel_titulaire == "energie@commune.fr"
        assert demande.code_postal == "75001"
        # the right never starts in the past
        assert demande.date_debut_droit_acces == date.today()
        assert demande.date_fin_droit_acces == consentement.date_fin
        assert demande.perim_donnees_conso_debut.year == date.today().year - 3
        assert demande.perim_donnees_informatives is True
        droit = _added_droit(db)
        assert droit.etat == GrdfDroitAccesEtatEnum.a_valider.value
        assert droit.id_droit_acces == "0b6c2c9e-0000-4000-8000-000000000001"
        assert droit.consentement_id == consentement.id
        assert droit.last_code_statut == "0000000002"
        assert droit.declared_at is not None
        db.commit.assert_awaited()

    @pytest.mark.parametrize("years", [1, 3, 6])
    async def test_right_ends_with_the_consent_whatever_its_duration(self, db, years):
        """GIVEN a consent whose holder chose its end
        WHEN a PCE is declared
        THEN the right and its consumption perimeter end that very day."""
        client = AsyncMock()
        client.demander_droit_acces.return_value = DemandeDroitAccesResult(
            code_statut_traitement="0000000002",
            id_droit_acces="0b6c2c9e-0000-4000-8000-000000000002",
            etat_droit_acces="A valider",
        )
        consentement = _consentement(
            date_debut=date.today(),
            date_fin=date.today() + timedelta(days=365 * years),
        )

        await _declare(db, client, _pdl(), consentement)

        demande = client.demander_droit_acces.await_args.args[1]
        assert demande.date_fin_droit_acces == consentement.date_fin
        assert demande.perim_donnees_conso_fin == consentement.date_fin
        assert _added_droit(db).date_fin == consentement.date_fin

    async def test_pce_added_during_validity_ends_with_the_consent(self, db):
        """GIVEN a three-year consent granted a year ago
        WHEN a PCE is added to the OP and declared today
        THEN its right starts today and ends with the consent, not later."""
        client = AsyncMock()
        client.demander_droit_acces.return_value = DemandeDroitAccesResult(
            code_statut_traitement="0000000002",
            id_droit_acces="0b6c2c9e-0000-4000-8000-000000000003",
            etat_droit_acces="A valider",
        )
        consentement = _consentement(
            date_debut=date.today() - timedelta(days=365),
            date_fin=date.today() + timedelta(days=2 * 365),
        )

        await _declare(db, client, _pdl(identifier="21360000000217"), consentement)

        demande = client.demander_droit_acces.await_args.args[1]
        assert demande.date_debut_droit_acces == date.today()
        assert demande.date_fin_droit_acces == consentement.date_fin
        droit = _added_droit(db)
        assert droit.date_debut == date.today()
        assert droit.date_fin == consentement.date_fin

    @pytest.mark.parametrize(
        "error",
        [
            GrdfDroitAccesConflictError(
                code="1000000003", message="Un droit d'accès existe déjà."
            ),
            GrdfPceNotFoundError(PCE, code="1000000006", message="PCE inconnu"),
        ],
    )
    async def test_definitive_refusal_is_stored_without_raising(self, db, error):
        """A 409 (already existing / revoked) or an unknown PCE is stored with
        GRDF's code and message, without state and without retry."""
        client = AsyncMock()
        client.demander_droit_acces.side_effect = error

        result = await _declare(db, client, _pdl(), _consentement())

        assert result["status"] == "failed_refused"
        droit = _added_droit(db)
        assert droit.etat is None
        assert droit.last_code_statut == error.code
        assert droit.last_message == error.detail
        db.commit.assert_awaited_once()

    async def test_transient_error_propagates_for_retry(self, db):
        client = AsyncMock()
        client.demander_droit_acces.side_effect = GrdfApiError(
            "503", upstream_status=503
        )

        with pytest.raises(GrdfApiError):
            await _declare(db, client, _pdl(), _consentement())

        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()

    async def test_missing_postal_code_is_stored_without_call(self, db):
        client = AsyncMock()

        result = await _declare(db, client, _pdl(), _consentement(), code_postal=None)

        assert result == {"status": "failed_no_code_postal"}
        client.demander_droit_acces.assert_not_awaited()
        droit = _added_droit(db)
        assert droit.etat is None
        assert droit.last_message == service.MESSAGE_CODE_POSTAL_INTROUVABLE

    @pytest.mark.parametrize(
        ("pdl", "consentement", "live", "status"),
        [
            (
                _pdl(PDLClassEnum.electricite.value),
                _consentement(),
                None,
                "skipped_not_grdf_pce",
            ),
            # GRDF readings are kWh: a PCE counted in m3 is never collected.
            (_pdl(unit="m3"), _consentement(), None, "skipped_unit_not_kwh"),
            (
                _pdl(identifier="GAZ-LOCAL-01"),
                _consentement(),
                None,
                "skipped_not_grdf_pce",
            ),
            (_pdl(), None, None, "skipped_no_consent"),
            (
                _pdl(),
                _consentement(titulaire_raison_sociale=None),
                None,
                "skipped_no_titulaire",
            ),
            (
                _pdl(),
                _consentement(date_fin=date.today()),
                None,
                "skipped_consent_expired",
            ),
            (
                _pdl(),
                _CONSENTEMENT_ACTIF,
                SimpleNamespace(
                    consentement_id=_CONSENTEMENT_ACTIF.id, id_droit_acces="id-1"
                ),
                "skipped_already_declared",
            ),
            # Live right of a previous consent whose revocation has not run.
            (
                _pdl(),
                _CONSENTEMENT_ACTIF,
                SimpleNamespace(consentement_id=uuid.uuid4(), id_droit_acces="id-1"),
                "skipped_other_consent",
            ),
        ],
    )
    async def test_preconditions_are_silent_noops(
        self, db, pdl, consentement, live, status
    ):
        client = AsyncMock()

        result = await _declare(db, client, pdl, consentement, live=live)

        assert result == {"status": status}
        client.demander_droit_acces.assert_not_awaited()
        db.add.assert_not_called()

    async def test_unknown_pdl_is_a_noop(self, db):
        db.get.return_value = None
        result = await service.declarer_droit_pdl(db, AsyncMock(), uuid.uuid4())
        assert result == {"status": "skipped_pdl_not_found"}


class TestRevoquerDroitsConsentement:
    @staticmethod
    def _droits_result(droits):
        result = MagicMock()
        result.scalars.return_value.all.return_value = droits
        return result

    @staticmethod
    async def _revoke(db, client, revoque, *, actif=None):
        """Run the revocation of ``revoque`` while the OP's active GRDF
        consent is ``actif``; returns the result and the defer mock."""
        db.get.return_value = revoque
        with (
            patch(
                f"{SERVICE}.get_active_grdf_consentement",
                AsyncMock(return_value=actif),
            ),
            patch(
                f"{SERVICE}.defer_declarer_droit_pdl", AsyncMock(return_value=True)
            ) as defer_mock,
        ):
            result = await service.revoquer_droits_consentement(db, client, revoque.id)
        return result, defer_mock

    @staticmethod
    def _client_ok():
        client = AsyncMock()
        client.revoquer_droit_acces.return_value = StatutTraitement(
            code_statut_traitement="0000000000", message_retour_traitement="OK"
        )
        return client

    async def test_live_rights_become_revoquee(self, db):
        droit = GrdfDroitAcces(
            id_droit_acces="id-1", etat=GrdfDroitAccesEtatEnum.active.value
        )
        db.execute.return_value = self._droits_result([droit])
        client = self._client_ok()

        result, defer_mock = await self._revoke(
            db, client, _consentement(status="revoked")
        )

        assert result["revoked"] == 1
        assert result["redeclared"] == 0
        defer_mock.assert_not_awaited()
        client.revoquer_droit_acces.assert_awaited_once_with("id-1")
        assert droit.etat == GrdfDroitAccesEtatEnum.revoquee.value
        assert droit.source_revocation == service.SOURCE_REVOCATION_TIERS

    async def test_right_unknown_at_grdf_is_closed_and_redeclared(self, db):
        """A right GRDF no longer knows is never listed by the daily sync:
        it is closed locally, else it would block every new declaration of
        the PDL (``skipped_other_consent``)."""
        droit = GrdfDroitAcces(
            pdl_id=uuid.uuid4(),
            id_droit_acces="id-2",
            etat=GrdfDroitAccesEtatEnum.a_valider.value,
        )
        db.execute.return_value = self._droits_result([droit])
        client = AsyncMock()
        client.revoquer_droit_acces.side_effect = GrdfDroitAccesNotFoundError(
            "id-2", code="1000000001", message="Aucun droit d'accès trouvé."
        )

        result, defer_mock = await self._revoke(
            db, client, _consentement(status="revoked"), actif=_consentement()
        )

        assert result["not_found"] == 1
        assert result["revoked"] == 0
        assert result["redeclared"] == 1
        assert droit.etat == GrdfDroitAccesEtatEnum.obsolete.value
        assert droit.source_obsolescence == service.SOURCE_OBSOLESCENCE_INCONNU_GRDF
        assert droit.source_revocation is None
        assert droit.last_code_statut == "1000000001"
        assert droit.last_message == "Aucun droit d'accès trouvé."
        defer_mock.assert_awaited_once()
        assert defer_mock.await_args.args[0] == droit.pdl_id

    async def test_unknown_and_revoked_rights_share_the_redeclaration_spacing(self, db):
        droits = [
            GrdfDroitAcces(
                pdl_id=uuid.uuid4(),
                id_droit_acces=f"id-{index}",
                etat=GrdfDroitAccesEtatEnum.active.value,
            )
            for index in range(2)
        ]
        db.execute.return_value = self._droits_result(droits)
        client = AsyncMock()
        client.revoquer_droit_acces.side_effect = [
            GrdfDroitAccesNotFoundError(
                "id-0", code="1000000001", message="Aucun droit d'accès trouvé."
            ),
            StatutTraitement(
                code_statut_traitement="0000000000", message_retour_traitement="OK"
            ),
        ]

        with patch(f"{SERVICE}.get_grdf_adict_settings") as settings:
            settings.return_value.sync_defer_spacing_seconds = 2
            result, defer_mock = await self._revoke(
                db, client, _consentement(status="revoked"), actif=_consentement()
            )

        assert (result["not_found"], result["revoked"], result["redeclared"]) == (
            1,
            1,
            2,
        )
        assert [droit.etat for droit in droits] == [
            GrdfDroitAccesEtatEnum.obsolete.value,
            GrdfDroitAccesEtatEnum.revoquee.value,
        ]
        assert [
            call.kwargs["schedule_in_seconds"] for call in defer_mock.await_args_list
        ] == [0, 2]

    async def test_closed_rights_are_redeclared_under_a_new_consent(self, db):
        """Consent revoked then granted again: the declarations of the new
        consent may have skipped the PDLs still holding a live right, so each
        one is deferred again once its right is closed."""
        droits = [
            GrdfDroitAcces(
                pdl_id=uuid.uuid4(),
                id_droit_acces=f"id-{index}",
                etat=GrdfDroitAccesEtatEnum.active.value,
            )
            for index in range(2)
        ]
        db.execute.return_value = self._droits_result(droits)

        with patch(f"{SERVICE}.get_grdf_adict_settings") as settings:
            settings.return_value.sync_defer_spacing_seconds = 2
            result, defer_mock = await self._revoke(
                db,
                self._client_ok(),
                _consentement(status="revoked"),
                actif=_consentement(),
            )

        assert result["revoked"] == 2
        assert result["redeclared"] == 2
        assert [call.args[0] for call in defer_mock.await_args_list] == [
            droit.pdl_id for droit in droits
        ]
        assert [
            call.kwargs["schedule_in_seconds"] for call in defer_mock.await_args_list
        ] == [0, 2]

    async def test_no_redeclaration_when_the_active_consent_is_the_revoked_one(
        self, db
    ):
        """Defensive: the consent being revoked is never declared again."""
        droit = GrdfDroitAcces(
            pdl_id=uuid.uuid4(),
            id_droit_acces="id-1",
            etat=GrdfDroitAccesEtatEnum.active.value,
        )
        db.execute.return_value = self._droits_result([droit])
        consentement = _consentement()

        result, defer_mock = await self._revoke(
            db, self._client_ok(), consentement, actif=consentement
        )

        assert result["redeclared"] == 0
        defer_mock.assert_not_awaited()


class TestSyncDroitsAcces:
    @staticmethod
    def _grdf(etat: str, **extra) -> DroitAcces:
        return DroitAcces(
            id_droit_acces="id-1", id_pce=PCE, etat_droit_acces=etat, **extra
        )

    @staticmethod
    def _rows_result(rows):
        result = MagicMock()
        result.scalars.return_value.all.return_value = rows
        return result

    async def _sync(
        self,
        db,
        droit,
        grdf,
        defer_ct=None,
        defer_conso=None,
        defer_preuves=None,
        echus=(),
        rattraper=None,
    ):
        """Sync ``droit`` against GRDF's ``grdf``; ``echus`` are the ended
        live rights the sync closes itself (its second query)."""
        db.execute.side_effect = [
            self._rows_result([droit] if droit is not None else []),
            self._rows_result(list(echus)),
        ]
        client = AsyncMock()
        client.lister_droits_acces.return_value = [grdf]
        with (
            patch(
                f"{SERVICE}.rattraper_declarations",
                rattraper or AsyncMock(return_value=0),
            ),
            patch(
                f"{SERVICE}.defer_preuves_check",
                defer_preuves or AsyncMock(return_value=True),
            ),
            patch(
                f"{SERVICE}.defer_sync_ct_pdl",
                defer_ct or AsyncMock(return_value=True),
            ),
            patch(
                "app.services.grdf_sync.defer_pdl_backfill",
                defer_conso or AsyncMock(return_value=True),
            ),
        ):
            return await service.sync_droits_acces(db, client)

    async def test_activation_defers_the_consumption_backfill_after_the_ct(self, db):
        """A right turning Active gets its consumption history collected,
        scheduled after the technical data sync that sets the frequency."""
        pdl_id = uuid.uuid4()
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="a_valider", pdl_id=pdl_id)
        defer_conso = AsyncMock(return_value=True)

        result = await self._sync(
            db, droit, self._grdf("Active"), defer_conso=defer_conso
        )

        defer_conso.assert_awaited_once()
        assert defer_conso.await_args.args == (pdl_id,)
        assert defer_conso.await_args.kwargs["schedule_in_seconds"] > 0
        assert result["conso_deferred"] == 1

    async def test_already_active_right_defers_no_consumption_backfill(self, db):
        droit = GrdfDroitAcces(
            id_droit_acces="id-1", etat="active", pdl_id=uuid.uuid4()
        )
        defer_conso = AsyncMock(return_value=True)

        result = await self._sync(
            db, droit, self._grdf("Active"), defer_conso=defer_conso
        )

        defer_conso.assert_not_awaited()
        assert result["conso_deferred"] == 0

    async def test_activation_defers_the_first_ct_sync(self, db):
        """A right turning Active gets its technical and contractual data
        synced without waiting for the monthly sweep."""
        pdl_id = uuid.uuid4()
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="a_valider", pdl_id=pdl_id)
        defer_ct = AsyncMock(return_value=True)

        result = await self._sync(db, droit, self._grdf("Active"), defer_ct)

        defer_ct.assert_awaited_once_with(pdl_id, schedule_in_seconds=0)
        assert result["ct_deferred"] == 1

    async def test_already_active_right_defers_no_ct_sync(self, db):
        droit = GrdfDroitAcces(
            id_droit_acces="id-1", etat="active", pdl_id=uuid.uuid4()
        )
        defer_ct = AsyncMock(return_value=True)

        result = await self._sync(db, droit, self._grdf("Active"), defer_ct)

        defer_ct.assert_not_awaited()
        assert result["ct_deferred"] == 0

    async def test_tacit_activation(self, db):
        """A valider -> Active without any holder action (legal entity)."""
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="a_valider")

        result = await self._sync(db, droit, self._grdf("Active"))

        assert result["transitions"] == 1
        assert droit.etat == "active"
        assert droit.synced_at is not None
        db.commit.assert_awaited_once()

    async def test_holder_refusal_is_revoquee_with_source(self, db):
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="a_valider")

        await self._sync(
            db, droit, self._grdf("Révoquée", source_revocation="Titulaire")
        )

        assert droit.etat == "revoquee"
        assert droit.source_revocation == "Titulaire"

    async def test_pending_proof_is_detected(self, db):
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="active")

        result = await self._sync(
            db,
            droit,
            self._grdf(
                "Active",
                statut_controle_preuve="Preuve en attente",
                date_limite_transmission_preuve=date(2026, 12, 10),
            ),
        )

        assert result["transitions"] == 0
        assert result["preuves_en_attente"] == 1
        assert droit.statut_controle_preuve == "en_attente"
        assert droit.date_limite_transmission_preuve == date(2026, 12, 10)

    async def test_unknown_state_keeps_the_stored_one(self, db):
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="active")

        await self._sync(db, droit, self._grdf("Etat inédit"))

        assert droit.etat == "active"

    async def test_empty_grdf_list_touches_nothing(self, db):
        """Only the ended rights GRDF no longer lists are looked for."""
        db.execute.return_value = self._rows_result([])
        client = AsyncMock()
        client.lister_droits_acces.return_value = []

        with (
            patch(f"{SERVICE}.rattraper_declarations", AsyncMock(return_value=0)),
            patch(f"{SERVICE}.defer_preuves_check", AsyncMock(return_value=True)),
        ):
            result = await service.sync_droits_acces(db, client)

        assert result["matched"] == 0
        assert result["echus_absents"] == 0
        db.execute.assert_awaited_once()

    async def test_every_run_defers_the_proofs_check(self, db):
        """Daily task or admin run, control opened or not: the deadline alert
        of a proof still not sent depends on the date."""
        droit = GrdfDroitAcces(id_droit_acces="id-1", etat="active")
        defer_preuves = AsyncMock(return_value=True)

        result = await self._sync(
            db, droit, self._grdf("Active"), defer_preuves=defer_preuves
        )

        defer_preuves.assert_awaited_once_with()
        assert result["preuves_check_deferred"] is True

    async def test_closed_right_is_not_revived_by_a_live_grdf_state(self, db):
        """GRDF (or the mock, whose ids are per PCE) lists as Active an id
        IPPER already closed: the row stays closed, the PDL may hold a new
        live right and the unique index allows only one."""
        droit = GrdfDroitAcces(
            id_droit_acces="id-1", etat="obsolete", date_fin=date(2026, 1, 1)
        )

        result = await self._sync(
            db,
            droit,
            self._grdf(
                "Active",
                date_fin_droit_acces=date(2028, 1, 1),
                statut_controle_preuve="Preuve en attente",
            ),
        )

        assert droit.etat == "obsolete"
        assert droit.date_fin == date(2026, 1, 1)
        assert droit.statut_controle_preuve is None
        assert droit.synced_at is None
        assert result["preuves_en_attente"] == 0
        assert result["transitions"] == 0
        assert result["ct_deferred"] == 0

    @staticmethod
    def _echu(id_droit_acces: str, jours: int) -> GrdfDroitAcces:
        """A live right whose end date passed ``jours`` days ago."""
        return GrdfDroitAcces(
            id_droit_acces=id_droit_acces,
            etat="active",
            pdl_id=uuid.uuid4(),
            consentement_id=uuid.uuid4(),
            date_fin=date.today() - timedelta(days=jours),
        )

    async def test_ended_right_absent_from_grdf_is_closed(self, db):
        """GRDF no longer lists the right of an expired consent (or the mock
        registry was emptied by a restart): the sync closes it itself, an
        expired consent cannot be revoked."""
        echu = self._echu("id-echu", 1)

        result = await self._sync(db, None, self._grdf("Active"), echus=[echu])

        assert echu.etat == "obsolete"
        assert echu.source_obsolescence == service.SOURCE_OBSOLESCENCE_ECHU_ABSENT_GRDF
        assert echu.synced_at is not None
        assert result["echus_absents"] == 1
        assert result["echus_encore_listes"] == 0
        assert result["transitions"] == 0

    async def test_ended_right_still_listed_as_live_is_closed_after_the_grace(self, db):
        """GRDF keeps listing as live a right over for longer than the grace
        period: the row does not stay live for ever."""
        echu = self._echu("id-1", GRDF_DROIT_ECHU_GRACE_DAYS + 1)

        result = await self._sync(db, echu, self._grdf("Active"), echus=[echu])

        assert echu.etat == "obsolete"
        assert echu.source_obsolescence == service.SOURCE_OBSOLESCENCE_ECHU_LISTE_GRDF
        assert result["echus_absents"] == 0
        assert result["echus_encore_listes"] == 1

    async def test_ended_rights_query_spares_the_listed_rights_within_the_grace(
        self, db
    ):
        """Only live rights already over, with a GRDF id: at once when GRDF
        does not list them, after the grace period otherwise."""
        await self._sync(db, None, self._grdf("Active"))

        sql = str(
            db.execute.await_args_list[1]
            .args[0]
            .compile(compile_kwargs={"literal_binds": True})
        )
        limite = date.today() - timedelta(days=GRDF_DROIT_ECHU_GRACE_DAYS)
        assert "id_droit_acces IS NOT NULL" in sql
        assert f"date_fin < '{date.today()}'" in sql
        assert f"date_fin < '{limite}'" in sql
        assert "NOT IN ('id-1')" in sql
        for etat in ("a_valider", "active", "a_reverifier"):
            assert f"'{etat}'" in sql

    async def test_missing_declarations_are_caught_up_once_the_states_are_saved(
        self, db
    ):
        """The catch-up reads the rights the sync has just closed."""

        async def rattraper(session):
            session.commit.assert_awaited_once()
            return 3

        result = await self._sync(
            db,
            None,
            self._grdf("Active"),
            rattraper=AsyncMock(side_effect=rattraper),
        )

        assert result["redeclared"] == 3


class TestDeferHelpers:
    @staticmethod
    def _task(side_effect=None):
        configured = MagicMock()
        configured.defer_async = AsyncMock(side_effect=side_effect)
        task = MagicMock()
        task.configure.return_value = configured
        return task, configured

    @pytest.mark.parametrize(
        ("helper", "task_name", "arg", "lock_prefix"),
        [
            (
                "defer_declarer_droits_op",
                "grdf_declarer_droits_op",
                "219400801",
                "grdf-declare-op-",
            ),
            (
                "defer_declarer_droit_pdl",
                "grdf_declarer_droit_pdl",
                uuid.uuid4(),
                "grdf-declare-pdl-",
            ),
            (
                "defer_revoquer_droits_consentement",
                "grdf_revoquer_droits_consentement",
                uuid.uuid4(),
                "grdf-revoke-consentement-",
            ),
        ],
    )
    async def test_defers_with_queueing_lock(self, helper, task_name, arg, lock_prefix):
        task, configured = self._task()
        with patch(f"app.worker.tasks.grdf_droit_acces.{task_name}", task):
            assert await getattr(service, helper)(arg) is True
        assert task.configure.call_args.kwargs["queueing_lock"] == f"{lock_prefix}{arg}"
        configured.defer_async.assert_awaited_once()

    @pytest.mark.parametrize("error", [AlreadyEnqueued("dup"), RuntimeError("db down")])
    async def test_never_raises(self, error):
        task, _ = self._task(side_effect=error)
        with patch("app.worker.tasks.grdf_droit_acces.grdf_declarer_droits_op", task):
            assert await service.defer_declarer_droits_op("219400801") is False

    async def test_kill_switch_defers_nothing(self):
        task, configured = self._task()
        with (
            patch("app.worker.tasks.grdf_droit_acces.grdf_declarer_droits_op", task),
            patch(
                f"{SERVICE}.get_grdf_adict_settings",
                return_value=SimpleNamespace(sync_enabled=False),
            ),
        ):
            assert await service.defer_declarer_droits_op("219400801") is False
        configured.defer_async.assert_not_awaited()
