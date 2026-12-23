"""Unit tests for the organisme public creation request service (IS-1786, IS-1810, IS-1811)."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums.demande_creation_op_source import DemandeCreationOpSourceEnum
from app.enums.demande_creation_op_state import DemandeCreationOpStateEnum
from app.enums.demande_creation_op_status import DemandeCreationOpStatusEnum
from app.enums.organisme_public_source import OrganismePublicSourceEnum
from app.enums.type_op import TypeOpEnum
from app.exceptions.demande_creation_op import (
    DemandeCreationOpAlreadyProcessedError,
    DemandeCreationOpDuplicateError,
    DemandeCreationOpNomRequisError,
    DemandeCreationOpSirenIndisponibleError,
)
from app.exceptions.organisme_public import (
    InvalidSirenError,
    OrganismePublicAlreadyExistsError,
)
from app.models.demande_creation_op import DemandeCreationOp
from app.models.organisme_public import OrganismePublic
from app.schemas.organisme_public import OrganismePublicExternalVerificationSchema
from app.schemas.user import UserResponse
from app.services.demande_creation_op import (
    accept_demande_creation_op,
    create_demande_creation_op,
    get_demande_creation_op_state,
    refuse_demande_creation_op,
)


MODULE = "app.services.demande_creation_op"
SIREN = "219400801"


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def current_user():
    return UserResponse(
        id=uuid4(),
        email="demandeur@test.fr",
        proconnect_siret=f"{SIREN}00012",
        api_entreprise_nom=None,
        prenom="De",
        nom="Mandeur",
        is_active=False,
        is_pending=True,
        roles={},
    )


def _pending_demande(nom: str | None = "Snapshot") -> DemandeCreationOp:
    demande = DemandeCreationOp(
        id=uuid4(),
        siren=SIREN,
        nom=nom,
        source=DemandeCreationOpSourceEnum.web_service.value,
        status=DemandeCreationOpStatusEnum.pending,
        created_at=datetime.now(UTC),
    )
    demande.requested_by = None
    demande.processed_by_user = None
    return demande


def _external(nom: str) -> OrganismePublicExternalVerificationSchema:
    return OrganismePublicExternalVerificationSchema(
        siren=SIREN, nom_complet=nom, type="public", est_administration=True
    )


# --- create ----------------------------------------------------------------


def _reload_factory(mock_db):
    """Stand-in for ``get_demande_creation_op_by_id`` returning the added row."""

    async def _reload(db, demande_id):
        stored = mock_db.add.call_args.args[0]
        # Server-side defaults / relationships that a real refresh would load
        stored.id = stored.id or uuid4()
        stored.created_at = datetime.now(UTC)
        stored.requested_by = None
        stored.processed_by_user = None
        return stored

    return _reload


@pytest.mark.asyncio
@pytest.mark.parametrize("siret", [None, "", "   ", "12345678"])
async def test_create_without_usable_siret_raises_422(mock_db, current_user, siret):
    """
    GIVEN a user whose ProConnect SIRET is missing or shorter than a SIREN
    WHEN create_demande_creation_op is called
    THEN DemandeCreationOpSirenIndisponibleError is raised before any DB access.
    """
    current_user.proconnect_siret = siret

    with patch(
        f"{MODULE}.organisme_public_service.get_op_by_siren", AsyncMock()
    ) as get_op:
        with pytest.raises(DemandeCreationOpSirenIndisponibleError):
            await create_demande_creation_op(mock_db, current_user)

    get_op.assert_not_called()
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_create_with_malformed_siret_raises_invalid_siren(mock_db, current_user):
    """
    GIVEN a ProConnect SIRET whose first 9 characters are not a SIREN
    WHEN create_demande_creation_op is called
    THEN InvalidSirenError (422, SIREN_NON_VALIDE) is raised.
    """
    current_user.proconnect_siret = "ABCDEFGHI00012"

    with pytest.raises(InvalidSirenError):
        await create_demande_creation_op(mock_db, current_user)

    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_create_rejects_existing_op_before_checking_pending(
    mock_db, current_user
):
    """
    GIVEN an OP already referenced with the user's SIREN
    WHEN create_demande_creation_op is called
    THEN OrganismePublicAlreadyExistsError is raised before any pending lookup
         and nothing is added to the session.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=OrganismePublic(id=SIREN, nom="Existing")),
        ) as get_op,
        patch(f"{MODULE}._get_pending_demande_by_siren", AsyncMock()) as pending,
    ):
        with pytest.raises(OrganismePublicAlreadyExistsError):
            await create_demande_creation_op(mock_db, current_user)

    get_op.assert_awaited_once_with(mock_db, SIREN)
    pending.assert_not_called()
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_create_rejects_duplicate_pending_before_snapshot(mock_db, current_user):
    """
    GIVEN a pending request already recorded for the SIREN
    WHEN create_demande_creation_op is called
    THEN DemandeCreationOpDuplicateError is raised and the external lookup is
         not called.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(
            f"{MODULE}._get_pending_demande_by_siren",
            AsyncMock(return_value=_pending_demande()),
        ),
        patch(f"{MODULE}._fetch_nom_snapshot", AsyncMock()) as snapshot,
    ):
        with pytest.raises(DemandeCreationOpDuplicateError):
            await create_demande_creation_op(mock_db, current_user)

    snapshot.assert_not_called()
    mock_db.add.assert_not_called()


@pytest.mark.asyncio
async def test_create_records_source_author_and_snapshot_nom(mock_db, current_user):
    """
    GIVEN no OP, no pending request for the user's SIREN and no name snapshot
          on the account
    WHEN create_demande_creation_op is called
    THEN the stored row carries the SIREN derived from the SIRET,
         source=web_service, the requester id and the name captured from the
         external lookup, and the session is committed.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(f"{MODULE}._get_pending_demande_by_siren", AsyncMock(return_value=None)),
        patch(
            f"{MODULE}.organisme_public_service.lookup_siren_external",
            AsyncMock(return_value=_external("Ville de Vincennes")),
        ),
        patch(
            f"{MODULE}.get_demande_creation_op_by_id",
            side_effect=_reload_factory(mock_db),
        ),
    ):
        response = await create_demande_creation_op(mock_db, current_user)

    stored: DemandeCreationOp = mock_db.add.call_args.args[0]
    assert stored.siren == SIREN
    assert stored.nom == "Ville de Vincennes"
    assert stored.source == DemandeCreationOpSourceEnum.web_service.value
    assert stored.status == DemandeCreationOpStatusEnum.pending
    assert stored.requested_by_id == current_user.id
    mock_db.commit.assert_awaited_once()
    assert response.siren == SIREN


