"""Unit tests guarding the module used for partner-key management authorization.

Partner-key management reuses the ``gestion_equipe`` module rather than a
dedicated ``gestion_cles_api`` one, so the front-end permissions matrix stays
unchanged (no new module surfaces in ``/user-permissions/matrix``). These tests
lock that decision in place.
"""

from app.controllers.v1.routes.user_permission import _build_permissions_matrix
from app.enums.module import ModuleEnum


class TestPermissionsMatrixModules:
    def test_gestion_cles_api_module_is_gone(self):
        """GIVEN the module enum
        WHEN it is enumerated
        THEN no dedicated ``gestion_cles_api`` module exists (front impact avoided)
        """
        assert "gestion_cles_api" not in {m.value for m in ModuleEnum}

    def test_matrix_does_not_expose_gestion_cles_api(self):
        """GIVEN the permissions matrix served to the front-end
        WHEN it is built
        THEN it exposes neither a ``gestionClesApi`` module nor any role carrying it
        """
        matrix = _build_permissions_matrix()

        assert "gestionClesApi" not in matrix.modules
        assert all(
            "gestionClesApi" not in role_perms for role_perms in matrix.roles.values()
        )

    def test_gestion_equipe_grants_key_management_rights(self):
        """GIVEN the roles that may manage partner keys
        WHEN their gestion_equipe permissions are read
        THEN OP admin and the global IPPER roles hold write on gestion_equipe
        """
        matrix = _build_permissions_matrix()

        assert "write" in matrix.roles["admin"]["gestionEquipe"]
        assert "write" in matrix.roles["ipper_editor"]["gestionEquipe"]
        assert "write" in matrix.roles["ipper_admin"]["gestionEquipe"]
        # A plain reader must not be able to manage keys.
        assert matrix.roles["reader"]["gestionEquipe"] == []
