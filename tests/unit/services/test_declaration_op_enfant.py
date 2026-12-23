"""Unit tests for the declaration_op_enfant service."""

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from pydantic import ValidationError
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.email import BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM
from app.enums.declaration_op_enfant_source import DeclarationOpEnfantSourceEnum
from app.enums.declaration_op_enfant_status import DeclarationOpEnfantStatusEnum
from app.enums.declaration_op_enfant_verification_status import (
    DeclarationOpEnfantVerificationStatusEnum,
)
from app.enums.email_queue_result import EmailQueueResultEnum
from app.exceptions.declaration_op_enfant import (
    DeclarationOpEnfantCycleError,
    DeclarationOpEnfantDejaVerifieeError,
    DeclarationOpEnfantListeVideError,
)
from app.models.declaration_op_enfant import DeclarationOpEnfant
from app.models.organisme_public import OrganismePublic
from app.schemas.declaration_op_enfant import (
    DeclarationOpEnfantControleFichierResponse,
    DeclarationOpEnfantCreate,
    DeclarationOpEnfantImportHorsPlateformeRequest,
    DeclarationOpEnfantLigneIgnoreeResponse,
    DeclarationOpEnfantLigneRetenueResponse,
)
from app.schemas.user import UserResponse
from app.services.declaration_op_enfant import (
    create_declaration,
    get_declaration_status,
    get_verification_detail,
    import_declaration_hors_plateforme,
    verifier_declaration,
)
from app.services.user_role import ResyncResult


MODULE = "app.services.declaration_op_enfant"
CSM_EMAIL = "csm@test.fr"
FRONT_URL = "https://front.test/"


def _patch_email_settings():
    """Patch the settings read by the CSM notification helper."""
    return (
        patch(
            f"{MODULE}.get_email_settings",
            new=Mock(return_value=SimpleNamespace(csm_email_address=CSM_EMAIL)),
        ),
        patch(
            f"{MODULE}.get_settings",
            new=Mock(return_value=SimpleNamespace(front_url=FRONT_URL)),
        ),
    )


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture(autouse=True)
def mock_ancestor_ids():
    """The declaring OP has no ancestor unless a test says otherwise (IS-2159)."""
    with patch(f"{MODULE}.get_ancestor_ids", new=AsyncMock(return_value=set())) as m:
        yield m


@pytest.fixture
def current_user():
    return UserResponse(
        id=uuid4(),
        email="declarant@test.fr",
        prenom="De",
        nom="Clarant",
        is_active=True,
        is_pending=False,
        roles={},
    )


def _install_fake_refresh(mock_db) -> None:
    """Simulate the DB assigning server-side defaults on refresh."""

    async def _fake_refresh(instance):
        instance.id = uuid4()
        instance.declared_at = datetime.now(UTC)

    mock_db.refresh = AsyncMock(side_effect=_fake_refresh)


def _op_with_children(op_id: str, child_ids: list[str]) -> OrganismePublic:
    op = OrganismePublic(id=op_id, nom=f"OP {op_id}")
    op.children = [OrganismePublic(id=cid, nom=f"child {cid}") for cid in child_ids]
    return op


