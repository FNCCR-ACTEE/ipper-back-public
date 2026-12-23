"""Unit tests for the consentement_collecte service."""

from datetime import UTC, date, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.status import HTTP_422_UNPROCESSABLE_CONTENT

from app.constants.audit import ENTITY_CONSENTEMENT_COLLECTE
from app.constants.grdf import GRDF_ADICT_HISTORY_YEARS_INFORMATIVES
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.enums.type_op import TypeOpEnum
from app.exceptions.consentement import (
    ConsentementCollecteAlreadyActiveError,
    ConsentementCollecteAlreadyRevokedError,
    ConsentementCollecteExpiredError,
    ConsentementCollecteNotFoundError,
    ConsentementRevokeRequesterNotFoundError,
    ConsentementTitulaireRequiredError,
)
from app.exceptions.user import UserNotFoundError
from app.models.consentement_collecte import ConsentementCollecte
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.schemas.consentement import ConsentementTitulaireCreate
from app.schemas.session import RequestMetadata
from app.services.consentement import (
    create_consentement,
    get_active_consentement_by_op_id,
    get_consentement_by_id,
    list_consentements,
    revoke_consentement,
)
from app.utils.date import add_years


OP_ID = "219400801"
#: End of validity picked by the holder: three years, well over the former
#: one-year default.
DATE_FIN = add_years(date.today(), 3)


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


def _make_consent(
    provider: ConsentementProviderEnum = ConsentementProviderEnum.enedis,
    **overrides,
) -> ConsentementCollecte:
    base = ConsentementCollecte(
        op_id=OP_ID,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
        granted_by_id=uuid4(),
    )
    base.id = overrides.pop("id", uuid4())
    base.granted_at = overrides.pop("granted_at", datetime.now(UTC))
    base.created_at = overrides.pop("created_at", datetime.now(UTC))
    base.updated_at = overrides.pop("updated_at", datetime.now(UTC))
    for key, value in overrides.items():
        setattr(base, key, value)
    return base


TITULAIRE = ConsentementTitulaireCreate(
    raison_sociale="Mairie de Test",
    courriel="energie@mairie.fr",
    telephone="0612345678",
    date_fin=DATE_FIN,
    texte_consentement_version="grdf-v1",
)


def _titulaire_for(
    provider: ConsentementProviderEnum,
) -> ConsentementTitulaireCreate | None:
    """The holder block is required for GRDF only."""
    return TITULAIRE if provider == ConsentementProviderEnum.grdf else None


SIGNER_ID = uuid4()
PDL_ID = uuid4()


@pytest.fixture(autouse=True)
def proof_sources(mocker):
    """What the frozen proof of a GRDF consent reads: the signer, the name
    of the OP and its gas meters with their postal code. Tests needing
    another user or OP name patch them again."""
    signer = User(
        id=SIGNER_ID,
        nom="Martin",
        prenom="Alice",
        email="alice.martin@mairie.fr",
    )
    mocker.patch("app.services.consentement.get_user_by_id", return_value=signer)
    mocker.patch(
        "app.services.consentement.get_op_name_by_id", return_value="Mairie de Test"
    )
    mocker.patch(
        "app.services.consentement.list_grdf_pces",
        return_value=[(PDL_ID, "21360000000100")],
    )
    mocker.patch(
        "app.services.consentement.resolve_codes_postaux",
        return_value={PDL_ID: "94300"},
    )


def _titulaire_audit(provider: ConsentementProviderEnum) -> dict:
    if provider != ConsentementProviderEnum.grdf:
        return {}
    return {
        "titulaire_raison_sociale": "Mairie de Test",
        "titulaire_courriel": "energie@mairie.fr",
        "titulaire_telephone": "0612345678",
        "date_debut": date.today().isoformat(),
        "date_fin": DATE_FIN.isoformat(),
        "texte_consentement_version": "grdf-v1",
    }


def _scalar_result(value):
    """Build a mock for `(await db.execute(...)).scalar_one_or_none()`."""
    exec_result = MagicMock()
    exec_result.scalar_one_or_none.return_value = value
    return exec_result


def _scalars_result(values):
    """Build a mock for `(await db.execute(...)).scalars().all()`."""
    exec_result = MagicMock()
    exec_result.scalars.return_value.all.return_value = values
    return exec_result


@pytest.fixture(params=list(ConsentementProviderEnum))
def provider(request) -> ConsentementProviderEnum:
    """Run consent service tests against both Enedis and GRDF."""
    return request.param


