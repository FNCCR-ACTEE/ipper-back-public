"""Toolbox routes about the acting account."""

from fastapi import APIRouter

from app.schemas.user import UserResponse
from app.services.authorization import authorize_authenticated


router = APIRouter(prefix="/compte", tags=["compte"])


@router.get(
    "",
    operation_id="mon_compte",
    response_model=UserResponse,
    summary="Compte IPPER au nom duquel le MCP agit",
    description=(
        "Renvoie le compte IPPER lié à la clé MCP utilisée : nom, email, statut "
        "et rôles (clé = SIREN de l'organisme public, ou « global » pour un rôle "
        "sur toute la plateforme). À appeler en premier pour savoir au nom de qui "
        "les actions sont faites et ce qu'elles permettent : ipper_editor lit et "
        "gère les équipes, ipper_admin peut en plus créer et modifier des données."
    ),
)
async def get_my_account(
    current_user: UserResponse = authorize_authenticated(),
) -> UserResponse:
    return current_user