@pytest.mark.asyncio
async def test_create_uses_account_nom_and_skips_external_lookup(mock_db, current_user):
    """
    GIVEN the organisme name snapshot present on the user's account
    WHEN create_demande_creation_op is called
    THEN that name is stored and the external lookup is not called.
    """
    current_user.api_entreprise_nom = "MINISTERE DE LA DEFENSE"

    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(f"{MODULE}._get_pending_demande_by_siren", AsyncMock(return_value=None)),
        patch(f"{MODULE}._fetch_nom_snapshot", AsyncMock()) as snapshot,
        patch(
            f"{MODULE}.get_demande_creation_op_by_id",
            side_effect=_reload_factory(mock_db),
        ),
    ):
        response = await create_demande_creation_op(mock_db, current_user)

    snapshot.assert_not_called()
    assert response.nom == "MINISTERE DE LA DEFENSE"


@pytest.mark.asyncio
async def test_create_swallows_external_lookup_failure(mock_db, current_user):
    """
    GIVEN the external lookup raises
    WHEN create_demande_creation_op is called
    THEN the request is still recorded with nom=None.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(f"{MODULE}._get_pending_demande_by_siren", AsyncMock(return_value=None)),
        patch(
            f"{MODULE}.organisme_public_service.lookup_siren_external",
            AsyncMock(side_effect=RuntimeError("API down")),
        ),
        patch(
            f"{MODULE}.get_demande_creation_op_by_id",
            side_effect=_reload_factory(mock_db),
        ),
    ):
        response = await create_demande_creation_op(mock_db, current_user)

    assert response.nom is None
    mock_db.commit.assert_awaited_once()


# --- state -----------------------------------------------------------------


def _demande_with_status(
    status: DemandeCreationOpStatusEnum, requested_by_id, nom: str | None = "Snapshot"
) -> DemandeCreationOp:
    return DemandeCreationOp(
        id=uuid4(),
        siren=SIREN,
        nom=nom,
        source=DemandeCreationOpSourceEnum.web_service.value,
        status=status,
        requested_by_id=requested_by_id,
        created_at=datetime(2026, 9, 23, 10, 15, tzinfo=UTC),
    )


@pytest.mark.asyncio
async def test_state_without_usable_siret_raises_422(mock_db, current_user):
    """
    GIVEN a user without a ProConnect SIRET
    WHEN get_demande_creation_op_state is called
    THEN DemandeCreationOpSirenIndisponibleError is raised before any DB access.
    """
    current_user.proconnect_siret = None

    with patch(
        f"{MODULE}.organisme_public_service.get_op_by_siren", AsyncMock()
    ) as get_op:
        with pytest.raises(DemandeCreationOpSirenIndisponibleError):
            await get_demande_creation_op_state(mock_db, current_user)

    get_op.assert_not_called()


@pytest.mark.asyncio
async def test_state_op_referenced_wins_over_any_request(mock_db, current_user):
    """
    GIVEN the SIREN referenced as an organisme public
    WHEN get_demande_creation_op_state is called
    THEN state is op_referenced with the OP name and requests are not even looked up.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=OrganismePublic(id=SIREN, nom="Ville de Vincennes")),
        ),
        patch(f"{MODULE}._get_latest_demande_by_siren", AsyncMock()) as latest,
    ):
        response = await get_demande_creation_op_state(mock_db, current_user)

    latest.assert_not_called()
    assert response.state == DemandeCreationOpStateEnum.op_referenced
    assert response.siren == SIREN
    assert response.nom == "Ville de Vincennes"
    assert response.requested_at is None
    assert response.requested_by_me is None