class TestCreateConsentement:
    @pytest.mark.asyncio
    async def test_create_success_when_no_active_exists(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN no active consent exists for the (OP, provider) pair
        mock_db.execute.return_value = _scalar_result(None)

        async def _refresh(obj):
            obj.id = obj.id or uuid4()
            obj.granted_at = datetime.now(UTC)
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = _refresh

        granted_by_id = uuid4()

        # WHEN a consent is granted
        response = await create_consentement(
            db=mock_db,
            op_id=OP_ID,
            granted_by_id=granted_by_id,
            provider=provider,
            titulaire=_titulaire_for(provider),
        )

        # THEN a row is added with the correct provider and status
        mock_db.add.assert_called_once()
        mock_db.commit.assert_awaited_once()
        assert response.op_id == OP_ID
        assert response.provider == provider
        assert response.status == ConsentementCollecteStatutEnum.active
        assert response.granted_by_id == granted_by_id

    @pytest.mark.asyncio
    async def test_create_rejects_when_active_exists(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN an active consent already exists for the (OP, provider) pair
        existing = _make_consent(provider=provider)
        mock_db.execute.return_value = _scalar_result(existing)

        # WHEN/THEN creating another active consent raises
        with pytest.raises(ConsentementCollecteAlreadyActiveError):
            await create_consentement(
                db=mock_db,
                op_id=OP_ID,
                granted_by_id=uuid4(),
                provider=provider,
                titulaire=_titulaire_for(provider),
            )

        mock_db.add.assert_not_called()
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_grdf_without_titulaire_is_rejected(self, mock_db):
        # GIVEN a GRDF grant without the holder block
        # WHEN/THEN it is rejected before any DB access
        with pytest.raises(ConsentementTitulaireRequiredError) as exc_info:
            await create_consentement(
                db=mock_db,
                op_id=OP_ID,
                granted_by_id=uuid4(),
                provider=ConsentementProviderEnum.grdf,
            )
        assert exc_info.value.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        mock_db.execute.assert_not_awaited()
        mock_db.add.assert_not_called()

    @pytest.mark.asyncio
    async def test_grdf_freezes_the_proof_of_the_grant(self, mocker, mock_db):
        # GIVEN no active GRDF consent, an OP with one gas meter and a
        # request coming from a browser
        mock_db.execute.return_value = _scalar_result(None)

        async def _refresh(obj):
            obj.id = obj.id or uuid4()
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = _refresh
        mocker.patch("app.services.consentement.log_create_audit")
        metadata = RequestMetadata(
            ip="203.0.113.7",
            user_agent="Mozilla/5.0 Test",
            browser="Firefox 1",
            os="Linux",
            device="PC",
        )

        # WHEN a GRDF consent is granted
        response = await create_consentement(
            db=mock_db,
            op_id=OP_ID,
            granted_by_id=SIGNER_ID,
            provider=ConsentementProviderEnum.grdf,
            titulaire=TITULAIRE,
            metadata=metadata,
        )

        # THEN the row carries a snapshot copying what the signer saw,
        # ticked and filled, and nothing GRDF does not ask for
        row = mock_db.add.call_args.args[0]
        today = date.today()
        assert row.preuve == {
            "provider": "grdf",
            "op": {"id": OP_ID, "nom": "Mairie de Test"},
            "texte_consentement_version": "grdf-v1",
            "champs": {
                "data_collection_accepted": True,
                "privacy_notice_acknowledged": True,
            },
            "titulaire": {
                "raison_sociale": "Mairie de Test",
                "courriel": "energie@mairie.fr",
                "telephone": "0612345678",
            },
            "date_debut": today.isoformat(),
            "date_fin": DATE_FIN.isoformat(),
            "perimetre": {
                "perim_donnees_conso_debut": add_years(
                    today, -GRDF_ADICT_HISTORY_YEARS_INFORMATIVES
                ).isoformat(),
                "perim_donnees_conso_fin": DATE_FIN.isoformat(),
                "perim_donnees_contractuelles": True,
                "perim_donnees_techniques": True,
                "perim_donnees_informatives": True,
                "perim_donnees_publiees": True,
            },
            "pce": [{"pce": "21360000000100", "code_postal": "94300"}],
            "signataire": {
                "nom": "Martin",
                "prenom": "Alice",
                "email": "alice.martin@mairie.fr",
            },
            "accepte_le": row.granted_at.isoformat(),
            "ip": "203.0.113.7",
            "user_agent": "Mozilla/5.0 Test",
        }
        # AND the proof never leaves through the API response
        assert "preuve" not in response.model_dump()

    @pytest.mark.asyncio
    async def test_grdf_persists_titulaire_and_proof_trace(self, mocker, mock_db):
        # GIVEN no active GRDF consent and a request coming from a browser
        mock_db.execute.return_value = _scalar_result(None)

        async def _refresh(obj):
            obj.id = obj.id or uuid4()
            obj.granted_at = datetime.now(UTC)
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = _refresh
        mocker.patch("app.services.consentement.get_op_name_by_id", return_value=None)
        mocker.patch("app.services.consentement.log_create_audit")
        metadata = RequestMetadata(
            ip="203.0.113.7",
            user_agent="Mozilla/5.0 Test",
            browser="Firefox 1",
            os="Linux",
            device="PC",
        )

        # WHEN a GRDF consent is granted with the holder block
        response = await create_consentement(
            db=mock_db,
            op_id=OP_ID,
            granted_by_id=uuid4(),
            provider=ConsentementProviderEnum.grdf,
            titulaire=TITULAIRE,
            metadata=metadata,
        )

        # THEN the holder, the period and the proof trace are stored
        row = mock_db.add.call_args.args[0]
        assert row.titulaire_raison_sociale == "Mairie de Test"
        assert row.titulaire_courriel == "energie@mairie.fr"
        assert row.titulaire_telephone == "0612345678"
        # the consent starts the day it is granted and ends when the holder chose
        assert row.date_debut == date.today()
        assert row.date_fin == DATE_FIN
        assert row.texte_consentement_version == "grdf-v1"
        assert row.granted_ip == "203.0.113.7"
        assert row.granted_user_agent == "Mozilla/5.0 Test"
        # AND the response exposes the holder but not the proof trace
        assert response.titulaire_courriel == "energie@mairie.fr"
        assert "granted_ip" not in response.model_dump()

    @pytest.mark.asyncio
    async def test_enedis_without_titulaire_still_accepted(self, mocker, mock_db):
        # GIVEN no active Enedis consent
        mock_db.execute.return_value = _scalar_result(None)

        async def _refresh(obj):
            obj.id = obj.id or uuid4()
            obj.granted_at = datetime.now(UTC)
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = _refresh
        mocker.patch("app.services.consentement.defer_op_verification")

        # WHEN an Enedis consent is granted without holder block
        response = await create_consentement(
            db=mock_db,
            op_id=OP_ID,
            granted_by_id=uuid4(),
            provider=ConsentementProviderEnum.enedis,
        )

        # THEN it is created with empty holder columns and no frozen proof
        assert response.titulaire_raison_sociale is None
        assert response.date_fin is None
        assert mock_db.add.call_args.args[0].preuve is None


class TestConsentementTitulaireCreate:
    def test_date_fin_is_required_without_default(self):
        # GIVEN a holder block without end date
        # WHEN it is validated THEN it is refused: no default duration
        with pytest.raises(ValueError, match="date_fin|dateFin"):
            ConsentementTitulaireCreate(
                raison_sociale="Mairie",
                courriel="a@b.fr",
                texte_consentement_version="grdf-v1",
            )

    @pytest.mark.parametrize("years", [1, 3, 6, 20])
    def test_any_duration_is_accepted(self, years):
        # GRDF sets no maximum duration: the holder chooses
        date_fin = add_years(date.today(), years)
        titulaire = ConsentementTitulaireCreate(
            raison_sociale="Mairie",
            courriel="a@b.fr",
            date_fin=date_fin,
            texte_consentement_version="grdf-v1",
        )
        assert titulaire.date_fin == date_fin

    def test_tomorrow_is_the_earliest_end(self):
        tomorrow = date.today() + timedelta(days=1)
        titulaire = ConsentementTitulaireCreate(
            raison_sociale="Mairie",
            courriel="a@b.fr",
            date_fin=tomorrow,
            texte_consentement_version="grdf-v1",
        )
        assert titulaire.date_fin == tomorrow

    def test_start_date_is_not_an_input(self):
        # The consent starts the day it is granted: the schema has no start
        # date, a value sent by a client is ignored.
        assert "date_debut" not in ConsentementTitulaireCreate.model_fields

    @pytest.mark.parametrize(
        "overrides",
        [
            {"courriel": "pas-un-courriel"},
            {"courriel": "a@b.museum"},
            {"telephone": "0112345678"},
            {"telephone": "061234567"},
            {"date_fin": date.today()},
            {"date_fin": date.today() - timedelta(days=1)},
            {"raison_sociale": "=SOMME(A1)"},
        ],
    )
    def test_rejects_invalid_values(self, overrides):
        values = {
            "raison_sociale": "Mairie",
            "courriel": "a@b.fr",
            "date_fin": DATE_FIN,
            "texte_consentement_version": "grdf-v1",
            **overrides,
        }
        with pytest.raises(ValueError):
            ConsentementTitulaireCreate(**values)


def _make_requester(*op_ids: str | None) -> MagicMock:
    """Build a mock user whose roles carry the given op_ids (None = global)."""
    requester = MagicMock(spec=User)
    requester.roles = [MagicMock(op_id=op_id) for op_id in op_ids]
    return requester


class TestRevokeConsentement:
    @pytest.mark.asyncio
    async def test_revoke_success(
        self, mocker, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN an active consent and a requester belonging to the consent's OP
        active = _make_consent(provider=provider)
        mock_db.execute.return_value = _scalar_result(active)
        mock_db.refresh = AsyncMock()
        mocker.patch(
            "app.services.consentement.get_user_by_id",
            return_value=_make_requester(OP_ID),
        )

        revoker_id = uuid4()
        requested_by_id = uuid4()

        # WHEN the consent is revoked
        response = await revoke_consentement(
            db=mock_db,
            consentement_id=active.id,
            revoked_by_id=revoker_id,
            revoke_requested_by_id=requested_by_id,
        )

        # THEN the row is updated and audit fields are set
        assert active.status == ConsentementCollecteStatutEnum.revoked.value
        assert active.revoked_by_id == revoker_id
        assert active.revoke_requested_by_id == requested_by_id
        assert active.revoked_at is not None
        mock_db.commit.assert_awaited_once()
        assert response.status == ConsentementCollecteStatutEnum.revoked
        assert response.revoke_requested_by_id == requested_by_id

    @pytest.mark.asyncio
    async def test_revoke_404_when_not_found(self, mock_db):
        # GIVEN no consent matches the id
        mock_db.execute.return_value = _scalar_result(None)

        # WHEN/THEN revoke raises a not-found error
        with pytest.raises(ConsentementCollecteNotFoundError):
            await revoke_consentement(
                db=mock_db,
                consentement_id=uuid4(),
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoke_422_when_requester_unknown(self, mocker, mock_db):
        # GIVEN an active consent but a revoke_requested_by_id that is not a
        # known user
        active = _make_consent()
        mock_db.execute.return_value = _scalar_result(active)
        mocker.patch(
            "app.services.consentement.get_user_by_id",
            side_effect=UserNotFoundError(
                message="unknown user",
                status_code=HTTP_422_UNPROCESSABLE_CONTENT,
            ),
        )

        # WHEN/THEN revoking with an unknown requester raises a domain error
        # (mapped to 422) before committing
        with pytest.raises(ConsentementRevokeRequesterNotFoundError) as exc_info:
            await revoke_consentement(
                db=mock_db,
                consentement_id=active.id,
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        assert exc_info.value.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoke_422_when_requester_not_in_op(self, mocker, mock_db):
        # GIVEN an active consent and an existing requester whose roles are on
        # another OP plus a global one (op_id None) — neither counts as
        # membership of the consent's OP
        active = _make_consent()
        mock_db.execute.return_value = _scalar_result(active)
        mocker.patch(
            "app.services.consentement.get_user_by_id",
            return_value=_make_requester("999999999", None),
        )

        # WHEN/THEN revoking raises the same 422 as an unknown requester
        # (anti-enumeration) before committing
        with pytest.raises(ConsentementRevokeRequesterNotFoundError) as exc_info:
            await revoke_consentement(
                db=mock_db,
                consentement_id=active.id,
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        assert exc_info.value.status_code == HTTP_422_UNPROCESSABLE_CONTENT
        assert active.status == ConsentementCollecteStatutEnum.active.value
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoke_409_when_already_revoked(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN a consent already revoked
        already_revoked = _make_consent(
            provider=provider, status=ConsentementCollecteStatutEnum.revoked.value
        )
        mock_db.execute.return_value = _scalar_result(already_revoked)

        # WHEN/THEN revoking again raises
        with pytest.raises(ConsentementCollecteAlreadyRevokedError):
            await revoke_consentement(
                db=mock_db,
                consentement_id=already_revoked.id,
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        mock_db.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoke_409_when_expired(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN a consent that reached the end chosen by its holder
        expired = _make_consent(
            provider=provider, status=ConsentementCollecteStatutEnum.expired.value
        )
        mock_db.execute.return_value = _scalar_result(expired)

        # WHEN/THEN revoking it raises: there is nothing left to revoke
        with pytest.raises(ConsentementCollecteExpiredError):
            await revoke_consentement(
                db=mock_db,
                consentement_id=expired.id,
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        assert expired.status == ConsentementCollecteStatutEnum.expired.value
        mock_db.commit.assert_not_awaited()


class TestConsentementAudit:
    """Audit-activity logging on consent grant/revoke (IS-1452)."""

    @pytest.mark.asyncio
    async def test_grant_logs_create_audit(
        self, mocker, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN no active consent exists for the (OP, provider) pair
        mock_db.execute.return_value = _scalar_result(None)

        async def _refresh(obj):
            obj.id = obj.id or uuid4()
            obj.granted_at = datetime.now(UTC)
            obj.created_at = datetime.now(UTC)
            obj.updated_at = datetime.now(UTC)

        mock_db.refresh.side_effect = _refresh
        mocker.patch(
            "app.services.consentement.get_op_name_by_id",
            return_value="Mairie de Test",
        )
        mock_log_create = mocker.patch("app.services.consentement.log_create_audit")

        granted_by_id = uuid4()

        # WHEN a consent is granted
        response = await create_consentement(
            db=mock_db,
            op_id=OP_ID,
            granted_by_id=granted_by_id,
            provider=provider,
            titulaire=_titulaire_for(provider),
        )

        # THEN a CREATE activity is logged with denormalized context
        mock_log_create.assert_awaited_once_with(
            entity_type=ENTITY_CONSENTEMENT_COLLECTE,
            entity_id=response.id,
            entity_name=f"{provider.label} — Mairie de Test",
            new_values={
                "provider": provider.value,
                "status": ConsentementCollecteStatutEnum.active.value,
                "granted_by_id": str(granted_by_id),
                **_titulaire_audit(provider),
            },
            op_id=OP_ID,
            op_name="Mairie de Test",
        )

    @pytest.mark.asyncio
    async def test_grant_rejected_as_duplicate_logs_nothing(
        self, mocker, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN an active consent already exists (re-consent attempt)
        mock_db.execute.return_value = _scalar_result(_make_consent(provider=provider))
        mock_log_create = mocker.patch("app.services.consentement.log_create_audit")

        # WHEN/THEN the grant is rejected and no audit entry is created
        with pytest.raises(ConsentementCollecteAlreadyActiveError):
            await create_consentement(
                db=mock_db,
                op_id=OP_ID,
                granted_by_id=uuid4(),
                provider=provider,
                titulaire=_titulaire_for(provider),
            )
        mock_log_create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_revoke_logs_update_audit(
        self, mocker, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN an active consent and a requester belonging to the consent's OP
        active = _make_consent(provider=provider)
        mock_db.execute.return_value = _scalar_result(active)
        mock_db.refresh = AsyncMock()
        mocker.patch(
            "app.services.consentement.get_user_by_id",
            return_value=_make_requester(OP_ID),
        )
        mocker.patch(
            "app.services.consentement.get_op_name_by_id",
            return_value="Mairie de Test",
        )
        mock_log_update = mocker.patch("app.services.consentement.log_update_audit")

        revoker_id = uuid4()
        requested_by_id = uuid4()

        # WHEN the consent is revoked
        await revoke_consentement(
            db=mock_db,
            consentement_id=active.id,
            revoked_by_id=revoker_id,
            revoke_requested_by_id=requested_by_id,
        )

        # THEN an UPDATE activity is logged with the status transition
        mock_log_update.assert_awaited_once_with(
            entity_type=ENTITY_CONSENTEMENT_COLLECTE,
            entity_id=active.id,
            entity_name=f"{provider.label} — Mairie de Test",
            old_values={
                "status": ConsentementCollecteStatutEnum.active.value,
                "revoked_by_id": None,
                "revoke_requested_by_id": None,
            },
            new_values={
                "status": ConsentementCollecteStatutEnum.revoked.value,
                "revoked_by_id": str(revoker_id),
                "revoke_requested_by_id": str(requested_by_id),
            },
            op_id=OP_ID,
            op_name="Mairie de Test",
        )

    @pytest.mark.asyncio
    async def test_revoke_already_revoked_logs_nothing(
        self, mocker, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN a consent already revoked
        already_revoked = _make_consent(
            provider=provider, status=ConsentementCollecteStatutEnum.revoked.value
        )
        mock_db.execute.return_value = _scalar_result(already_revoked)
        mock_log_update = mocker.patch("app.services.consentement.log_update_audit")

        # WHEN/THEN revoking again is rejected and no audit entry is created
        with pytest.raises(ConsentementCollecteAlreadyRevokedError):
            await revoke_consentement(
                db=mock_db,
                consentement_id=already_revoked.id,
                revoked_by_id=uuid4(),
                revoke_requested_by_id=uuid4(),
            )
        mock_log_update.assert_not_awaited()


class TestGetters:
    @pytest.mark.asyncio
    async def test_get_by_id_returns_row(self, mock_db):
        consent = _make_consent()
        mock_db.execute.return_value = _scalar_result(consent)

        result = await get_consentement_by_id(mock_db, consent.id)
        assert result is consent

    @pytest.mark.asyncio
    async def test_get_by_id_raises_when_missing(self, mock_db):
        mock_db.execute.return_value = _scalar_result(None)

        with pytest.raises(ConsentementCollecteNotFoundError):
            await get_consentement_by_id(mock_db, uuid4())

    @pytest.mark.asyncio
    async def test_get_active_by_op_id_returns_none_when_empty(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        mock_db.execute.return_value = _scalar_result(None)

        result = await get_active_consentement_by_op_id(
            mock_db, OP_ID, provider=provider
        )
        assert result is None


class TestListConsentements:
    def _embed_relations(
        self,
        consent: ConsentementCollecte,
    ) -> ConsentementCollecte:
        """Attach minimal OP and user attributes so Pydantic can serialize."""
        consent.organisme_public = OrganismePublic(
            id=consent.op_id,
            nom="OP Test",
            type_op=TypeOpEnum.commune,
        )
        granted_by = User(
            id=consent.granted_by_id,
            email="granted@example.com",
        )
        consent.granted_by = granted_by
        consent.revoked_by = None
        consent.revoke_requested_by = None
        return consent

    @pytest.mark.asyncio
    async def test_returns_empty_list(self, mock_db):
        mock_db.execute.return_value = _scalars_result([])

        result = await list_consentements(mock_db)
        assert result == []

    @pytest.mark.asyncio
    async def test_returns_items_with_embedded_relations(self, mock_db):
        older = self._embed_relations(
            _make_consent(
                created_at=datetime.now(UTC) - timedelta(days=2),
            )
        )
        newer = self._embed_relations(
            _make_consent(
                created_at=datetime.now(UTC),
            )
        )
        mock_db.execute.return_value = _scalars_result([older, newer])

        result = await list_consentements(mock_db)

        assert len(result) == 2
        assert result[0].id == older.id
        assert result[1].id == newer.id
        assert result[0].organisme_public.id == OP_ID
        assert result[0].granted_by is not None
        assert result[0].granted_by.email == "granted@example.com"

    @pytest.mark.asyncio
    async def test_applies_op_id_filter(self, mock_db):
        mock_db.execute.return_value = _scalars_result([])

        await list_consentements(mock_db, op_id=OP_ID)

        mock_db.execute.assert_awaited_once()
        stmt = mock_db.execute.await_args.args[0]
        compiled = stmt.compile(compile_kwargs={"literal_binds": True})
        assert f"op_id = '{OP_ID}'" in str(compiled)

    @pytest.mark.asyncio
    async def test_applies_provider_filter(
        self, mock_db, provider: ConsentementProviderEnum
    ):
        # GIVEN any list query
        mock_db.execute.return_value = _scalars_result([])

        # WHEN filtering by provider
        await list_consentements(mock_db, provider=provider)

        # THEN the SQL where-clause filters by provider value
        stmt = mock_db.execute.await_args.args[0]
        compiled = stmt.compile(compile_kwargs={"literal_binds": True})
        assert f"provider = '{provider.value}'" in str(compiled)
