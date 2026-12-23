"""Partner API key management endpoints (JWT-authenticated back-office side).

Lifecycle of partner API keys: create (secret shown once), list, detail,
update, revoke. Mounted under ``/partners/keys`` — the admin-side counterpart of
the partner sub-API (``/api/partner/*``), authenticated by JWT (not by key).

Authorization is a *complement* to the existing permission engine: routes
authenticate the user with ``current_user_dependency`` and then delegate the
"who may manage keys" decision to ``app/services/partner_permission.py``, which
reuses the untouched ``is_allowed`` engine on the ``gestion_equipe`` module.

Internal keys (no owner OP) are the super admin's: only they create and edit
them. Collectivité keys (owned by an OP, ``ownerOpId`` at creation) are minted,
listed and revoked by the owner OP's admins — or by a super admin — and are
never edited (a renewal mints a new key).
"""

import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Query, status
from fastapi.openapi.models import Example
from sqlalchemy.ext.asyncio import AsyncSession

from app.controllers.dependencies.authorization import current_user_dependency
from app.db.database import get_db
from app.enums.permission import PermissionEnum
from app.schemas.partner import (
    PartnerKeyCreate,
    PartnerKeyCreateResponse,
    PartnerKeyListParams,
    PartnerKeyListResponse,
    PartnerKeyResponse,
    PartnerKeyUpdate,
    PartnerKeyUsage,
)
from app.schemas.user import UserResponse
from app.services import (
    partner as partner_service,
    partner_permission,
)


logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/partners/keys",
    dependencies=[Depends(current_user_dependency)],
)


# --------------------------------------------------------------------------- #
# OpenAPI examples (Swagger dropdowns for the front-end developer)
# --------------------------------------------------------------------------- #

_KEY_ID = "e374f3c2-b924-4f39-9db1-53eaed8d7ab1"
_USER_ID = "bbc9f832-851c-41ab-8644-6167c2b64b02"
_OP_VINCENNES = {"siren": "219400801", "nom": "Vincennes"}
_OP_MALAKOFF = {"siren": "219200466", "nom": "Malakoff"}


def _key_example(**overrides) -> dict:
    base = {
        "id": _KEY_ID,
        "name": "Lauréat",
        "commentaire": "Clé de l'outil Lauréat, contact : ...",
        "keyPrefix": "ipper_6c8a8a6f",
        "usage": "interne",
        "portee": "tous_les_op",
        "scopes": ["sites_batiments:read", "energies_pdl:read"],
        "ops": [],
        "ownerOp": None,
        "status": "active",
        "createdByUserId": _USER_ID,
        "createdByName": "Guillaume Jasson",
        "revokedByUserId": None,
        "expiresAt": "2027-11-19T00:00:00Z",
        "revokedAt": None,
        "lastUsedAt": "2026-11-19T10:41:57.296657Z",
        "rateLimitPerMin": None,
        "createdAt": "2026-11-19T10:41:57.021702Z",
        "updatedAt": "2026-11-19T10:41:57.021702Z",
    }
    base.update(overrides)
    return base


_KEY_TOUS_LES_OP = _key_example()
_KEY_OP_CHOISIS = _key_example(
    id="7c1f3d2a-0b7e-4e3b-9d7a-2f1c5e8b9a10",
    name="SIG du syndicat X",
    commentaire=None,
    keyPrefix="ipper_1a2b3c4d",
    portee="op_choisis",
    scopes=["sites_batiments:read"],
    ops=[_OP_VINCENNES, _OP_MALAKOFF],
    expiresAt=None,
    lastUsedAt=None,
)
_KEY_COLLECTIVITE = _key_example(
    id="0f9e8d7c-6b5a-4c3d-8e2f-1a0b9c8d7e6f",
    name="Outil de suivi énergétique",
    commentaire="Prestataire Y",
    keyPrefix="ipper_9f8e7d6c",
    usage="collectivite",
    portee="op_choisis",
    scopes=["sites_batiments:read", "energies_pdl:read"],
    ops=[_OP_VINCENNES],
    ownerOp=_OP_VINCENNES,
    createdByName="Marie Dupont",
    expiresAt="2027-05-19T00:00:00Z",
)
_KEY_REVOKED = _key_example(
    id="3b2a1c0d-9e8f-4a7b-8c6d-5e4f3a2b1c0d",
    name="Ancienne clé reporting",
    status="revoked",
    revokedByUserId=_USER_ID,
    revokedAt="2026-11-19T11:02:00Z",
    expiresAt=None,
)