@pytest.mark.asyncio
async def test_state_no_request_uses_account_nom(mock_db, current_user):
    """
    GIVEN an unreferenced SIREN with no request at all
    WHEN get_demande_creation_op_state is called
    THEN state is no_request with the account's organisme name snapshot.
    """
    current_user.api_entreprise_nom = "MINISTERE DE LA DEFENSE"

    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(f"{MODULE}._get_latest_demande_by_siren", AsyncMock(return_value=None)),
    ):
        response = await get_demande_creation_op_state(mock_db, current_user)

    assert response.state == DemandeCreationOpStateEnum.no_request
    assert response.nom == "MINISTERE DE LA DEFENSE"
    assert response.requested_by_me is None


@pytest.mark.asyncio
async def test_state_accepted_request_without_op_is_no_request(mock_db, current_user):
    """
    GIVEN the latest request is accepted but the OP row no longer exists
    WHEN get_demande_creation_op_state is called
    THEN state is no_request.
    """
    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(
            f"{MODULE}._get_latest_demande_by_siren",
            AsyncMock(
                return_value=_demande_with_status(
                    DemandeCreationOpStatusEnum.accepted, current_user.id
                )
            ),
        ),
    ):
        response = await get_demande_creation_op_state(mock_db, current_user)

    assert response.state == DemandeCreationOpStateEnum.no_request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "expected_state"),
    [
        (DemandeCreationOpStatusEnum.pending, DemandeCreationOpStateEnum.pending),
        (DemandeCreationOpStatusEnum.refused, DemandeCreationOpStateEnum.refused),
    ],
)
async def test_state_pending_or_refused_sent_by_me(
    mock_db, current_user, status, expected_state
):
    """
    GIVEN the latest request for the SIREN was sent by the current user
    WHEN get_demande_creation_op_state is called
    THEN state mirrors the request status, requested_by_me is True and the
         request name / date are returned.
    """
    demande = _demande_with_status(status, current_user.id, nom="Syndicat du Val")

    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(
            f"{MODULE}._get_latest_demande_by_siren", AsyncMock(return_value=demande)
        ),
    ):
        response = await get_demande_creation_op_state(mock_db, current_user)

    assert response.state == expected_state
    assert response.requested_by_me is True
    assert response.nom == "Syndicat du Val"
    assert response.requested_at == demande.created_at


@pytest.mark.asyncio
async def test_state_sent_by_colleague_falls_back_to_account_nom(mock_db, current_user):
    """
    GIVEN the latest request was sent by another user and carries no name
    WHEN get_demande_creation_op_state is called
    THEN requested_by_me is False and the account's name snapshot is used.
    """
    current_user.api_entreprise_nom = "MINISTERE DE LA DEFENSE"
    demande = _demande_with_status(
        DemandeCreationOpStatusEnum.pending, uuid4(), nom=None
    )

    with (
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        patch(
            f"{MODULE}._get_latest_demande_by_siren", AsyncMock(return_value=demande)
        ),
    ):
        response = await get_demande_creation_op_state(mock_db, current_user)

    assert response.state == DemandeCreationOpStateEnum.pending
    assert response.requested_by_me is False
    assert response.nom == "MINISTERE DE LA DEFENSE"


# --- accept ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_accept_creates_op_with_source_demande_utilisateur(mock_db, current_user):
    """
    GIVEN a pending request with a name snapshot
    WHEN accept_demande_creation_op is called with a type
    THEN an OrganismePublic is added with source=demande_utilisateur, the
         request is closed and a single commit is issued.
    """
    demande = _pending_demande(nom="Snapshot")

    with (
        patch(
            f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
        ),
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
    ):
        response = await accept_demande_creation_op(
            mock_db, demande.id, current_user, type_op=TypeOpEnum.commune
        )

    created: OrganismePublic = mock_db.add.call_args.args[0]
    assert isinstance(created, OrganismePublic)
    assert created.id == SIREN
    assert created.nom == "Snapshot"
    assert created.type_op == TypeOpEnum.commune
    assert created.source == OrganismePublicSourceEnum.demande_utilisateur.value
    assert demande.status == DemandeCreationOpStatusEnum.accepted
    assert demande.created_op_id == SIREN
    assert demande.processed_by_id == current_user.id
    assert demande.processed_at is not None
    mock_db.commit.assert_awaited_once()
    assert response.status == DemandeCreationOpStatusEnum.accepted


