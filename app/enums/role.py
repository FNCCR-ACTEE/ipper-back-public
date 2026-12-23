import enum

from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum


class RoleEnum(str, enum.Enum):
    """Predefined roles for user authorization.

    Each role maps to a fixed set of permissions per module
    defined in PERMISSIONS_BY_ROLE below.

    Stored as VARCHAR(50) in DB with CHECK constraint.
    Inherits from str for direct JSON serialization.
    """

    reader = "reader"
    editor = "editor"
    editor_sites_pdl = "editor_sites_pdl"
    editor_eclairage_pdl = "editor_eclairage_pdl"
    editor_vehicules = "editor_vehicules"
    editor_sites_pdl_eclairage = "editor_sites_pdl_eclairage"
    editor_sites_pdl_vehicules = "editor_sites_pdl_vehicules"
    admin = "admin"
    ipper_editor = "ipper_editor"
    ipper_admin = "ipper_admin"


# Shorthand aliases for readability
_READ = PermissionEnum.read
_WRITE = PermissionEnum.write
_DELETE = PermissionEnum.delete

# Permission matrix: role -> module -> set of allowed permissions.
# Empty set {} = no access (explicit denial).
# N/A permissions (e.g., delete on eclairage) are simply not included in the set.
PERMISSIONS_BY_ROLE: dict[RoleEnum, dict[ModuleEnum, set[PermissionEnum]]] = {
    # LECTEUR: read on operational modules only
    RoleEnum.reader: {
        ModuleEnum.sites_batiments: {_READ},
        ModuleEnum.energies_pdl: {_READ},
        ModuleEnum.eclairage_public: {_READ},
        ModuleEnum.flotte_vehicules: {_READ},
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR (base): read+write+delete on all operational modules
    RoleEnum.editor: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ, _WRITE},  # delete N/A
        ModuleEnum.flotte_vehicules: {_READ, _WRITE},  # delete N/A
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR SITES + PDL
    RoleEnum.editor_sites_pdl: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ},
        ModuleEnum.flotte_vehicules: {_READ},
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR ECLAIRAGE PUBLIC + PDL
    RoleEnum.editor_eclairage_pdl: {
        ModuleEnum.sites_batiments: {_READ},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ, _WRITE},  # delete N/A
        ModuleEnum.flotte_vehicules: {_READ},
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR VEHICULES
    RoleEnum.editor_vehicules: {
        ModuleEnum.sites_batiments: {_READ},
        ModuleEnum.energies_pdl: {_READ},
        ModuleEnum.eclairage_public: {_READ},
        ModuleEnum.flotte_vehicules: {_READ, _WRITE},  # delete N/A
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR SITES + PDL + ECLAIRAGE
    RoleEnum.editor_sites_pdl_eclairage: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ, _WRITE},  # delete N/A
        ModuleEnum.flotte_vehicules: {_READ},
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # EDITEUR SITES + PDL + VEHICULES
    RoleEnum.editor_sites_pdl_vehicules: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ},
        ModuleEnum.flotte_vehicules: {_READ, _WRITE},  # delete N/A
        ModuleEnum.gestion_equipe: set(),
        ModuleEnum.gestion_mandats: set(),
        ModuleEnum.administration: set(),
    },
    # ADMINISTRATEUR: all permissions on everything (OP-scoped)
    RoleEnum.admin: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ, _WRITE},  # delete N/A
        ModuleEnum.flotte_vehicules: {_READ, _WRITE},  # delete N/A
        ModuleEnum.gestion_equipe: {_READ, _WRITE, _DELETE},
        ModuleEnum.gestion_mandats: {_READ, _WRITE, _DELETE},
        ModuleEnum.administration: set(),
    },
    # IPPER EDITOR (global): platform support — read audits, manage access requests
    RoleEnum.ipper_editor: {
        ModuleEnum.sites_batiments: {_READ},
        ModuleEnum.energies_pdl: {_READ},
        ModuleEnum.eclairage_public: {_READ},
        ModuleEnum.flotte_vehicules: {_READ},
        ModuleEnum.gestion_equipe: {_READ, _WRITE},
        ModuleEnum.gestion_mandats: {_READ},
        ModuleEnum.administration: {_READ, _WRITE},
    },
    # IPPER ADMIN (global): full platform admin
    RoleEnum.ipper_admin: {
        ModuleEnum.sites_batiments: {_READ, _WRITE, _DELETE},
        ModuleEnum.energies_pdl: {_READ, _WRITE, _DELETE},
        ModuleEnum.eclairage_public: {_READ, _WRITE},
        ModuleEnum.flotte_vehicules: {_READ, _WRITE},
        ModuleEnum.gestion_equipe: {_READ, _WRITE, _DELETE},
        ModuleEnum.gestion_mandats: {_READ, _WRITE, _DELETE},
        ModuleEnum.administration: {_READ, _WRITE, _DELETE},
    },
}


# Global roles: these roles are not scoped to a specific OP.
# They match ALL OPs automatically in permission checks.
# Highest privilege first.
GLOBAL_ROLES_BY_PRIVILEGE: tuple[RoleEnum, ...] = (
    RoleEnum.ipper_admin,
    RoleEnum.ipper_editor,
)
GLOBAL_ROLES: set[RoleEnum] = set(GLOBAL_ROLES_BY_PRIVILEGE)

# OP-scoped roles that can write on the sites and buildings module: the
# recipients of the adoption emails (IS-2226). The OP administrator is one of
# them, so that an administrator alone on its OP is reminded too. Readers, the
# public-lighting-only and vehicles-only editors and the global IPPER roles
# are deliberately left out.
SITE_EDITOR_ROLES: tuple[RoleEnum, ...] = (
    RoleEnum.admin,
    RoleEnum.editor,
    RoleEnum.editor_sites_pdl,
    RoleEnum.editor_sites_pdl_eclairage,
    RoleEnum.editor_sites_pdl_vehicules,
)
