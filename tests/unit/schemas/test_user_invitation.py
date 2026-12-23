"""Tests unitaires pour les schémas d'invitation utilisateur."""

from pydantic import ValidationError
import pytest

from app.schemas.user_invitation import (
    UserInvitationBatchCreate,
    UserInvitationBatchResponse,
    UserInvitationCreate,
)


class TestUserInvitationCreate:
    """Tests pour le schéma UserInvitationCreate."""

    def test_valid_email(self):
        """
        GIVEN un email valide
        WHEN je crée un UserInvitationCreate
        THEN l'invitation est créée avec succès
        """
        # GIVEN
        valid_email = "marie.dupont@exemple.fr"

        # WHEN
        invitation = UserInvitationCreate(email=valid_email)

        # THEN
        assert invitation.email == valid_email

    def test_invalid_email_raises_validation_error(self):
        """
        GIVEN un email invalide
        WHEN je crée un UserInvitationCreate
        THEN une ValidationError est levée
        """
        # GIVEN
        invalid_email = "not-an-email"

        # WHEN / THEN
        with pytest.raises(ValidationError):
            UserInvitationCreate(email=invalid_email)

    def test_empty_email_raises_validation_error(self):
        """
        GIVEN un email vide
        WHEN je crée un UserInvitationCreate
        THEN une ValidationError est levée
        """
        # GIVEN
        empty_email = ""

        # WHEN / THEN
        with pytest.raises(ValidationError):
            UserInvitationCreate(email=empty_email)


class TestUserInvitationCreateSchemaExample:
    """Tests pour valider que l'exemple dans le schema est correct."""

    def test_example_is_valid(self):
        """
        GIVEN l'exemple du json_schema_extra
        WHEN je crée un UserInvitationCreate avec ces données
        THEN toutes les validations passent et les données sont correctes
        """
        # GIVEN - Données de l'exemple du schéma
        example_data = {
            "email": "m.dupont@fnccr.asso.fr",
        }

        # WHEN
        invitation = UserInvitationCreate(**example_data)

        # THEN
        assert invitation.email == example_data["email"]


class TestUserInvitationBatchCreate:
    """Tests pour le schéma UserInvitationBatchCreate."""

    def test_batch_create_valid(self):
        """
        GIVEN une liste d'emails valides
        WHEN je crée un UserInvitationBatchCreate
        THEN tous les emails sont acceptés
        """
        # GIVEN
        emails = ["user1@example.com", "user2@example.com"]

        # WHEN
        batch = UserInvitationBatchCreate(emails=emails)

        # THEN
        assert len(batch.emails) == 2
        assert batch.emails[0] == "user1@example.com"
        assert batch.emails[1] == "user2@example.com"

    def test_batch_create_empty_list(self):
        """
        GIVEN une liste vide d'emails
        WHEN je crée un UserInvitationBatchCreate
        THEN la création est acceptée
        """
        # GIVEN/WHEN
        batch = UserInvitationBatchCreate(emails=[])

        # THEN
        assert len(batch.emails) == 0

    def test_batch_create_with_invalid_email_fails(self):
        """
        GIVEN une liste d'emails avec un email invalide
        WHEN je crée un UserInvitationBatchCreate
        THEN une ValidationError est levée
        """
        # GIVEN
        emails = ["user1@example.com", "invalid-email"]

        # WHEN/THEN
        with pytest.raises(ValidationError):
            UserInvitationBatchCreate(emails=emails)

    def test_batch_create_single_email(self):
        """
        GIVEN une liste avec un seul email
        WHEN je crée un UserInvitationBatchCreate
        THEN l'email est accepté
        """
        # GIVEN
        emails = ["single@example.com"]

        # WHEN
        batch = UserInvitationBatchCreate(emails=emails)

        # THEN
        assert len(batch.emails) == 1
        assert batch.emails[0] == "single@example.com"


class TestUserInvitationBatchResponse:
    """Tests pour le schéma UserInvitationBatchResponse."""

    def test_batch_response_all_queued(self):
        """
        GIVEN tous les emails mis en file
        WHEN je crée un UserInvitationBatchResponse
        THEN les compteurs reflètent la mise en file complète
        """
        # GIVEN/WHEN
        response = UserInvitationBatchResponse(total=3, queued=3)

        # THEN
        assert response.total == 3
        assert response.queued == 3

    def test_batch_response_partially_queued(self):
        """
        GIVEN un job refusé par la file
        WHEN je crée un UserInvitationBatchResponse
        THEN queued est inférieur à total
        """
        # GIVEN/WHEN
        response = UserInvitationBatchResponse(total=3, queued=2)

        # THEN
        assert response.total == 3
        assert response.queued == 2

    def test_batch_response_empty_list(self):
        """
        GIVEN une liste vide d'emails
        WHEN je crée un UserInvitationBatchResponse
        THEN les compteurs sont à zéro
        """
        # GIVEN/WHEN
        response = UserInvitationBatchResponse(total=0, queued=0)

        # THEN
        assert response.total == 0
        assert response.queued == 0
