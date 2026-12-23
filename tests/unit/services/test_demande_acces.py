"""Unit tests for the demande_acces service."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from faker import Faker
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.email import (
    BREVO_TEMPLATE_DEMANDE_ACCES_CONFIRMATION,
    BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM,
)
from app.core.settings import EmailSettings, Settings
from app.enums.demande_acces_status import DemandeAccesStatusEnum
from app.enums.role import RoleEnum
from app.exceptions.authorization import OrganismeAccessDeniedError
from app.exceptions.cgu import CguNotAcceptedError
from app.exceptions.demande_acces import (
    DemandeAccesAlreadyProcessedError,
    DemandeAccesDuplicateError,
    DemandeAccesUserAlreadyHasRoleError,
)
from app.models.demande_acces import DemandeAcces
from app.models.organisme_public import OrganismePublic
from app.models.user import User
from app.models.user_role import UserRole
from app.schemas.demande_acces import DemandeAccesItemSchema
from app.schemas.user import UserResponse
from app.schemas.user_role import UserRoleDetailResponse


@pytest.fixture
def faker_instance():
    return Faker("fr_FR")


@pytest.fixture
def mock_db():
    return AsyncMock(spec=AsyncSession)


@pytest.fixture
def mock_queue_email():
    """Patch the worker queueing helper: emails are asserted as queue calls."""
    with patch(
        "app.services.demande_acces.queue_transactional_email",
        AsyncMock(return_value=True),
    ) as queue:
        yield queue


@pytest.fixture
def sample_email_settings():
    return EmailSettings(
        override_email_to="",
        csm_email_address="contact@ipper.fr",
    )


@pytest.fixture
def sample_settings():
    return Settings(
        front_url="http://localhost:4200",
        environment="local",
    )


@pytest.fixture
def sample_user(faker_instance):
    return User(
        id=uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        is_active=False,
        is_pending=True,
    )


@pytest.fixture
def sample_op():
    return OrganismePublic(
        id="219400801",
        nom="Ville de Test",
    )


@pytest.fixture
def sample_admin_user(faker_instance):
    """Super admin user response for authorization."""
    user_id = uuid4()
    return UserResponse(
        id=user_id,
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        is_active=True,
        is_pending=False,
        roles={
            "global": UserRoleDetailResponse(
                role=RoleEnum.ipper_admin,
                is_inherited=False,
                op_detail=None,
            )
        },
    )


@pytest.fixture
def sample_op_admin_user(faker_instance):
    """OP admin user response."""
    user_id = uuid4()
    return UserResponse(
        id=user_id,
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        is_active=True,
        is_pending=False,
        roles={
            "219400801": UserRoleDetailResponse(
                role=RoleEnum.admin,
                is_inherited=False,
                op_detail=None,
            ),
        },
    )


@pytest.fixture
def sample_current_user(faker_instance):
    """Regular user response for creating access requests (public org)."""
    return UserResponse(
        id=uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        proconnect_siret="21940080100017",
        is_active=True,
        is_pending=False,
        roles={},
    )


@pytest.fixture
def sample_private_user(faker_instance):
    """User from a private organisation (SIREN not in organisme_public)."""
    return UserResponse(
        id=uuid4(),
        email=faker_instance.email(),
        prenom=faker_instance.first_name(),
        nom=faker_instance.last_name(),
        proconnect_siret="99999999900001",
        is_active=True,
        is_pending=False,
        roles={},
    )


@pytest.fixture
def sample_demande_item():
    """Sample DemandeAccesItemSchema for creating requests."""
    return DemandeAccesItemSchema(
        op_id="219400801",
        contact_prenom="Marie",
        contact_nom="Martin",
        contact_email="marie.martin@mairie.fr",
        justification="Responsable energie de la collectivite",
    )


@pytest.fixture
def sample_demande(sample_user, sample_op):
    demande = DemandeAcces(
        id=uuid4(),
        user_id=sample_user.id,
        op_id=sample_op.id,
        status=DemandeAccesStatusEnum.pending,
        contact_prenom="Marie",
        contact_nom="Martin",
        contact_email="marie.martin@mairie.fr",
        justification="Responsable energie de la collectivite",
    )
    demande.user = sample_user
    demande.organisme_public = sample_op
    demande.processed_by_user = None
    return demande


class TestCreateDemandesAcces:
    @pytest.mark.asyncio
    @patch("app.services.demande_acces.accept_cgu")
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_success(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_accept_cgu,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test successful creation of access request."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None  # No existing role
        mock_get_pending.side_effect = [
            None,  # First call: no pending (validation)
            sample_demande,  # Second call: reload after commit
        ]
        mock_is_private.return_value = False
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        result = await create_demandes_acces(
            db=mock_db,
            current_user=sample_current_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        assert len(result) == 1
        assert result[0].op_id == sample_op.id
        assert result[0].contact_prenom == "Marie"
        assert result[0].contact_nom == "Martin"
        assert result[0].contact_email == "marie.martin@mairie.fr"
        assert result[0].justification == "Responsable energie de la collectivite"
        mock_db.add.assert_called_once()
        mock_db.commit.assert_called_once()
        # One CSM notification queued for the single request, sent to the CSM
        mock_queue_email.assert_awaited_once()
        assert (
            mock_queue_email.await_args.kwargs["to_email"]
            == sample_email_settings.csm_email_address
        )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_duplicate_pending(
        self,
        mock_get_op,
        mock_get_pending,
        mock_get_user,
        mock_db,
        mock_queue_email,
        sample_user,
        sample_op,
        sample_demande,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test that creating a duplicate pending request raises error."""
        mock_get_op.return_value = sample_op
        mock_get_pending.return_value = sample_demande  # Already pending
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        with pytest.raises(DemandeAccesDuplicateError):
            await create_demandes_acces(
                db=mock_db,
                current_user=sample_current_user,
                demandes=[sample_demande_item],
                email_settings=sample_email_settings,
                cgu_accepted=True,
            )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_user_already_has_role(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_get_user,
        mock_db,
        mock_queue_email,
        sample_user,
        sample_op,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test that creating a request when user already has a role raises error."""
        mock_get_op.return_value = sample_op
        mock_get_pending.return_value = None  # No pending
        mock_get_role.return_value = UserRole(
            user_id=sample_current_user.id, op_id=sample_op.id, role=RoleEnum.editor
        )
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        with pytest.raises(DemandeAccesUserAlreadyHasRoleError):
            await create_demandes_acces(
                db=mock_db,
                current_user=sample_current_user,
                demandes=[sample_demande_item],
                email_settings=sample_email_settings,
                cgu_accepted=True,
            )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_sends_confirmation_if_private_user(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_private_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test that private org user receives a confirmation email."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = True
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        await create_demandes_acces(
            db=mock_db,
            current_user=sample_private_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        # Two emails queued: the CSM notification, then the user confirmation
        # under a per-user lock
        assert mock_queue_email.await_count == 2
        notification, confirmation = (
            c.kwargs for c in mock_queue_email.await_args_list
        )
        assert notification["to_email"] == sample_email_settings.csm_email_address
        assert (
            notification["template_id"] == BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM
        )
        # First name and last name of the referent contact are sent separately
        assert notification["params"]["contact_prenom"] == "Marie"
        assert notification["params"]["contact_nom"] == "Martin"
        # The CSM lands on the drawer of the requester in the superadmin screen
        assert notification["params"]["lien"].endswith(
            f"/admin/demandes-ajouts/organismes-prives/{sample_demande.user_id}"
        )
        assert confirmation["to_email"] == sample_private_user.email
        assert confirmation["template_id"] == BREVO_TEMPLATE_DEMANDE_ACCES_CONFIRMATION
        assert confirmation["params"]["ops_list"] == [
            {"op_nom": sample_op.nom, "op_id": sample_op.id}
        ]
        assert (
            confirmation["queueing_lock"]
            == f"demande-acces-confirmation-{sample_private_user.id}"
        )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_no_confirmation_if_public_user(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test that public org user does NOT receive a confirmation email."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = False
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        await create_demandes_acces(
            db=mock_db,
            current_user=sample_current_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        # Only the CSM notification, no user confirmation
        mock_queue_email.assert_awaited_once()
        assert (
            mock_queue_email.await_args.kwargs["template_id"]
            == BREVO_TEMPLATE_DEMANDE_ACCES_NOTIFICATION_CSM
        )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_sets_active_pending_for_private_user_without_roles(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_private_user,
        sample_email_settings,
        sample_settings,
    ):
        """Test that a private user with no existing roles gets set is_active=True, is_pending=True."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = True
        sample_user.is_active = False
        sample_user.is_pending = True
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        assert sample_private_user.roles == {}

        await create_demandes_acces(
            db=mock_db,
            current_user=sample_private_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        mock_get_user.assert_called_once()
        assert sample_user.is_active is True
        assert sample_user.is_pending is True
        # Two commits: one for demande creation, one for user status update
        assert mock_db.commit.call_count == 2

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_does_not_change_status_for_private_user_with_existing_roles(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_db,
        mock_queue_email,
        faker_instance,
        sample_op,
        sample_demande,
        sample_demande_item,
        sample_email_settings,
        sample_settings,
    ):
        """Test that a private user with existing roles does NOT get status changed."""
        user_id = uuid4()
        private_user_with_roles = UserResponse(
            id=user_id,
            email=faker_instance.email(),
            prenom=faker_instance.first_name(),
            nom=faker_instance.last_name(),
            proconnect_siret="99999999900001",
            is_active=True,
            is_pending=False,
            roles={
                "111111111": UserRoleDetailResponse(
                    role=RoleEnum.editor,
                    is_inherited=False,
                    op_detail=None,
                ),
            },
        )

        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = True

        from app.services.demande_acces import create_demandes_acces

        await create_demandes_acces(
            db=mock_db,
            current_user=private_user_with_roles,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        # get_user_by_id is called once for CGU stamping, but the user status
        # (active/pending) is NOT changed since the user already has roles
        mock_get_user.assert_called_once()
        # Only one commit for demande creation (no second commit for status update)
        assert mock_db.commit.call_count == 1

    @pytest.mark.asyncio
    async def test_create_without_cgu_raises_error(
        self,
        mock_db,
        mock_queue_email,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
    ):
        """Test that creating a demande without CGU acceptance raises CguNotAcceptedError."""
        from app.services.demande_acces import create_demandes_acces

        with pytest.raises(CguNotAcceptedError):
            await create_demandes_acces(
                db=mock_db,
                current_user=sample_current_user,
                demandes=[sample_demande_item],
                email_settings=sample_email_settings,
                cgu_accepted=False,
            )

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.accept_cgu")
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_with_cgu_stamps_cgu_accepted_at(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_accept_cgu,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
    ):
        """Test that accept_cgu is called when cgu_accepted=True and user has no prior CGU."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = False
        # User has never accepted CGU
        sample_user.cgu_accepted_at = None
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        await create_demandes_acces(
            db=mock_db,
            current_user=sample_current_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        mock_accept_cgu.assert_called_once_with(sample_user)

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.accept_cgu")
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces._get_pending_demande")
    @patch("app.services.demande_acces.get_user_role_by_user_and_op")
    @patch("app.services.demande_acces.get_op_by_siren_or_raise404")
    async def test_create_with_cgu_does_not_overwrite_existing_timestamp(
        self,
        mock_get_op,
        mock_get_role,
        mock_get_pending,
        mock_is_private,
        mock_get_user,
        mock_accept_cgu,
        mock_db,
        mock_queue_email,
        sample_op,
        sample_user,
        sample_demande,
        sample_demande_item,
        sample_current_user,
        sample_email_settings,
    ):
        """Test that accept_cgu is NOT called when user already has a CGU timestamp."""
        mock_get_op.return_value = sample_op
        mock_get_role.return_value = None
        mock_get_pending.side_effect = [None, sample_demande]
        mock_is_private.return_value = False
        # User already accepted CGU previously

        sample_user.cgu_accepted_at = datetime(2025, 1, 1, tzinfo=UTC)
        mock_get_user.return_value = sample_user

        from app.services.demande_acces import create_demandes_acces

        await create_demandes_acces(
            db=mock_db,
            current_user=sample_current_user,
            demandes=[sample_demande_item],
            email_settings=sample_email_settings,
            cgu_accepted=True,
        )

        mock_accept_cgu.assert_not_called()


class TestAcceptDemandeAcces:
    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.create_user_role")
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_accept_success(
        self,
        mock_get_demande,
        mock_create_role,
        mock_get_user,
        mock_db,
        sample_demande,
        sample_user,
        sample_admin_user,
    ):
        """GIVEN a pending access request
        WHEN an admin accepts it
        THEN the role is assigned and no immediate email is sent
        (the decision waits for the periodic recap email)
        """
        mock_get_demande.return_value = sample_demande
        mock_get_user.return_value = sample_user
        mock_create_role.return_value = MagicMock()

        from app.services.demande_acces import accept_demande_acces

        result = await accept_demande_acces(
            db=mock_db,
            demande_id=sample_demande.id,
            admin_user=sample_admin_user,
            role=RoleEnum.editor,
        )

        assert result.status == DemandeAccesStatusEnum.accepted
        # Role chosen at accept time is persisted on the demande
        assert sample_demande.assigned_role == "editor"
        assert result.assigned_role == RoleEnum.editor
        assert result.processed_at is not None
        assert sample_demande.processed_at is not None
        assert sample_demande.refusal_reason is None
        mock_create_role.assert_called_once()
        # The decision stays unnotified until the recap task picks it up
        assert sample_demande.notified_at is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("was_pending", "has_role", "is_private", "welcome_expected"),
        [
            pytest.param(True, False, True, True, id="private-pending-user-welcomed"),
            pytest.param(True, False, False, False, id="public-user-already-welcomed"),
            # Activated by hand (POST /users/{id}/activate sends no email): the
            # first accepted request still releases the welcome email.
            pytest.param(False, False, True, True, id="private-user-activated-by-hand"),
            pytest.param(
                False, True, True, False, id="private-user-already-has-a-role"
            ),
            pytest.param(
                False, False, False, False, id="public-active-user-without-role"
            ),
        ],
    )
    @patch("app.services.demande_acces.send_welcome_email")
    @patch("app.services.demande_acces.is_user_from_private_org")
    @patch("app.services.demande_acces.get_user_by_id")
    @patch("app.services.demande_acces.create_user_role")
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_accept_sends_welcome_email_on_private_user_validation(
        self,
        mock_get_demande,
        mock_create_role,
        mock_get_user,
        mock_is_private,
        mock_send_welcome,
        was_pending,
        has_role,
        is_private,
        welcome_expected,
        mock_db,
        sample_demande,
        sample_user,
        sample_admin_user,
    ):
        """GIVEN a pending access request
        WHEN an admin accepts it
        THEN the welcome email is queued only for the first accepted request
        of a private-organisation user (IS-1761), whether the account is still
        pending or was activated by hand: a public agent got it at account
        creation, a user who already holds a role got it on a previous
        acceptance
        """
        sample_user.is_pending = was_pending
        sample_user.is_active = not was_pending
        if has_role:
            sample_user.roles = [UserRole(op_id="219400801", role=RoleEnum.reader)]
        mock_get_demande.return_value = sample_demande
        mock_get_user.return_value = sample_user
        mock_create_role.return_value = MagicMock()
        mock_is_private.return_value = is_private
        mock_send_welcome.return_value = True

        from app.services.demande_acces import accept_demande_acces

        await accept_demande_acces(
            db=mock_db,
            demande_id=sample_demande.id,
            admin_user=sample_admin_user,
            role=RoleEnum.editor,
        )

        assert sample_user.is_pending is False
        assert sample_user.is_active is True
        if welcome_expected:
            mock_send_welcome.assert_awaited_once_with(sample_user)
        else:
            mock_send_welcome.assert_not_awaited()

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_accept_already_processed(
        self,
        mock_get_demande,
        mock_db,
        sample_demande,
        sample_admin_user,
    ):
        """Test that accepting an already processed request raises error."""
        sample_demande.status = DemandeAccesStatusEnum.accepted
        mock_get_demande.return_value = sample_demande

        from app.services.demande_acces import accept_demande_acces

        with pytest.raises(DemandeAccesAlreadyProcessedError):
            await accept_demande_acces(
                db=mock_db,
                demande_id=sample_demande.id,
                admin_user=sample_admin_user,
                role=RoleEnum.editor,
            )


class TestRefuseDemandeAcces:
    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_refuse_success(
        self,
        mock_get_demande,
        mock_db,
        sample_demande,
        sample_admin_user,
    ):
        """GIVEN a pending access request
        WHEN an admin refuses it with a reason
        THEN the refusal is stored and no immediate email is sent
        (the decision waits for the periodic recap email)
        """
        mock_get_demande.return_value = sample_demande

        from app.services.demande_acces import refuse_demande_acces

        result = await refuse_demande_acces(
            db=mock_db,
            demande_id=sample_demande.id,
            admin_user=sample_admin_user,
            refusal_reason="Hors perimetre de la collectivite",
        )

        assert result.status == DemandeAccesStatusEnum.refused
        assert result.assigned_role is None
        assert result.refusal_reason == "Hors perimetre de la collectivite"
        assert result.processed_at is not None
        # The decision stays unnotified until the recap task picks it up
        assert sample_demande.notified_at is None

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_refuse_with_reason(
        self,
        mock_get_demande,
        mock_db,
        sample_demande,
        sample_admin_user,
    ):
        """Refusal reason is persisted verbatim (stripping is the schema's job)."""
        mock_get_demande.return_value = sample_demande

        from app.services.demande_acces import refuse_demande_acces

        result = await refuse_demande_acces(
            db=mock_db,
            demande_id=sample_demande.id,
            admin_user=sample_admin_user,
            refusal_reason="Hors perimetre de la collectivite",
        )

        assert result.status == DemandeAccesStatusEnum.refused
        assert result.refusal_reason == "Hors perimetre de la collectivite"
        assert sample_demande.refusal_reason == "Hors perimetre de la collectivite"
        assert result.processed_at is not None

    @pytest.mark.asyncio
    @patch("app.services.demande_acces.get_demande_acces_by_id")
    async def test_refuse_already_processed(
        self,
        mock_get_demande,
        mock_db,
        sample_demande,
        sample_admin_user,
    ):
        """Test that refusing an already processed request raises error."""
        sample_demande.status = DemandeAccesStatusEnum.refused
        mock_get_demande.return_value = sample_demande

        from app.services.demande_acces import refuse_demande_acces

        with pytest.raises(DemandeAccesAlreadyProcessedError):
            await refuse_demande_acces(
                db=mock_db,
                demande_id=sample_demande.id,
                admin_user=sample_admin_user,
                refusal_reason="Hors perimetre",
            )


class TestDemandesScopeCondition:
    def test_global_role_sees_all(self, sample_admin_user):
        """GIVEN a global ipper_admin
        WHEN computing the scope condition
        THEN no OP scoping is applied (None)
        """
        from app.services.demande_acces import _demandes_scope_condition

        assert _demandes_scope_condition(sample_admin_user) is None

    def test_op_admin_scoped_to_their_ops(self, sample_op_admin_user):
        """GIVEN an OP admin on 219400801
        WHEN computing the scope condition
        THEN the condition restricts to that OP
        """
        from app.services.demande_acces import _demandes_scope_condition

        condition = _demandes_scope_condition(sample_op_admin_user)
        sql = str(condition.compile(compile_kwargs={"literal_binds": True}))
        assert "op_id IN" in sql
        assert "219400801" in sql


class TestOrganisationTypeCondition:
    def test_private_condition_is_a_not_in(self):
        """GIVEN type_organisation=private
        THEN the SQL condition excludes SIRENs matching an existing OP
        """
        from app.services.demande_acces import _organisation_type_condition

        sql = str(
            _organisation_type_condition("private").compile(
                compile_kwargs={"literal_binds": True}
            )
        )
        assert "NOT" in sql
        assert "organisme_public" in sql
        assert "proconnect_siret" in sql

    def test_public_condition_is_an_in(self):
        """GIVEN type_organisation=public
        THEN the SQL condition keeps SIRENs matching an existing OP
        """
        from app.services.demande_acces import _organisation_type_condition

        sql = str(
            _organisation_type_condition("public").compile(
                compile_kwargs={"literal_binds": True}
            )
        )
        assert "NOT" not in sql
        assert "organisme_public" in sql


class TestApplyDemandesListFilters:
    def _base_stmt(self):
        from app.services.demande_acces import _demandes_admin_base_stmt

        return _demandes_admin_base_stmt()

    def _compile(self, stmt) -> str:
        return str(stmt.compile(compile_kwargs={"literal_binds": True})).lower()

    def test_no_filter_keeps_base_stmt(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams()
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        assert "where" not in sql

    def test_status_filter(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(status=DemandeAccesStatusEnum.pending)
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        assert "status" in sql and "pending" in sql

    def test_include_status_false_ignores_status_filter(self):
        """The counts aggregation shares the filters except the status one."""
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(
            status=DemandeAccesStatusEnum.pending,
            search="vinc",
        )
        sql = self._compile(
            _apply_demandes_list_filters(
                self._base_stmt(), params, include_status=False
            )
        )
        assert "pending" not in sql
        assert "vinc" in sql

    def test_user_id_filter(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        user_id = uuid4()
        params = DemandeAccesListParams(user_id=user_id)
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        # UUID literals compile to their dash-less hex form
        assert user_id.hex in sql

    def test_search_matches_siren_and_collectivite_name(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(search="vinc")
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        # ilike compiles to "lower(col) LIKE lower('%vinc%')" on PostgreSQL
        assert "like lower('%vinc%')" in sql
        # both columns are searched (op_id and organisme_public.nom)
        assert sql.count("like lower('%vinc%')") == 2

    def test_search_normalizes_siren_separators(self):
        """SIREN typed with spaces/dashes still matches."""
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(search="219 400-801")
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        assert "%219400801%" in sql

    def test_whitespace_only_search_ignored(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(search="   ")
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        assert "where" not in sql

    def test_type_organisation_filter(self):
        from app.schemas.demande_acces import DemandeAccesListParams
        from app.services.demande_acces import _apply_demandes_list_filters

        params = DemandeAccesListParams(type_organisation="private")
        sql = self._compile(_apply_demandes_list_filters(self._base_stmt(), params))
        assert "organisme_public" in sql


class TestDemandesCountsStmt:
    def test_one_conditional_aggregation_per_status(self):
        """The counts statement aggregates per status over the whole set."""
        from app.services.demande_acces import (
            _demandes_admin_base_stmt,
            _demandes_counts_stmt,
        )

        sql = str(
            _demandes_counts_stmt(_demandes_admin_base_stmt()).compile(
                compile_kwargs={"literal_binds": True}
            )
        ).lower()
        assert sql.count("filter (where") == 3
        assert "'pending'" in sql
        assert "'accepted'" in sql
        assert "'refused'" in sql


class TestDemandeRowToListItem:
    def test_row_mapping(self):
        from datetime import UTC

        from app.schemas.demande_acces import DemandeAccesListItemResponse
        from app.services.demande_acces import _demande_row_to_list_item

        created_at = datetime(2026, 8, 31, 10, 0, tzinfo=UTC)
        row = MagicMock(
            id=uuid4(),
            user_id=uuid4(),
            created_at=created_at,
            status=DemandeAccesStatusEnum.pending,
            assigned_role=None,
            op_id="219400801",
            contact_prenom="Sophie",
            contact_nom="Responsable",
            contact_email="sophie@test.fr",
            justification="Audit energetique",
            refusal_reason=None,
            processed_at=None,
            user_nom="Martin",
            user_prenom="Marie",
            user_email="marie@test.fr",
            op_nom="Vincennes",
        )

        item = _demande_row_to_list_item(row)

        assert isinstance(item, DemandeAccesListItemResponse)
        assert item.id == row.id
        assert item.date_demande == created_at
        assert item.nom == "Martin"
        assert item.prenom == "Marie"
        assert item.statut == DemandeAccesStatusEnum.pending
        assert item.role is None
        assert item.collectivite == "Vincennes"
        assert item.siren == "219400801"
        assert item.email == "marie@test.fr"
        # Fiche fields
        assert item.responsable_prenom == "Sophie"
        assert item.responsable_nom == "Responsable"
        assert item.responsable_email == "sophie@test.fr"
        assert item.contexte_mission == "Audit energetique"
        assert item.motif_refus is None
        assert item.date_traitement is None

    def test_row_mapping_with_assigned_role(self):
        from datetime import UTC

        row = MagicMock(
            id=uuid4(),
            user_id=uuid4(),
            created_at=datetime(2026, 8, 31, 10, 0, tzinfo=UTC),
            status=DemandeAccesStatusEnum.accepted,
            assigned_role="editor",
            op_id="219400801",
            contact_prenom="Sophie",
            contact_nom="Responsable",
            contact_email="sophie@test.fr",
            justification="Audit energetique",
            refusal_reason=None,
            processed_at=datetime(2026, 8, 31, 12, 0, tzinfo=UTC),
            user_nom="Martin",
            user_prenom="Marie",
            user_email="marie@test.fr",
            op_nom="Vincennes",
        )

        from app.services.demande_acces import _demande_row_to_list_item

        item = _demande_row_to_list_item(row)
        assert item.role == RoleEnum.editor
        assert item.date_traitement == datetime(2026, 8, 31, 12, 0, tzinfo=UTC)


class TestIsUserFromPrivateOrg:
    @pytest.mark.asyncio
    @patch("app.services.organisme_public.get_op_by_siren")
    async def test_user_with_known_siren_is_public(self, mock_get_op, mock_db):
        """Test that user with SIREN matching an OP is considered public."""
        mock_get_op.return_value = OrganismePublic(id="219400801", nom="Ville de Test")

        from app.services.organisme_public import is_user_from_private_org

        result = await is_user_from_private_org(mock_db, "21940080100017")

        assert result is False
        mock_get_op.assert_called_once_with(mock_db, "219400801")

    @pytest.mark.asyncio
    @patch("app.services.organisme_public.get_op_by_siren")
    async def test_user_with_unknown_siren_is_private(self, mock_get_op, mock_db):
        """Test that user with SIREN not matching any OP is considered private."""
        mock_get_op.return_value = None

        from app.services.organisme_public import is_user_from_private_org

        result = await is_user_from_private_org(mock_db, "99999999900001")

        assert result is True
        mock_get_op.assert_called_once_with(mock_db, "999999999")

    @pytest.mark.asyncio
    async def test_user_with_no_siret_is_private(self, mock_db):
        """Test that user with no SIRET is considered private."""
        from app.services.organisme_public import is_user_from_private_org

        result = await is_user_from_private_org(mock_db, None)

        assert result is True

    @pytest.mark.asyncio
    async def test_user_with_short_siret_is_private(self, mock_db):
        """Test that user with SIRET shorter than 9 chars is considered private."""
        from app.services.organisme_public import is_user_from_private_org

        result = await is_user_from_private_org(mock_db, "12345")

        assert result is True


class TestValidateAdminAccess:
    def test_super_admin_allowed(self, sample_admin_user):
        """Test super admin always has access."""
        from app.services.demande_acces import _validate_admin_access

        # Should not raise
        _validate_admin_access(sample_admin_user, "219400801")

    def test_op_admin_allowed(self, sample_op_admin_user):
        """Test OP admin can access their OP."""
        from app.services.demande_acces import _validate_admin_access

        _validate_admin_access(sample_op_admin_user, "219400801")

    def test_op_admin_denied_other_op(self, sample_op_admin_user):
        """Test OP admin cannot access other OP."""
        from app.services.demande_acces import _validate_admin_access

        with pytest.raises(OrganismeAccessDeniedError):
            _validate_admin_access(sample_op_admin_user, "999999999")


class TestDemandeToResponse:
    def test_conversion(self, sample_demande):
        """Test model to response conversion."""
        from app.services.demande_acces import _demande_to_response

        result = _demande_to_response(sample_demande)

        assert result.id == sample_demande.id
        assert result.user_id == sample_demande.user_id
        assert result.op_id == sample_demande.op_id
        assert result.status == sample_demande.status
        assert result.contact_prenom == sample_demande.contact_prenom
        assert result.contact_nom == sample_demande.contact_nom
        assert result.contact_email == sample_demande.contact_email
        assert result.justification == sample_demande.justification
        assert result.user_email == sample_demande.user.email
        assert result.op_nom == sample_demande.organisme_public.nom
        assert result.processed_by_email is None