@pytest.mark.asyncio
async def test_accept_without_any_nom_raises_422_and_adds_nothing(
    mock_db, current_user
):
    """
    GIVEN a pending request with no name and no admin-provided name
    WHEN accept_demande_creation_op is called
    THEN DemandeCreationOpNomRequisError is raised and nothing is committed.
    """
    demande = _pending_demande(nom=None)

    with (
        patch(
            f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
        ),
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
    ):
        with pytest.raises(DemandeCreationOpNomRequisError):
            await accept_demande_creation_op(
                mock_db, demande.id, current_user, type_op=TypeOpEnum.commune
            )

    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_accept_already_processed_raises(mock_db, current_user):
    """
    GIVEN a refused request
    WHEN accept_demande_creation_op is called
    THEN DemandeCreationOpAlreadyProcessedError is raised before any OP check.
    """
    demande = _pending_demande()
    demande.status = DemandeCreationOpStatusEnum.refused

    with (
        patch(
            f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
        ),
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren", AsyncMock()
        ) as op_check,
    ):
        with pytest.raises(DemandeCreationOpAlreadyProcessedError):
            await accept_demande_creation_op(
                mock_db, demande.id, current_user, type_op=TypeOpEnum.commune
            )

    op_check.assert_not_called()


@pytest.mark.asyncio
async def test_accept_race_on_commit_raises_409_without_touching_expired_state(
    mock_db, current_user
):
    """
    GIVEN the OP insert fails on commit (created concurrently) and the
          rollback expires the loaded request, as SQLAlchemy does
    WHEN accept_demande_creation_op is called
    THEN OrganismePublicAlreadyExistsError is raised for the SIREN without
         reading any attribute of the expired instance (which would be an
         implicit IO / 500 in an async session).
    """
    demande = MagicMock(spec=DemandeCreationOp)
    demande.id = uuid4()
    demande.nom = "Snapshot"
    demande.status = DemandeCreationOpStatusEnum.pending
    type(demande).siren = PropertyMock(return_value=SIREN)

    async def _expire_on_rollback():
        type(demande).siren = PropertyMock(
            side_effect=RuntimeError("greenlet_spawn has not been called")
        )

    mock_db.commit.side_effect = IntegrityError("INSERT", {}, Exception("pkey"))
    mock_db.rollback.side_effect = _expire_on_rollback

    with (
        patch(
            f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
        ),
        patch(
            f"{MODULE}.organisme_public_service.get_op_by_siren",
            AsyncMock(return_value=None),
        ),
        pytest.raises(OrganismePublicAlreadyExistsError) as exc_info,
    ):
        await accept_demande_creation_op(
            mock_db, demande.id, current_user, type_op=TypeOpEnum.commune
        )

    assert SIREN in exc_info.value.message
    mock_db.rollback.assert_awaited_once()


# --- refuse ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_refuse_sets_reason_and_processed_fields(mock_db, current_user):
    """
    GIVEN a pending request
    WHEN refuse_demande_creation_op is called with a reason
    THEN the request is refused with the reason and processed fields, no OP is
         added and the session is committed.
    """
    demande = _pending_demande()

    with patch(
        f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
    ):
        response = await refuse_demande_creation_op(
            mock_db, demande.id, current_user, refusal_reason="Entreprise privée"
        )

    assert demande.status == DemandeCreationOpStatusEnum.refused
    assert demande.refusal_reason == "Entreprise privée"
    assert demande.processed_by_id == current_user.id
    assert demande.processed_at is not None
    mock_db.add.assert_not_called()
    mock_db.commit.assert_awaited_once()
    assert response.refusal_reason == "Entreprise privée"


@pytest.mark.asyncio
async def test_refuse_already_processed_raises(mock_db, current_user):
    """
    GIVEN an accepted request
    WHEN refuse_demande_creation_op is called
    THEN DemandeCreationOpAlreadyProcessedError is raised and nothing is committed.
    """
    demande = _pending_demande()
    demande.status = DemandeCreationOpStatusEnum.accepted

    with patch(
        f"{MODULE}.get_demande_creation_op_by_id", AsyncMock(return_value=demande)
    ):
        with pytest.raises(DemandeCreationOpAlreadyProcessedError):
            await refuse_demande_creation_op(
                mock_db, demande.id, current_user, refusal_reason="non"
            )

    mock_db.commit.assert_not_awaited()
