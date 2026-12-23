from typing import Literal
from uuid import UUID

from pydantic import (
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from app.enums.role import GLOBAL_ROLES, RoleEnum
from app.enums.type_op import TypeOpEnum
from app.schemas.base import APIModel, Siren9
from app.schemas.organisme_public import OrganismePublicDetailResponse


class UserRoleBase(APIModel):
    """Schéma de base pour un rôle utilisateur (sans détails OP)."""

    user_id: UUID
    op_id: str | None = None
    role: RoleEnum
    is_inherited: bool = False


class UserRoleCreate(APIModel):
    """Schéma pour la création d'un rôle utilisateur."""

    op_id: str | None = None
    role: RoleEnum

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "opId": "219400801",
                "role": "admin",
            }
        }
    )


class UserRoleUpdate(APIModel):
    """Schéma pour la mise à jour d'un rôle utilisateur."""

    role: RoleEnum

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "role": "editor",
            }
        }
    )


class UserRoleDetailResponse(APIModel):
    """Slim role detail for dict-based roles response.

    Key is opId or 'global' — no user_id/op_id (redundant).
    """

    role: RoleEnum
    is_inherited: bool = False
    op_detail: OrganismePublicDetailResponse | None = None


class OrganismePublicWithRoleResponse(APIModel):
    """Schéma pour un OP avec son rôle (utilisé dans la structure hiérarchique)."""

    id: str
    nom: str
    type_op: TypeOpEnum
    role: RoleEnum
    is_inherited: bool = False

    model_config = ConfigDict(from_attributes=True)


class OrganismePublicTreeNode(OrganismePublicWithRoleResponse):
    """Schéma pour un OP avec son rôle et ses enfants dans une structure top-down.

    Structure arborescente où les parents contiennent leurs enfants.
    """

    children: list[OrganismePublicTreeNode] = []

    model_config = ConfigDict(from_attributes=True)


class UserRolesListParams(APIModel):
    """Query parameters for GET /user-roles/mine."""

    parents_only: bool = Field(
        default=True, description="Only return direct roles (exclude inherited)"
    )
    response_format: Literal["flat", "tree"] = Field(
        default="flat",
        description="Response format: 'flat' (list) or 'tree' (OP hierarchy)",
    )
    child_under_first_parent_only: bool = Field(
        default=True,
        description=(
            "Tree format only. When True (default), an OP with several parents "
            "in scope is attached only to its first parent. When False, the OP "
            "is attached under every parent it has in scope (true n-n / DAG), "
            "which may duplicate it in the tree."
        ),
    )


class UserRolesListParamsWithUserId(UserRolesListParams):
    """Query parameters for GET /user-roles (with userId)."""

    user_id: UUID = Field(..., description="User UUID to filter roles")


class UserRolesFlatResponse(APIModel):
    """Flat list response for user roles."""

    user_id: UUID
    roles: list[UserRoleBase]


class UserRolesResponse(APIModel):
    """Schéma de réponse avec structure arborescente top-down des OP.

    Les OP sont organisés en arbre : parents → enfants.
    Seuls les OP racines (sans parent dans la liste) sont à la racine de `organismes`.
    """

    user_id: UUID
    organismes: list[OrganismePublicTreeNode]


class RoleAssignmentRequest(APIModel):
    """Schema pour un choix de rôle pour un organisme public ou global."""

    op_id: Siren9 | None = None
    role: RoleEnum
    cascade_to_descendants: bool = Field(
        default=True,
        description="Propagate to OP descendants (default true, ignored for global roles)",
    )

    @model_validator(mode="after")
    def validate_role_op_coherence(self) -> RoleAssignmentRequest:
        """Global roles must not have opId; OP roles require one."""
        if self.role in GLOBAL_ROLES and self.op_id is not None:
            raise ValueError(f"Global role '{self.role.value}' must not have an opId")
        if self.role not in GLOBAL_ROLES and self.op_id is None:
            raise ValueError(f"OP-scoped role '{self.role.value}' requires an opId")
        return self

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {"opId": "219400801", "role": "admin"},
                {"opId": "219200466", "role": "editor", "cascadeToDescendants": False},
                {"role": "ipper_admin"},
            ]
        }
    )


class UserRoleFirstConnectionRequest(APIModel):
    """Schéma pour la première connexion avec un seul choix de rôle.

    IMPORTANT: Contrairement au batch, first-connection n'accepte qu'UN SEUL RoleAssignmentRequest.
    Le SIREN de l'OP doit correspondre au SIRET ProConnect de l'utilisateur.
    """

    role_choice: RoleAssignmentRequest
    cgu_accepted: bool = Field(
        default=False, description="L'utilisateur a accepté les CGU"
    )

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "roleChoice": {"opId": "219400012", "role": "admin"},
                    "cguAccepted": True,
                }
            ]
        }
    )


class PermissionsMatrixResponse(APIModel):
    """Static permissions matrix: all roles with their module permissions."""

    roles: dict[str, dict[str, list[str]]]
    modules: list[str]
    permissions: list[str]


class UserRoleBatchUpdate(APIModel):
    """Schéma pour le batch assignment avec choix de rôles."""

    role_choices: list[RoleAssignmentRequest]

    @field_validator("role_choices")
    @classmethod
    def non_empty(cls, v: list[RoleAssignmentRequest]) -> list[RoleAssignmentRequest]:
        """Au moins un choix de rôle est requis."""
        if not v:
            raise ValueError("Au moins un choix de rôle est requis")
        return v

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "roleChoices": [
                        {"opId": "219400012", "role": "admin"},
                        {"opId": "219400023", "role": "editor"},
                        {"opId": "130025265", "role": "admin"},
                    ]
                }
            ]
        }
    )


class UserRoleSyncRequest(APIModel):
    """Declarative role sync payload — the complete desired state."""

    roles: list[RoleAssignmentRequest] = Field(default_factory=list)

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "roles": [
                        {"opId": "219400012", "role": "admin"},
                        {
                            "opId": "219400023",
                            "role": "editor",
                            "cascadeToDescendants": False,
                        },
                        {"role": "ipper_admin"},
                    ]
                }
            ]
        }
    )


class UserRoleSyncResponse(APIModel):
    """Response for declarative role sync with diff counts."""

    user_id: UUID
    inserted: int
    updated: int
    deleted: int
    unchanged: int
    total: int
    roles: dict[str, UserRoleDetailResponse] = Field(
        default_factory=dict,
        description="Updated roles dict (same format as UserResponse.roles)",
    )
