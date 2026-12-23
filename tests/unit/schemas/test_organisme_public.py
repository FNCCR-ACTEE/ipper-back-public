"""Tests unitaires pour les schémas OrganismePublic et validation SIREN"""

from pydantic import ValidationError
import pytest

from app.enums.type_op import TypeOpEnum
from app.schemas.organisme_public import OrganismePublicResponse


class TestSirenValidation:
    """Tests de validation du SIREN"""

    def test_siren_valid_9_digits(self):
        """
        GIVEN un SIREN valide avec exactement 9 chiffres
        WHEN je crée un OrganismePublicResponse
        THEN le SIREN est accepté sans modification
        """
        # GIVEN
        valid_siren = "123456789"

        # WHEN
        request = OrganismePublicResponse(
            id=valid_siren,
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=valid_siren,
        )

        # THEN
        assert request.siren == valid_siren
        assert request.id == valid_siren

    def test_siren_with_spaces_cleaned(self):
        """
        GIVEN un SIREN avec des espaces
        WHEN je crée un OrganismePublicResponse
        THEN les espaces sont supprimés et le SIREN est valide
        """
        # GIVEN
        siren_with_spaces = "784 383 304"
        expected_clean_siren = "784383304"

        # WHEN
        request = OrganismePublicResponse(
            id=expected_clean_siren,
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=siren_with_spaces,
        )

        # THEN
        assert request.siren == expected_clean_siren

    def test_siren_empty_string_is_normalized_to_none(self):
        """
        GIVEN un SIREN vide
        WHEN je crée un OrganismePublicResponse
        THEN la chaîne vide est normalisée en None
              (un seul format pour l'absence de SIREN)
        """
        # GIVEN
        empty_siren = ""

        # WHEN
        request = OrganismePublicResponse(
            id=empty_siren,
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=empty_siren,
        )

        # THEN
        assert request.siren is None

    def test_siren_none_accepted(self):
        """
        GIVEN un SIREN None (optionnel)
        WHEN je crée un OrganismePublicResponse
        THEN None est accepté
        """
        # GIVEN - None est implicite

        # WHEN
        request = OrganismePublicResponse(
            id="",
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=None,
        )

        # THEN
        assert request.siren is None

    def test_siren_too_short_fails(self):
        """
        GIVEN un SIREN avec moins de 9 chiffres
        WHEN je crée un OrganismePublicResponse
        THEN une ValidationError porte le code value_error.siren_format
        """
        # GIVEN
        invalid_siren = "12345678"  # 8 chiffres

        # WHEN / THEN
        with pytest.raises(ValidationError, match="9 chiffres"):
            OrganismePublicResponse(
                id=invalid_siren,
                nom="Test Organisme",
                type_op=TypeOpEnum.commune,
                siren=invalid_siren,
            )

    def test_siren_too_long_fails(self):
        """
        GIVEN un SIREN avec plus de 9 chiffres
        WHEN je crée un OrganismePublicResponse
        THEN une ValidationError porte le code value_error.siren_format
        """
        # GIVEN
        invalid_siren = "1234567890"  # 10 chiffres

        # WHEN / THEN
        with pytest.raises(ValidationError, match="9 chiffres"):
            OrganismePublicResponse(
                id=invalid_siren,
                nom="Test Organisme",
                type_op=TypeOpEnum.commune,
                siren=invalid_siren,
            )

    def test_siren_with_letters_fails(self):
        """
        GIVEN un SIREN contenant des lettres
        WHEN je crée un OrganismePublicResponse
        THEN une ValidationError porte le code value_error.siren_format
        """
        # GIVEN
        invalid_siren = "12345678A"  # pragma: allowlist secret

        # WHEN / THEN
        with pytest.raises(ValidationError, match="9 chiffres"):
            OrganismePublicResponse(
                id=invalid_siren,
                nom="Test Organisme",
                type_op=TypeOpEnum.commune,
                siren=invalid_siren,
            )

    def test_siren_with_special_chars_fails(self):
        """
        GIVEN un SIREN avec des caractères spéciaux
        WHEN je crée un OrganismePublicResponse
        THEN une ValidationError porte le code value_error.siren_format
        """
        # GIVEN
        invalid_siren = "123-456-789"

        # WHEN / THEN
        with pytest.raises(ValidationError, match="9 chiffres"):
            OrganismePublicResponse(
                id=invalid_siren,
                nom="Test Organisme",
                type_op=TypeOpEnum.commune,
                siren=invalid_siren,
            )

    def test_siren_u_plus_8_digits_accepted_temporary_fix(self):
        """
        GIVEN un SIREN au format "U" + 8 chiffres (fix temporaire)
        WHEN je crée un OrganismePublicResponse
        THEN le SIREN est accepté

        Note: Ce format est actuellement valide comme fix temporaire
        pour débloquer les utilisateurs avec des données incorrectes.
        """
        # GIVEN
        temporary_format_siren = "U12345678"

        # WHEN
        request = OrganismePublicResponse(
            id=temporary_format_siren,
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=temporary_format_siren,
        )

        # THEN
        assert request.siren == temporary_format_siren

    def test_siren_u_plus_8_digits_case_insensitive(self):
        """
        GIVEN un SIREN au format "u" + 8 chiffres (minuscule)
        WHEN je crée un OrganismePublicResponse
        THEN le SIREN est accepté (insensible à la casse)
        """
        # GIVEN
        lowercase_u_siren = "u98765432"

        # WHEN
        request = OrganismePublicResponse(
            id=lowercase_u_siren,
            nom="Test Organisme",
            type_op=TypeOpEnum.commune,
            siren=lowercase_u_siren,
        )

        # THEN
        assert request.siren == lowercase_u_siren