create_partner_key_examples: dict[str, Example] = {
    "tous_les_op": {
        "summary": "Tous les OP, 12 mois",
        "description": "Clé interne de type Lauréat : lecture sur tous les OP, "
        "présents et futurs.",
        "value": {
            "name": "Lauréat",
            "commentaire": "Clé de l'outil Lauréat, contact : ...",
            "portee": "tous_les_op",
            "opIds": [],
            "scopes": ["sites_batiments:read", "energies_pdl:read"],
            "expiresAt": "2027-11-19T00:00:00Z",
            "rateLimitPerMin": 120,
        },
    },
    "op_choisis": {
        "summary": "OP choisis, sans expiration",
        "description": "Clé interne limitée à deux OP (jamais leurs enfants). "
        "`expiresAt` null = sans expiration.",
        "value": {
            "name": "SIG du syndicat X",
            "portee": "op_choisis",
            "opIds": ["219400801", "219200466"],
            "scopes": ["sites_batiments:read"],
            "expiresAt": None,
        },
    },
    "collectivite": {
        "summary": "Clé de collectivité (admin d'OP), 6 mois",
        "description": "`ownerOpId` fait de la clé une clé de collectivité : sa "
        "portée est son OP (ni `portee` ni `opIds`), données en lecture "
        "uniquement, `expiresAt` obligatoire et au plus à 12 mois. Au-delà de "
        "10 clés actives sur l'OP : 409 PartnerKeyLimitReachedError.",
        "value": {
            "name": "Outil de suivi énergétique",
            "commentaire": "Prestataire Y",
            "ownerOpId": "219400801",
            "scopes": ["sites_batiments:read", "energies_pdl:read"],
            "expiresAt": "2027-05-19T00:00:00Z",
        },
    },
    "reporting_et_import": {
        "summary": "Statistiques + import de sites (Tous les OP obligatoire)",
        "description": "`stats:read` et `administration:write` sont refusés avec "
        "« OP choisis » (422 PartnerKeyScopeRequiresGlobalError).",
        "value": {
            "name": "Reporting partenaires",
            "portee": "tous_les_op",
            "opIds": [],
            "scopes": ["stats:read", "administration:write"],
            "expiresAt": "2027-05-19T00:00:00Z",
        },
    },
}

update_partner_key_examples: dict[str, Example] = {
    "libelle_et_commentaire": {
        "summary": "Renommer et commenter",
        "description": "Sans `portee` ni `scopes`, les droits ne changent pas.",
        "value": {"name": "Lauréat (renommée)", "commentaire": "Nouveau contact : ..."},
    },
    "nouvelle_portee": {
        "summary": "Changer la portée et les données",
        "description": "`portee` et `scopes` voyagent ensemble : l'un sans l'autre "
        "est refusé (422). L'échéance ne se modifie pas, on renouvelle.",
        "value": {
            "portee": "op_choisis",
            "opIds": ["219400801"],
            "scopes": ["sites_batiments:read"],
        },
    },
    "limite_de_debit": {
        "summary": "Relever la limite de requêtes par minute",
        "description": "Limite propre à la clé ; `null` revient à la limite par "
        "défaut de la plateforme.",
        "value": {"rateLimitPerMin": 120},
    },
}