@pytest.mark.asyncio
async def test_create_declaration_captures_sorted_current_children(
    mock_db, current_user
):
    """
    GIVEN an OP with children in unsorted order
    WHEN create_declaration is called
    THEN enfants_actuels captures the current children (sorted) from the DB.
    """
    op = _op_with_children("111000111", ["333000333", "222000222"])
    payload = DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=["222000222"])
    _install_fake_refresh(mock_db)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"222000222": "B"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ),
        patch(
            f"{MODULE}.queue_transactional_email",
            new=AsyncMock(return_value=EmailQueueResultEnum.queued),
        ),
    ):
        await create_declaration(db=mock_db, current_user=current_user, payload=payload)

    added = mock_db.add.call_args.args[0]
    assert added.enfants_actuels == ["222000222", "333000333"]
    assert added.enfants_cibles == ["222000222"]
    assert added.status == DeclarationOpEnfantStatusEnum.accepted
    assert added.source == DeclarationOpEnfantSourceEnum.banatic
    assert added.declared_by_id == current_user.id
    mock_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_declaration_banatic_replaces_perimeter_like_an_import(
    mock_db, current_user
):
    """
    GIVEN a declaration confirmed on the Banatic list (default source) holding
          a known and an unknown SIREN
    WHEN create_declaration is called
    THEN the known SIRENs replace the perimeter right away, the inherited roles
         are resynced, the declaration is accepted and processed by the
         declarant, and a verification request is recorded (IS-1625).
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111", enfants_cibles=["333000333", "999000999"]
    )
    _install_fake_refresh(mock_db)
    queue = AsyncMock(return_value=EmailQueueResultEnum.queued)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"333000333": "C"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ) as mock_resync,
        patch(f"{MODULE}.queue_transactional_email", new=queue),
    ):
        before = datetime.now(UTC)
        await create_declaration(db=mock_db, current_user=current_user, payload=payload)

    mock_replace.assert_awaited_once_with(mock_db, "111000111", ["333000333"])
    mock_resync.assert_awaited_once_with(
        mock_db, "111000111", ["222000222"], cascade_direct_roles=True
    )
    added = mock_db.add.call_args.args[0]
    assert added.enfants_cibles == ["333000333"]
    assert added.source == DeclarationOpEnfantSourceEnum.banatic
    assert added.status == DeclarationOpEnfantStatusEnum.accepted
    assert added.processed_by_id == current_user.id
    assert added.processed_at is not None
    assert added.processed_at >= before
    assert (
        added.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    queue.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_declaration_import_replaces_perimeter_with_known_sirens(
    mock_db, current_user
):
    """
    GIVEN an imported list holding two known SIRENs and one unknown
    WHEN create_declaration is called with source=import_utilisateur
    THEN only the known SIRENs (file order kept) replace the perimeter, the
         inherited roles are resynced from the former children, the declaration
         stores that filtered list with source=import_utilisateur, is accepted
         and processed by the declarant, and a single commit covers all writes
         in the order replace -> resync -> add -> commit.
    """
    op = _op_with_children("111000111", ["222000222", "333000333"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["444000444", "999000999", "333000333"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )
    _install_fake_refresh(mock_db)
    calls: list[str] = []
    mock_db.add.side_effect = lambda *_: calls.append("add")
    mock_db.commit.side_effect = lambda: calls.append("commit")

    async def _replace(*_):
        calls.append("replace")

    async def _resync(*_, **__):
        calls.append("resync")
        return ResyncResult(users_touched=1, inserted=1, deleted=1)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"444000444": "D", "333000333": "C"}),
        ),
        patch(
            f"{MODULE}.replace_op_children", new=AsyncMock(side_effect=_replace)
        ) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(side_effect=_resync),
        ) as mock_resync,
    ):
        before = datetime.now(UTC)
        await create_declaration(db=mock_db, current_user=current_user, payload=payload)

    mock_replace.assert_awaited_once_with(
        mock_db, "111000111", ["444000444", "333000333"]
    )
    mock_resync.assert_awaited_once_with(
        mock_db, "111000111", ["222000222", "333000333"], cascade_direct_roles=True
    )
    assert calls == ["replace", "resync", "add", "commit"]
    added = mock_db.add.call_args.args[0]
    assert added.enfants_actuels == ["222000222", "333000333"]
    assert added.enfants_cibles == ["444000444", "333000333"]
    assert added.status == DeclarationOpEnfantStatusEnum.accepted
    assert added.source == DeclarationOpEnfantSourceEnum.import_utilisateur
    assert added.declared_by_id == current_user.id
    assert added.processed_by_id == current_user.id
    assert added.processed_at is not None
    assert added.processed_at.tzinfo is not None
    assert added.processed_at >= before
    mock_db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_declaration_import_resync_failure_records_nothing(
    mock_db, current_user
):
    """
    GIVEN the inherited roles resync fails after the perimeter replacement
    WHEN create_declaration is called with source=import_utilisateur
    THEN the error propagates, no declaration is added and nothing is committed
         (all or nothing: the session rollback discards the replacement too).
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["444000444"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"444000444": "D"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ),
    ):
        with pytest.raises(RuntimeError, match="boom"):
            await create_declaration(
                db=mock_db, current_user=current_user, payload=payload
            )

    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_declaration_import_refuses_list_without_known_siren(
    mock_db, current_user
):
    """
    GIVEN an imported list whose SIRENs are all unknown in the database
    WHEN create_declaration is called with source=import_utilisateur
    THEN DeclarationOpEnfantListeVideError (422) is raised, the perimeter is not
         replaced and nothing is committed (an import cannot empty a perimeter).
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["999000999"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(f"{MODULE}.get_op_noms_by_ids", new=AsyncMock(return_value={})),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
    ):
        with pytest.raises(DeclarationOpEnfantListeVideError):
            await create_declaration(
                db=mock_db, current_user=current_user, payload=payload
            )

    mock_replace.assert_not_awaited()
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_declaration_banatic_refuses_list_without_known_siren(
    mock_db, current_user
):
    """
    GIVEN a Banatic list whose SIRENs are all unknown in the database
    WHEN create_declaration is called with the default source (banatic)
    THEN DeclarationOpEnfantListeVideError (422) is raised, the perimeter is not
         replaced, nothing is committed and no CSM email is queued: a Banatic
         confirmation cannot empty a perimeter either (IS-1625).
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=["999000999"])

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(f"{MODULE}.get_op_noms_by_ids", new=AsyncMock(return_value={})),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
        patch(f"{MODULE}.queue_transactional_email", new=AsyncMock()) as mock_queue,
    ):
        with pytest.raises(DeclarationOpEnfantListeVideError):
            await create_declaration(
                db=mock_db, current_user=current_user, payload=payload
            )

    mock_replace.assert_not_awaited()
    mock_queue.assert_not_awaited()
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_create_declaration_import_with_diff_flags_verification_and_notifies_csm(
    mock_db, current_user
):
    """
    GIVEN an OP with children [A, B] and an imported list [B, C] (C known)
    WHEN create_declaration is called with source=import_utilisateur
    THEN the declaration is stored with verification_status=a_verifier (not yet
         verified), and one CSM notification is queued AFTER the commit with the
         OP, the declarant and a link to the request in the superadmin screen.
    """
    op = _op_with_children("111000111", ["222000222", "333000333"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["333000333", "444000444"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )
    _install_fake_refresh(mock_db)
    calls: list[str] = []
    mock_db.commit = AsyncMock(side_effect=lambda: calls.append("commit"))

    async def _fake_queue(**_kwargs):
        calls.append("email")
        return EmailQueueResultEnum.queued

    queue = AsyncMock(side_effect=_fake_queue)
    email_settings, settings = _patch_email_settings()

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"333000333": "C", "444000444": "D"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ),
        patch(f"{MODULE}.queue_transactional_email", new=queue),
        email_settings,
        settings,
    ):
        result = await create_declaration(
            db=mock_db, current_user=current_user, payload=payload
        )

    added = mock_db.add.call_args.args[0]
    assert (
        added.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    assert added.verified_by_id is None
    assert added.verified_at is None
    assert (
        result.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    assert calls == ["commit", "email"]

    queue.assert_awaited_once()
    kwargs = queue.await_args.kwargs
    assert kwargs["to_email"] == CSM_EMAIL
    assert kwargs["template_id"] == BREVO_TEMPLATE_VERIFICATION_PERIMETRE_CSM
    params = kwargs["params"]
    assert params["op_nom"] == "OP 111000111"
    assert params["op_siren"] == "111000111"
    assert params["email"] == current_user.email
    assert params["prenom"] == current_user.prenom
    assert params["nom"] == current_user.nom
    assert params["nb_enfants"] == 2
    assert params["declared_at"]
    assert (
        params["lien"] == f"https://front.test/admin/verifications-perimetre/{added.id}"
    )


@pytest.mark.asyncio
async def test_create_declaration_import_without_diff_still_flags_verification(
    mock_db, current_user
):
    """
    GIVEN an OP with children [A, B] and an imported list [B, A] (same set)
    WHEN create_declaration is called with source=import_utilisateur
    THEN the perimeter is replaced, a verification request is still created and
         the CSM is notified: every user declaration is checked (IS-1625).
    """
    op = _op_with_children("111000111", ["222000222", "333000333"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["333000333", "222000222"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )
    _install_fake_refresh(mock_db)
    queue = AsyncMock(return_value=EmailQueueResultEnum.queued)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"222000222": "B", "333000333": "C"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ),
        patch(f"{MODULE}.queue_transactional_email", new=queue),
    ):
        result = await create_declaration(
            db=mock_db, current_user=current_user, payload=payload
        )

    mock_replace.assert_awaited_once()
    added = mock_db.add.call_args.args[0]
    assert (
        added.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    assert (
        result.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    queue.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_declaration_banatic_identical_list_still_flags_verification(
    mock_db, current_user
):
    """
    GIVEN a Banatic confirmation whose target list equals the current children
    WHEN create_declaration is called
    THEN the declaration is accepted, a verification request is created and
         the CSM is notified even though the perimeter did not change (IS-1625).
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=["222000222"])
    _install_fake_refresh(mock_db)
    queue = AsyncMock(return_value=EmailQueueResultEnum.queued)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"222000222": "B"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ),
        patch(f"{MODULE}.queue_transactional_email", new=queue),
    ):
        await create_declaration(db=mock_db, current_user=current_user, payload=payload)

    added = mock_db.add.call_args.args[0]
    assert (
        added.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    assert added.status == DeclarationOpEnfantStatusEnum.accepted
    queue.assert_awaited_once()


@pytest.mark.asyncio
async def test_create_declaration_email_failure_does_not_fail_request(
    mock_db, current_user
):
    """
    GIVEN an import with a diff whose CSM notification cannot be queued
    WHEN create_declaration is called
    THEN the declaration (already committed) is still returned: an email
         failure never cancels the perimeter confirmation.
    """
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111",
        enfants_cibles=["333000333"],
        source=DeclarationOpEnfantSourceEnum.import_utilisateur,
    )
    _install_fake_refresh(mock_db)
    queue = AsyncMock(return_value=EmailQueueResultEnum.failed)
    email_settings, settings = _patch_email_settings()

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"333000333": "C"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(
                return_value=ResyncResult(users_touched=0, inserted=0, deleted=0)
            ),
        ),
        patch(f"{MODULE}.queue_transactional_email", new=queue),
        email_settings,
        settings,
    ):
        result = await create_declaration(
            db=mock_db, current_user=current_user, payload=payload
        )

    assert (
        result.verification_status
        == DeclarationOpEnfantVerificationStatusEnum.a_verifier
    )
    mock_db.commit.assert_awaited_once()
    queue.assert_awaited_once()


def _verification_row(
    *,
    verification_status: DeclarationOpEnfantVerificationStatusEnum,
    enfants_cibles: list[str],
    enfants_actuels: list[str] | None = None,
    status: DeclarationOpEnfantStatusEnum = DeclarationOpEnfantStatusEnum.accepted,
    source: DeclarationOpEnfantSourceEnum = (
        DeclarationOpEnfantSourceEnum.import_utilisateur
    ),
) -> DeclarationOpEnfant:
    return DeclarationOpEnfant(
        id=uuid4(),
        op_id="111000111",
        enfants_actuels=enfants_actuels or [],
        enfants_cibles=enfants_cibles,
        status=status,
        source=source,
        declared_at=datetime.now(UTC),
        verification_status=verification_status.value,
    )


@pytest.mark.asyncio
async def test_verifier_declaration_marks_verified(mock_db, current_user):
    """
    GIVEN a verification request in status a_verifier (a legacy pending
          Banatic row, the most tempting case to apply)
    WHEN verifier_declaration is called by a global admin
    THEN the row moves to verifie with the admin id and a tz-aware timestamp,
         a single commit is issued and the perimeter is never touched: the
         verification is a plain marking (IS-1625).
    """
    row = _verification_row(
        verification_status=DeclarationOpEnfantVerificationStatusEnum.a_verifier,
        enfants_cibles=["222000222"],
        status=DeclarationOpEnfantStatusEnum.pending,
        source=DeclarationOpEnfantSourceEnum.banatic,
    )

    with (
        patch(
            f"{MODULE}._get_verification_or_raise404", new=AsyncMock(return_value=row)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"222000222": "B"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change", new=AsyncMock()
        ) as mock_resync,
        patch(f"{MODULE}.queue_transactional_email", new=AsyncMock()) as queue,
    ):
        result = await verifier_declaration(
            db=mock_db, declaration_id=row.id, admin_user=current_user
        )

    assert row.verification_status == DeclarationOpEnfantVerificationStatusEnum.verifie
    assert row.verified_by_id == current_user.id
    assert row.verified_at is not None
    assert row.verified_at.tzinfo is not None
    assert row.status == DeclarationOpEnfantStatusEnum.pending
    assert row.processed_by_id is None
    mock_replace.assert_not_awaited()
    mock_resync.assert_not_awaited()
    queue.assert_not_awaited()
    mock_db.commit.assert_awaited_once()
    assert (
        result.verification_status == DeclarationOpEnfantVerificationStatusEnum.verifie
    )
    assert result.verified_by_id == current_user.id


@pytest.mark.asyncio
async def test_verifier_declaration_rejects_already_verified(mock_db, current_user):
    """
    GIVEN a verification request already marked verifie
    WHEN verifier_declaration is called again
    THEN DeclarationOpEnfantDejaVerifieeError (400) is raised and nothing is committed.
    """
    row = _verification_row(
        verification_status=DeclarationOpEnfantVerificationStatusEnum.verifie,
        enfants_cibles=["222000222"],
    )

    with patch(
        f"{MODULE}._get_verification_or_raise404", new=AsyncMock(return_value=row)
    ):
        with pytest.raises(DeclarationOpEnfantDejaVerifieeError):
            await verifier_declaration(
                db=mock_db, declaration_id=row.id, admin_user=current_user
            )

    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_verification_detail_resolves_children_names(mock_db):
    """
    GIVEN a verification request whose target list holds a known and a vanished SIREN
    WHEN get_verification_detail is called
    THEN enfants keeps the file order with the name resolved (None when the OP
         no longer exists), and enfants_actuels is resolved the same way.
    """
    row = _verification_row(
        verification_status=DeclarationOpEnfantVerificationStatusEnum.a_verifier,
        enfants_cibles=["222000222", "999000999"],
        enfants_actuels=["333000333"],
    )

    with (
        patch(
            f"{MODULE}._get_verification_or_raise404", new=AsyncMock(return_value=row)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"222000222": "B", "333000333": "C"}),
        ) as mock_noms,
    ):
        result = await get_verification_detail(db=mock_db, declaration_id=row.id)

    mock_noms.assert_awaited_once_with(mock_db, ["222000222", "999000999", "333000333"])
    assert [(e.siren, e.nom) for e in result.enfants] == [
        ("222000222", "B"),
        ("999000999", None),
    ]
    assert [(e.siren, e.nom) for e in result.enfants_actuels] == [("333000333", "C")]
    assert result.nb_enfants == 2
    assert result.op_id == "111000111"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "latest_status, expected_validee",
    [
        (DeclarationOpEnfantStatusEnum.accepted, True),
        (DeclarationOpEnfantStatusEnum.pending, False),
        (DeclarationOpEnfantStatusEnum.refused, False),
        (None, False),
    ],
)
async def test_get_declaration_status_maps_status_to_flag(
    mock_db, current_user, latest_status, expected_validee
):
    """
    GIVEN the latest declaration status for an OP without member collectivities
          nor administrators
    WHEN get_declaration_status is called
    THEN declaration_validee is True only for 'accepted', and declaree is None
         (not concerned).
    """
    mock_db.scalar = AsyncMock(return_value=latest_status)
    mock_db.scalars = AsyncMock(return_value=Mock(all=Mock(return_value=[])))

    with patch(f"{MODULE}.get_active_admins_by_op_id", new=AsyncMock(return_value=[])):
        result = await get_declaration_status(
            db=mock_db, op_id="111000111", current_user=current_user
        )

    assert result.op_id == "111000111"
    assert result.declaration_validee is expected_validee
    assert result.status == latest_status
    assert result.declaree is None
    assert result.collectivites is None
    assert result.is_admin is False
    assert result.administrateurs == []


def test_create_schema_rejects_self_reference():
    """
    GIVEN a payload where op_id also appears in enfants_cibles
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN a ValidationError is raised (an OP cannot be its own child).
    """
    with pytest.raises(ValidationError):
        DeclarationOpEnfantCreate(
            op_id="111000111", enfants_cibles=["111000111", "222000222"]
        )


def test_create_schema_rejects_empty_targets():
    """
    GIVEN a payload with an empty enfants_cibles list
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN a ValidationError is raised (min_length=1).
    """
    with pytest.raises(ValidationError):
        DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=[])


def test_create_schema_rejects_malformed_siren():
    """
    GIVEN a payload whose target entry is not a well-formed SIREN
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN a ValidationError is raised.
    """
    with pytest.raises(ValidationError):
        DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=["not-a-siren"])


def test_create_schema_source_defaults_to_banatic():
    """
    GIVEN a payload without ``source`` (what the front sends today)
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN source defaults to banatic (IS-1617 behavior unchanged).
    """
    payload = DeclarationOpEnfantCreate(op_id="111000111", enfants_cibles=["222000222"])
    assert payload.source == DeclarationOpEnfantSourceEnum.banatic


def test_create_schema_rejects_unknown_source():
    """
    GIVEN a payload with a source outside the enum
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN a ValidationError is raised.
    """
    with pytest.raises(ValidationError):
        DeclarationOpEnfantCreate(
            op_id="111000111", enfants_cibles=["222000222"], source="fichier"
        )


# --- Off-platform import by the IPPER team (IS-2005) ----------------------------


def _controle(
    retenus: list[str], ignorees: list[tuple[str, str]] = (), doublons: list[str] = ()
) -> DeclarationOpEnfantControleFichierResponse:
    """Build a file-check result as validate_siren_file would return it."""
    return DeclarationOpEnfantControleFichierResponse(
        nb_lignes_retenues=len(retenus),
        lignes_retenues=[
            DeclarationOpEnfantLigneRetenueResponse(siren=s, raison_sociale=f"OP {s}")
            for s in retenus
        ],
        nb_lignes_ignorees=len(ignorees),
        lignes_ignorees=[
            DeclarationOpEnfantLigneIgnoreeResponse(valeur=v, motif=m)
            for v, m in ignorees
        ],
        doublons=list(doublons),
    )


def _import_request(
    op_id: str = "111000111",
) -> DeclarationOpEnfantImportHorsPlateformeRequest:
    return DeclarationOpEnfantImportHorsPlateformeRequest(
        op_id=op_id,
        expediteur="j.dupont@ville.fr",
        commentaire="reçu sur support@ipper.fr le 14/10",
    )


@pytest.mark.asyncio
async def test_import_hors_plateforme_replaces_perimeter_and_records_trace(
    mock_db, current_user
):
    """
    GIVEN an OP with children A and B and a file whose check retains [C, B],
          ignores one malformed line and one unknown SIREN and lists a duplicate
    WHEN import_declaration_hors_plateforme is called by a global admin
    THEN the retained SIRENs replace the perimeter, the roles are resynced from
         the former children, the declaration is accepted with source
         import_ipper_hors_plateforme, declared and processed by the admin, no
         verification request, and carries the sender, the comment, the file
         name and the check result (without the retained lines); the writes are
         ordered replace -> resync -> add -> commit and the response returns
         both the declaration and the check.
    """
    op = _op_with_children("111000111", ["222000222", "333000333"])
    controle = _controle(
        ["444000444", "333000333"],
        ignorees=[("12 34", "format_incorrect"), ("999000999", "introuvable")],
        doublons=["333000333"],
    )
    _install_fake_refresh(mock_db)
    calls: list[str] = []
    mock_db.add.side_effect = lambda *_: calls.append("add")
    mock_db.commit.side_effect = lambda: calls.append("commit")

    async def _replace(*_):
        calls.append("replace")

    async def _resync(*_, **__):
        calls.append("resync")
        return ResyncResult(users_touched=1, inserted=1, deleted=1)

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.validate_siren_file", new=AsyncMock(return_value=controle)
        ) as mock_validate,
        patch(
            f"{MODULE}.replace_op_children", new=AsyncMock(side_effect=_replace)
        ) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(side_effect=_resync),
        ) as mock_resync,
    ):
        before = datetime.now(UTC)
        result = await import_declaration_hors_plateforme(
            db=mock_db,
            admin_user=current_user,
            payload=_import_request(),
            filename="adherents.csv",
            content=b"SIREN\n444000444\n",
        )

    mock_validate.assert_awaited_once_with(
        db=mock_db,
        op_id="111000111",
        filename="adherents.csv",
        content=b"SIREN\n444000444\n",
    )
    mock_replace.assert_awaited_once_with(
        mock_db, "111000111", ["444000444", "333000333"]
    )
    mock_resync.assert_awaited_once_with(
        mock_db, "111000111", ["222000222", "333000333"], cascade_direct_roles=True
    )
    assert calls == ["replace", "resync", "add", "commit"]

    added = mock_db.add.call_args.args[0]
    assert added.enfants_actuels == ["222000222", "333000333"]
    assert added.enfants_cibles == ["444000444", "333000333"]
    assert added.status == DeclarationOpEnfantStatusEnum.accepted
    assert added.source == DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme
    assert added.declared_by_id == current_user.id
    assert added.processed_by_id == current_user.id
    assert added.processed_at is not None
    assert added.processed_at >= before
    assert (
        added.verification_status == DeclarationOpEnfantVerificationStatusEnum.verifie
    )
    assert added.verified_by_id == current_user.id
    assert added.verified_at == added.processed_at
    assert added.expediteur == "j.dupont@ville.fr"
    assert added.commentaire == "reçu sur support@ipper.fr le 14/10"
    assert added.fichier_nom == "adherents.csv"
    assert added.controle_fichier == {
        "nb_lignes_retenues": 2,
        "nb_lignes_ignorees": 2,
        "lignes_ignorees": [
            {"valeur": "12 34", "motif": "format_incorrect"},
            {"valeur": "999000999", "motif": "introuvable"},
        ],
        "doublons": ["333000333"],
    }

    assert result.declaration.source == (
        DeclarationOpEnfantSourceEnum.import_ipper_hors_plateforme
    )
    assert result.declaration.expediteur == "j.dupont@ville.fr"
    assert result.declaration.fichier_nom == "adherents.csv"
    assert result.controle == controle


@pytest.mark.asyncio
async def test_import_hors_plateforme_refuses_file_without_known_siren(
    mock_db, current_user
):
    """
    GIVEN a file whose check retains no known collectivité
    WHEN import_declaration_hors_plateforme is called
    THEN DeclarationOpEnfantListeVideError (422) is raised, the perimeter is not
         replaced and nothing is committed (an import cannot empty a perimeter).
    """
    op = _op_with_children("111000111", ["222000222"])
    controle = _controle([], ignorees=[("999000999", "introuvable")])

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(f"{MODULE}.validate_siren_file", new=AsyncMock(return_value=controle)),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
    ):
        with pytest.raises(DeclarationOpEnfantListeVideError):
            await import_declaration_hors_plateforme(
                db=mock_db,
                admin_user=current_user,
                payload=_import_request(),
                filename="adherents.csv",
                content=b"999000999\n",
            )

    mock_replace.assert_not_awaited()
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_hors_plateforme_resync_failure_records_nothing(
    mock_db, current_user
):
    """
    GIVEN the role resync fails after the perimeter replacement
    WHEN import_declaration_hors_plateforme is called
    THEN the error propagates and no declaration is added nor committed: the
         replacement is rolled back with the request transaction.
    """
    op = _op_with_children("111000111", ["222000222"])
    controle = _controle(["333000333"])

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(f"{MODULE}.validate_siren_file", new=AsyncMock(return_value=controle)),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()),
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change",
            new=AsyncMock(side_effect=RuntimeError("resync failed")),
        ),
    ):
        with pytest.raises(RuntimeError, match="resync failed"):
            await import_declaration_hors_plateforme(
                db=mock_db,
                admin_user=current_user,
                payload=_import_request(),
                filename="adherents.csv",
                content=b"333000333\n",
            )

    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


def test_create_schema_rejects_back_office_source():
    """
    GIVEN a user payload with source import_ipper_hors_plateforme
    WHEN DeclarationOpEnfantCreate is instantiated
    THEN a ValidationError is raised: that source is reserved to the back-office
         import (IS-2005).
    """
    with pytest.raises(ValidationError, match="import_ipper_hors_plateforme"):
        DeclarationOpEnfantCreate(
            op_id="111000111",
            enfants_cibles=["222000222"],
            source="import_ipper_hors_plateforme",
        )


def test_import_request_schema_strips_text_and_rejects_blank_fields():
    """
    GIVEN form fields with surrounding spaces, a missing or blank comment, then
          a blank sender
    WHEN DeclarationOpEnfantImportHorsPlateformeRequest is instantiated
    THEN the texts are stripped, a missing or blank comment becomes None, and a
         blank sender raises a ValidationError.
    """
    request = DeclarationOpEnfantImportHorsPlateformeRequest(
        op_id="111000111", expediteur="  j@ville.fr ", commentaire=" reçu le 14/10 "
    )
    assert request.expediteur == "j@ville.fr"
    assert request.commentaire == "reçu le 14/10"
    assert (
        DeclarationOpEnfantImportHorsPlateformeRequest(
            op_id="111000111", expediteur="a"
        ).commentaire
        is None
    )
    assert (
        DeclarationOpEnfantImportHorsPlateformeRequest(
            op_id="111000111", expediteur="a", commentaire="   "
        ).commentaire
        is None
    )

    with pytest.raises(ValidationError):
        DeclarationOpEnfantImportHorsPlateformeRequest(
            op_id="111000111", expediteur="   ", commentaire="x"
        )
    with pytest.raises(ValidationError):
        DeclarationOpEnfantImportHorsPlateformeRequest(
            op_id="12", expediteur="a", commentaire="x"
        )


# --- Cycle prevention in the OP hierarchy (IS-2159) -----------------------------


@pytest.mark.asyncio
async def test_create_declaration_refuses_ancestor_as_child(
    mock_db, current_user, mock_ancestor_ids
):
    """
    GIVEN an OP whose ancestors are A and G, and a declared list [C, A]
    WHEN create_declaration is called
    THEN DeclarationOpEnfantCycleError (422) names A, the perimeter is not
         replaced, the roles are not resynced and nothing is added nor committed.
    """
    mock_ancestor_ids.return_value = {"444000444", "555000555"}
    op = _op_with_children("111000111", ["222000222"])
    payload = DeclarationOpEnfantCreate(
        op_id="111000111", enfants_cibles=["333000333", "444000444"]
    )

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(
            f"{MODULE}.get_op_noms_by_ids",
            new=AsyncMock(return_value={"333000333": "C", "444000444": "A"}),
        ),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
        patch(
            f"{MODULE}.resync_inherited_roles_after_children_change", new=AsyncMock()
        ) as mock_resync,
        patch(f"{MODULE}.queue_transactional_email", new=AsyncMock()) as queue,
    ):
        with pytest.raises(DeclarationOpEnfantCycleError) as exc_info:
            await create_declaration(
                db=mock_db, current_user=current_user, payload=payload
            )

    assert exc_info.value.status_code == 422
    assert "444000444" in exc_info.value.message
    assert "333000333" not in exc_info.value.message
    mock_ancestor_ids.assert_awaited_once_with(mock_db, "111000111")
    mock_replace.assert_not_awaited()
    mock_resync.assert_not_awaited()
    queue.assert_not_awaited()
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_import_hors_plateforme_refuses_ancestor_kept_by_the_check(
    mock_db, current_user, mock_ancestor_ids
):
    """
    GIVEN a file check that (wrongly) retains an ancestor of the OP
    WHEN import_declaration_hors_plateforme is called
    THEN the guard behind the check still raises DeclarationOpEnfantCycleError
         and nothing is replaced, added nor committed.
    """
    mock_ancestor_ids.return_value = {"444000444"}
    op = _op_with_children("111000111", ["222000222"])
    controle = _controle(["444000444"])

    with (
        patch(f"{MODULE}.get_op_by_siren_or_raise404", new=AsyncMock()),
        patch(
            f"{MODULE}.get_op_by_siren_with_children", new=AsyncMock(return_value=op)
        ),
        patch(f"{MODULE}.validate_siren_file", new=AsyncMock(return_value=controle)),
        patch(f"{MODULE}.replace_op_children", new=AsyncMock()) as mock_replace,
    ):
        with pytest.raises(DeclarationOpEnfantCycleError):
            await import_declaration_hors_plateforme(
                db=mock_db,
                admin_user=current_user,
                payload=_import_request(),
                filename="adherents.csv",
                content=b"444000444\n",
            )

    mock_replace.assert_not_awaited()
    mock_db.add.assert_not_called()
    mock_db.commit.assert_not_awaited()
