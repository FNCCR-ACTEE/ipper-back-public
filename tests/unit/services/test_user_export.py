"""Unit tests for the users export row builder.

Focused on the login counter column added by IS-1752, plus the invariants of
the export structure it relies on (header presence and position).
"""

from app.constants.user_export import (
    EXPORT_HEADERS,
    HEADER_DERNIERE_CONNEXION,
    HEADER_NOMBRE_CONNEXIONS,
)
from app.models.user import User
from app.services.user_export import build_export_rows


def _user(**overrides) -> User:
    """Build a detached User with the attributes the row builder reads."""
    defaults = {
        "nom": "Dupont",
        "prenom": "Martin",
        "email": "martin.dupont@test.fr",
        "proconnect_siret": None,
        "api_entreprise_nom": None,
        "api_entreprise_statut": None,
        "is_active": True,
        "is_pending": False,
        "cgu_accepted_at": None,
        "created_at": None,
        "updated_at": None,
        "nombre_connexions": 0,
        "roles": [],
    }
    return User(**{**defaults, **overrides})


class TestNombreConnexionsHeader:
    """The export structure exposes the login counter column."""

    def test_header_is_part_of_the_export(self):
        """GIVEN the users export headers
        WHEN inspecting them
        THEN "Nombre de connexions" is one of the exported columns
        """
        assert HEADER_NOMBRE_CONNEXIONS in EXPORT_HEADERS

    def test_header_follows_the_last_login_column(self):
        """GIVEN the users export headers
        WHEN locating the login-related columns
        THEN the counter sits right after "Dernière connexion"
        """
        derniere_connexion_index = EXPORT_HEADERS.index(HEADER_DERNIERE_CONNEXION)

        assert EXPORT_HEADERS[derniere_connexion_index + 1] == HEADER_NOMBRE_CONNEXIONS


class TestNombreConnexionsValue:
    """The row builder reports the persistent counter as a raw number."""

    def test_counter_is_exported_as_a_number(self):
        """GIVEN a user having logged in 5 times
        WHEN building the export rows
        THEN the counter column holds the integer 5
        """
        rows = build_export_rows([(_user(nombre_connexions=5), None)])

        assert rows[0][HEADER_NOMBRE_CONNEXIONS] == 5

    def test_user_never_logged_in_exports_zero(self):
        """GIVEN a user who never logged in
        WHEN building the export rows
        THEN the counter column holds 0, not None
        """
        rows = build_export_rows([(_user(nombre_connexions=0), None)])

        assert rows[0][HEADER_NOMBRE_CONNEXIONS] == 0

    def test_counter_is_independent_of_last_login(self):
        """GIVEN a user whose sessions were purged (no last login date)
        WHEN building the export rows
        THEN the persistent counter still reports its own value
        """
        rows = build_export_rows([(_user(nombre_connexions=42), None)])

        assert rows[0][HEADER_DERNIERE_CONNEXION] is None
        assert rows[0][HEADER_NOMBRE_CONNEXIONS] == 42