_create_responses = {
    201: {
        "description": "Clé créée. `key` est le secret complet, montré une seule fois.",
        "content": {
            "application/json": {
                "examples": {
                    "tous_les_op": {
                        "summary": "Tous les OP",
                        "value": {
                            **_KEY_TOUS_LES_OP,
                            "lastUsedAt": None,
                            "key": "ipper_6c8a8a6f_exempleexempleexempleexempleexempleexemple",
                        },
                    },
                    "op_choisis": {
                        "summary": "OP choisis",
                        "value": {
                            **_KEY_OP_CHOISIS,
                            "key": "ipper_1a2b3c4d_exempleexempleexempleexempleexempleexemple",
                        },
                    },
                    "collectivite": {
                        "summary": "Clé de collectivité",
                        "value": {
                            **_KEY_COLLECTIVITE,
                            "lastUsedAt": None,
                            "key": "ipper_9f8e7d6c_exempleexempleexempleexempleexempleexemple",
                        },
                    },
                }
            }
        },
    },
    403: {
        "description": "Clé interne par un non super admin ; clé de collectivité "
        "sans `gestion_equipe` write sur l'OP, ou sur une donnée que l'admin ne "
        "peut pas lire"
    },
    404: {"description": "`ownerOpId` ou un des `opIds` est inconnu"},
    409: {"description": "Plafond de 10 clés actives atteint sur l'OP"},
    422: {
        "description": "Portée ou données invalides (scope inconnu, scope réservé à "
        "« Tous les OP », aucun OP choisi, aucune donnée ; clé de collectivité "
        "avec `portee`/`opIds`, scope hors lecture, sans expiration ou au-delà "
        "de 12 mois)"
    },
}

_list_responses = {
    200: {
        "description": "Clés, les plus récentes en premier",
        "content": {
            "application/json": {
                "examples": {
                    "internes": {
                        "summary": "usage=interne (super admin)",
                        "value": {
                            "items": [_KEY_TOUS_LES_OP, _KEY_OP_CHOISIS, _KEY_REVOKED],
                            "total": 3,
                            "nombreActives": 2,
                        },
                    },
                    "collectivites": {
                        "summary": "usage=collectivite ou ownerOpId=219400801",
                        "value": {
                            "items": [_KEY_COLLECTIVITE],
                            "total": 1,
                            "nombreActives": 1,
                        },
                    },
                    "vide": {
                        "summary": "Aucune clé (état vide)",
                        "value": {"items": [], "total": 0, "nombreActives": 0},
                    },
                }
            }
        },
    },
    403: {
        "description": "L'utilisateur n'administre aucun OP, ou pas celui de "
        "`ownerOpId`"
    },
}

_detail_responses = {
    200: {
        "content": {
            "application/json": {
                "examples": {
                    "interne": {"summary": "Clé interne", "value": _KEY_OP_CHOISIS},
                    "collectivite": {
                        "summary": "Clé de collectivité",
                        "value": _KEY_COLLECTIVITE,
                    },
                    "revoquee": {"summary": "Clé révoquée", "value": _KEY_REVOKED},
                }
            }
        }
    },
    403: {"description": "Clé interne vue par un admin d'OP, ou OP non administré"},
    404: {"description": "Clé introuvable"},
}

_update_responses = {
    200: {"content": {"application/json": {"example": _KEY_OP_CHOISIS}}},
    403: {"description": "Non super admin, ou clé de collectivité (jamais modifiable)"},
    404: {"description": "Clé introuvable, ou un des `opIds` inconnu"},
    422: {"description": "Portée ou données invalides"},
}

_revoke_responses = {
    200: {
        "description": "Clé révoquée (statut `revoked`, auteur et date renseignés)",
        "content": {"application/json": {"example": _KEY_REVOKED}},
    },
    403: {"description": "Clé interne vue par un admin d'OP, ou OP non administré"},
    404: {"description": "Clé introuvable"},
    409: {"description": "Clé déjà révoquée"},
}


@router.post(
    "",
    response_model=PartnerKeyCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a partner API key",
    description=(
        "Without `ownerOpId` (super admin only): an *internal* key reaching every "
        "OP or a chosen list of OPs, optionally never expiring. With `ownerOpId` "
        "(admin of that OP, `gestion_equipe` write): a *collectivité* key "
        "confined to that OP, data reads only, expiring within 12 months, at "
        "most 10 active per OP. Renewal is a creation pre-filled by the front; "
        "the previous key stays active until its own expiry. The full secret "
        "key is returned **once** and is never retrievable again."
    ),
    responses=_create_responses,
)
async def create_partner_key(
    payload: Annotated[
        PartnerKeyCreate, Body(openapi_examples=create_partner_key_examples)
    ],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerKeyCreateResponse:
    partner_permission.assert_can_create_key(
        current_user, payload.owner_op_id, payload.scopes
    )
    return await partner_service.create_partner_key(
        db=db, data=payload, created_by_user_id=current_user.id
    )


@router.get(
    "",
    response_model=PartnerKeyListResponse,
    summary="List partner API keys",
    description=(
        "List keys (metadata only — no secret), newest first. A super admin "
        "sees every key and may filter by `usage`; an OP admin only sees the "
        "collectivité keys owned by the OPs they administer. `ownerOpId` "
        "narrows to one OP (the « Accès distants » tab). `nombreActives` "
        "counts the active keys of the same usage/ownership, filters aside."
    ),
    responses=_list_responses,
)
async def list_partner_keys(
    params: Annotated[PartnerKeyListParams, Query()],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerKeyListResponse:
    # Internal keys are super admin territory: an explicit usage=interne by
    # anyone else is refused rather than silently turned into collectivité
    # (usage=interne combined with ownerOpId is already a 422 at validation).
    if params.usage is PartnerKeyUsage.interne:
        partner_permission.assert_super_admin(current_user)
    usage = params.usage
    if params.owner_op_id is not None:
        partner_permission.assert_can_list_keys_of_op(current_user, params.owner_op_id)
        owner_op_ids: list[str] | None = [params.owner_op_id]
        usage = PartnerKeyUsage.collectivite
    else:
        owner_op_ids = partner_permission.manageable_owner_op_ids(current_user)
        if owner_op_ids is not None:
            usage = PartnerKeyUsage.collectivite
    return await partner_service.list_partner_keys(
        db=db,
        usage=usage,
        owner_op_ids=owner_op_ids,
        q=params.q,
        actives_only=params.actives_only,
    )


@router.get(
    "/{partner_key_id}",
    response_model=PartnerKeyResponse,
    summary="Get a partner API key",
    description="Retrieve a single partner API key by id (metadata only — no secret).",
    responses=_detail_responses,
)
async def get_partner_key(
    partner_key_id: UUID,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerKeyResponse:
    partner = await partner_service.get_partner_key_or_404(db, partner_key_id)
    partner_permission.assert_can_manage_key(current_user, partner, PermissionEnum.read)
    return partner_service.to_response(partner)


@router.patch(
    "/{partner_key_id}",
    response_model=PartnerKeyResponse,
    summary="Update an internal partner API key",
    description=(
        "Super admin only, internal keys only. Update the label, the comment, "
        "the reach and the scopes. The expiry is not editable (renew the key) "
        "and the secret never changes."
    ),
    responses=_update_responses,
)
async def update_partner_key(
    partner_key_id: UUID,
    payload: Annotated[
        PartnerKeyUpdate, Body(openapi_examples=update_partner_key_examples)
    ],
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerKeyResponse:
    partner = await partner_service.get_partner_key_or_404(db, partner_key_id)
    partner_permission.assert_can_manage_key(
        current_user, partner, PermissionEnum.write
    )
    return await partner_service.update_partner_key(
        db=db, partner=partner, data=payload
    )


@router.post(
    "/{partner_key_id}/revoke",
    response_model=PartnerKeyResponse,
    summary="Revoke a partner API key",
    description=(
        "Revoke a key: immediate (the next partner call gets a 401) and "
        "irreversible. Allowed to a super admin on any key, and to the owner "
        "OP's admins on a collectivité key."
    ),
    responses=_revoke_responses,
)
async def revoke_partner_key(
    partner_key_id: UUID,
    current_user: UserResponse = Depends(current_user_dependency),
    db: AsyncSession = Depends(get_db),
) -> PartnerKeyResponse:
    partner = await partner_service.get_partner_key_or_404(db, partner_key_id)
    partner_permission.assert_can_manage_key(
        current_user, partner, PermissionEnum.delete
    )
    return await partner_service.revoke_partner_key(
        db=db, partner=partner, revoked_by_user_id=current_user.id
    )
