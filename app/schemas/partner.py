"""Pydantic schemas for partner API keys.

Two layers of representation coexist:

- **Internally** (auth dependency, scope rows), rights are a **mapping**
  ``{opId | "global": [scopes]}`` — the API-key analogue of
  ``UserResponse.roles`` (``{opId | "global": role}``). Each scope is a
  fine-grained ``"<module>:<permission>"`` string (GitHub fine-grained PAT
  style); only the scopes actually consumed by the partner sub-API are
  assignable — see :data:`PARTNER_ALLOWED_SCOPES`. A few scopes only make sense
  on the ``"global"`` entry (see :data:`GLOBAL_ONLY_SCOPES`).
- **On the management API** (back-office screens), a key is described flat: a
  ``portee`` (every OP, or a chosen list of OPs), the list of ``scopes`` it
  grants on that reach, and for an OP key its ``owner_op``. The mapping is
  rebuilt by :meth:`PartnerKeyCreate.to_scope_map`.

The plaintext key only ever appears in :class:`PartnerKeyCreateResponse`,
returned once at creation.
"""

from datetime import UTC, datetime, timedelta
from enum import Enum
from uuid import UUID

from pydantic import ConfigDict, Field, field_validator, model_validator

from app.core.constants import PARTNER_KEY_MAX_VALIDITY_DAYS
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.exceptions.partner import (
    PartnerKeyCollectiviteScopeError,
    PartnerKeyInvalidScopeError,
    PartnerKeyScopeRequiresGlobalError,
)
from app.schemas.base import APIModel, NonBlankSafeText, SafeTextOptional


# Key of the mapping entry that grants a scope on every OP (LV2 aggregator).
GLOBAL_SCOPE_KEY = "global"


def _scope(module: ModuleEnum, permission: PermissionEnum) -> str:
    return f"{module.value}:{permission.value}"


# Read scopes on the data surface — the only scopes a *collectivité* key (minted
# by an OP admin for its own tools) may carry.
COLLECTIVITE_ALLOWED_SCOPES: frozenset[str] = frozenset(
    {
        _scope(ModuleEnum.sites_batiments, PermissionEnum.read),
        _scope(ModuleEnum.energies_pdl, PermissionEnum.read),
        _scope(ModuleEnum.flotte_vehicules, PermissionEnum.read),
        _scope(ModuleEnum.eclairage_public, PermissionEnum.read),
    }
)

# Every scope a partner key may be granted: the data reads above plus, for
# internal keys only, the platform-wide statistics and the site import (the one
# write scope). Granting anything the partner API does not consume would be
# dead, misleading privilege.
PARTNER_ALLOWED_SCOPES: frozenset[str] = COLLECTIVITE_ALLOWED_SCOPES | frozenset(
    {
        _scope(ModuleEnum.stats, PermissionEnum.read),
        _scope(ModuleEnum.administration, PermissionEnum.write),
    }
)

# Scopes that are only meaningful on the ``"global"`` entry (portée « Tous les
# OP »): the partner routes consuming them act platform-wide (the site import
# replaces the data of every OP present in the file, the usage statistics
# aggregate every OP), so a per-OP entry would be dead privilege — and would
# let an OP admin mint a scope that looks broader than what the key can do.
GLOBAL_ONLY_SCOPES: frozenset[str] = frozenset(
    {
        _scope(ModuleEnum.administration, PermissionEnum.write),
        _scope(ModuleEnum.stats, PermissionEnum.read),
    }
)


class PartnerKeyStatus(str, Enum):
    """Derived lifecycle status of a key."""

    active = "active"
    expired = "expired"
    revoked = "revoked"


class PartnerKeyUsage(str, Enum):
    """Which side of the house owns the key."""

    interne = "interne"  # minted by the IPPER team (owner_op_id NULL)
    collectivite = "collectivite"  # minted by an OP admin for its own OP


class PartnerKeyPortee(str, Enum):
    """Territory reach of a key."""

    tous_les_op = "tous_les_op"  # one "global" entry → every OP, present and future
    op_choisis = "op_choisis"  # the listed OPs only, never their descendants


class PartnerKeyOpSimple(APIModel):
    """An OP as shown on a key: SIREN and name."""

    siren: str
    nom: str


def _validate_scopes_list(scopes: list[str]) -> list[str]:
    """Reject unknown scopes, de-duplicate preserving order, require ≥ 1."""
    cleaned: list[str] = []
    for scope in scopes:
        if scope not in PARTNER_ALLOWED_SCOPES:
            raise PartnerKeyInvalidScopeError(scope)
        if scope not in cleaned:
            cleaned.append(scope)
    if not cleaned:
        raise ValueError("au moins une donnée accessible doit être choisie")
    return cleaned


def _check_portee(
    portee: PartnerKeyPortee, op_ids: list[str], scopes: list[str]
) -> None:
    """Cross-field rules shared by creation and update.

    - « OP choisis » needs at least one OP; « Tous les OP » must not list any.
    - :data:`GLOBAL_ONLY_SCOPES` (statistics, site import) require « Tous les OP ».
    """
    if portee is PartnerKeyPortee.op_choisis and not op_ids:
        raise ValueError("la portée « OP choisis » requiert au moins un OP")
    if portee is PartnerKeyPortee.tous_les_op and op_ids:
        raise ValueError("la portée « Tous les OP » n'accepte pas de liste d'OP")
    if portee is PartnerKeyPortee.op_choisis:
        for scope in scopes:
            if scope in GLOBAL_ONLY_SCOPES:
                raise PartnerKeyScopeRequiresGlobalError(scope)


def _check_collectivite(
    portee: PartnerKeyPortee | None,
    op_ids: list[str],
    scopes: list[str],
    expires_at: datetime | None,
) -> None:
    """Cross-field rules of a collectivité key (its reach *is* its owner OP).

    - no ``portee`` / ``op_ids``: the reach is implied by the owner OP;
    - data read scopes only (:data:`COLLECTIVITE_ALLOWED_SCOPES`);
    - a mandatory expiry, in the future and at most twelve months away.
    """
    if portee is not None or op_ids:
        raise ValueError(
            "portee et opIds n'ont pas lieu d'être pour une clé de collectivité : "
            "sa portée est son OP propriétaire"
        )
    for scope in scopes:
        if scope not in COLLECTIVITE_ALLOWED_SCOPES:
            raise PartnerKeyCollectiviteScopeError(scope)
    if expires_at is None:
        raise ValueError("une clé de collectivité doit avoir une date d'expiration")
    _check_expiry_in_future(expires_at)
    if expires_at > datetime.now(UTC) + timedelta(days=PARTNER_KEY_MAX_VALIDITY_DAYS):
        raise ValueError("la date d'expiration est au plus à 12 mois")


def _check_expiry_in_future(expires_at: datetime | None) -> None:
    """An expiry, when given, must not already be past (a key born expired is
    useless and only clutters the list)."""
    if expires_at is not None and expires_at <= datetime.now(UTC):
        raise ValueError("la date d'expiration doit être dans le futur")


def build_scope_map_from_reach(
    portee: PartnerKeyPortee, op_ids: list[str], scopes: list[str]
) -> dict[str, list[str]]:
    """Rebuild the internal ``{opId | "global": [scopes]}`` mapping."""
    if portee is PartnerKeyPortee.tous_les_op:
        return {GLOBAL_SCOPE_KEY: list(scopes)}
    return {op_id: list(scopes) for op_id in op_ids}


class PartnerKeyCreate(APIModel):
    """Creation (and renewal, which is a creation pre-filled by the front).

    Two shapes share the payload, told apart by ``owner_op_id``:

    - **internal key** (``owner_op_id`` null, super admin): ``portee`` is
      required and ``expires_at`` may be null (never expires);
    - **collectivité key** (``owner_op_id`` set, OP admin): the reach *is* the
      owner OP, so ``portee`` and ``op_ids`` are omitted; only data read scopes
      are accepted; ``expires_at`` is mandatory, in the future and at most
      twelve months away (the front offers 3, 6 or 12 months).
    """

    name: NonBlankSafeText = Field(description="Human label for the key.")
    commentaire: SafeTextOptional = Field(
        default=None,
        description="Free text for the key managers; never shown to the partner.",
    )
    owner_op_id: str | None = Field(
        default=None,
        description=(
            "SIREN of the owner OP for a *collectivité* key, minted by an admin "
            "of that OP and confined to it. Null for an internal key (super "
            "admin only)."
        ),
    )
    portee: PartnerKeyPortee | None = Field(
        default=None,
        description=(
            'Internal keys only. "tous_les_op" grants the scopes on every OP, '
            'present and future; "op_choisis" grants them on `opIds` only, never '
            "on their descendants. Omit for a collectivité key."
        ),
    )
    op_ids: list[str] = Field(
        default_factory=list,
        description='SIREN of the covered OPs. Required with "op_choisis", '
        'must be empty with "tous_les_op" or with `ownerOpId`.',
    )
    scopes: list[str] = Field(
        description=(
            "Scopes granted on the reach, as `<module>:<permission>` strings. "
            "`stats:read` and `administration:write` (site import) require "
            '"tous_les_op" and are internal-only; a collectivité key takes the '
            "data read scopes only."
        ),
    )
    expires_at: datetime | None = Field(
        description=(
            "Expiration date; null = never expires (internal keys only). "
            "Mandatory and at most 12 months away for a collectivité key."
        )
    )
    rate_limit_per_min: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Internal keys only: requests per minute allowed to this key. Null "
            "= the platform default. A collectivité key always takes the default."
        ),
    )

    @field_validator("scopes")
    @classmethod
    def _check_scopes(cls, value: list[str]) -> list[str]:
        return _validate_scopes_list(value)

    @field_validator("op_ids")
    @classmethod
    def _dedupe_op_ids(cls, value: list[str]) -> list[str]:
        return list(dict.fromkeys(value))

    @field_validator("expires_at")
    @classmethod
    def _assume_utc(cls, value: datetime | None) -> datetime | None:
        # A naive date is taken as UTC so it compares with the stored tz-aware ones.
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value

    @model_validator(mode="after")
    def _check_reach(self) -> "PartnerKeyCreate":
        if self.owner_op_id is not None:
            _check_collectivite(self.portee, self.op_ids, self.scopes, self.expires_at)
            if self.rate_limit_per_min is not None:
                raise ValueError(
                    "rateLimitPerMin n'a pas lieu d'être pour une clé de "
                    "collectivité : elle prend la limite par défaut"
                )
        else:
            if self.portee is None:
                raise ValueError("portee est obligatoire pour une clé interne")
            _check_portee(self.portee, self.op_ids, self.scopes)
            _check_expiry_in_future(self.expires_at)
        return self

    def to_scope_map(self) -> dict[str, list[str]]:
        if self.owner_op_id is not None:
            return {self.owner_op_id: list(self.scopes)}
        return build_scope_map_from_reach(self.portee, self.op_ids, self.scopes)

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Lauréat",
                    "commentaire": "Clé de l'outil Lauréat, contact : ...",
                    "portee": "tous_les_op",
                    "opIds": [],
                    "scopes": ["sites_batiments:read", "energies_pdl:read"],
                    "expiresAt": "2027-11-19T00:00:00Z",
                    "rateLimitPerMin": 120,
                },
                {
                    "name": "SIG du syndicat X",
                    "portee": "op_choisis",
                    "opIds": ["219400801", "200054781"],
                    "scopes": ["sites_batiments:read"],
                    "expiresAt": None,
                },
                {
                    "name": "Outil de suivi énergétique",
                    "commentaire": "Prestataire Y",
                    "ownerOpId": "219400801",
                    "scopes": ["sites_batiments:read", "energies_pdl:read"],
                    "expiresAt": "2027-05-19T00:00:00Z",
                },
            ]
        }
    )


class PartnerKeyUpdate(APIModel):
    """Edit an internal key: label, comment, reach and scopes.

    The expiry is not editable (renew the key instead) and the secret never
    changes. ``portee``, ``opIds`` and ``scopes`` travel together: changing the
    reach without re-stating the scopes (or the reverse) is rejected, and so is
    an OP list sent on its own. ``name`` may be omitted but never nulled.
    ``rate_limit_per_min`` null resets the key to the platform default.
    """

    name: NonBlankSafeText | None = None
    commentaire: SafeTextOptional = None
    portee: PartnerKeyPortee | None = None
    op_ids: list[str] | None = None
    scopes: list[str] | None = None
    rate_limit_per_min: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Requests per minute allowed to this key; null resets it to the "
            "platform default."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_null_name(cls, data):
        """Forbid ``name: null`` (the column is NOT NULL); omit it to keep it."""
        if isinstance(data, dict) and "name" in data and data["name"] is None:
            raise ValueError(
                "name ne peut pas être null. Omettez le champ pour ne pas le modifier."
            )
        return data

    @field_validator("scopes")
    @classmethod
    def _check_scopes(cls, value: list[str] | None) -> list[str] | None:
        return _validate_scopes_list(value) if value is not None else value

    @field_validator("op_ids")
    @classmethod
    def _dedupe_op_ids(cls, value: list[str] | None) -> list[str] | None:
        return list(dict.fromkeys(value)) if value is not None else value

    @model_validator(mode="after")
    def _check_reach(self) -> "PartnerKeyUpdate":
        if self.op_ids is not None and self.portee is None:
            raise ValueError(
                "opIds ne peut pas être fourni seul : indiquez portee et scopes "
                "pour modifier les droits d'une clé"
            )
        reach_fields = (self.portee, self.scopes)
        if any(field is not None for field in reach_fields):
            if any(field is None for field in reach_fields):
                raise ValueError(
                    "portee et scopes doivent être fournis ensemble pour "
                    "modifier les droits d'une clé"
                )
            _check_portee(self.portee, self.op_ids or [], self.scopes)
        return self

    def to_scope_map(self) -> dict[str, list[str]] | None:
        if self.portee is None or self.scopes is None:
            return None
        return build_scope_map_from_reach(self.portee, self.op_ids or [], self.scopes)

    model_config = APIModel.model_config | ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Lauréat (renommée)",
                    "commentaire": "Nouveau contact : ...",
                    "portee": "op_choisis",
                    "opIds": ["219400801"],
                    "scopes": ["sites_batiments:read"],
                }
            ]
        }
    )


class PartnerKeyResponse(APIModel):
    """A key as seen from the back-office (metadata only — no secret)."""

    id: UUID
    name: str
    commentaire: str | None = None
    key_prefix: str
    usage: PartnerKeyUsage
    portee: PartnerKeyPortee
    scopes: list[str] = Field(
        default_factory=list,
        description="Scopes granted on the reach, as `<module>:<permission>`.",
    )
    ops: list[PartnerKeyOpSimple] = Field(
        default_factory=list,
        description='Covered OPs; empty for "tous_les_op".',
    )
    owner_op: PartnerKeyOpSimple | None = Field(
        default=None, description="Owner OP of a collectivité key; null if internal."
    )
    status: PartnerKeyStatus
    created_by_user_id: UUID | None = None
    created_by_name: str | None = Field(
        default=None, description="« Prénom Nom » of the creator, if still known."
    )
    revoked_by_user_id: UUID | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    rate_limit_per_min: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PartnerKeyCreateResponse(PartnerKeyResponse):
    """Returned once at creation — the only place the plaintext key is exposed."""

    key: str = Field(
        description="The full secret key. Shown once and never retrievable again."
    )


class PartnerKeyListParams(APIModel):
    """Query parameters of the key listing."""

    usage: PartnerKeyUsage | None = Field(
        default=None, description="Restrict to internal or collectivité keys."
    )
    owner_op_id: str | None = Field(
        default=None,
        description=(
            "Restrict to the collectivité keys owned by this OP (the « Accès "
            "distants » tab); `nombreActives` then counts that OP's active keys. "
            "Super admin, or `gestion_equipe` read on that OP."
        ),
    )
    q: str | None = Field(
        default=None,
        max_length=100,
        description="Fragment matched on the name, the prefix or the owner OP's name.",
    )
    actives_only: bool = Field(
        default=False, description="Drop expired and revoked keys."
    )

    @model_validator(mode="after")
    def _check_usage_matches_owner(self) -> "PartnerKeyListParams":
        """``ownerOpId`` only ever selects collectivité keys: asking for internal
        keys of an OP is a contradiction, refused rather than silently reinterpreted.
        """
        if self.usage is PartnerKeyUsage.interne and self.owner_op_id is not None:
            raise ValueError(
                "usage=interne est incompatible avec ownerOpId : les clés internes "
                "n'appartiennent à aucun organisme public."
            )
        return self


class PartnerKeyListResponse(APIModel):
    """Key listing with the counters the screens display."""

    items: list[PartnerKeyResponse]
    total: int = Field(description="Number of keys matching the filters.")
    nombre_actives: int = Field(
        description="Number of *active* keys of the same usage/OP, filters aside."
    )


class PartnerResponse(APIModel):
    """Authenticated partner principal — the API-key analogue of UserResponse.

    ``scopes`` mirrors ``UserResponse.roles``: a dict keyed by opId or "global".
    """

    id: UUID
    scopes: dict[str, list[str]] = Field(
        default_factory=dict,
        description='Rights per OP (key = opId or "global").',
    )


class PartnerMeDonneeResponse(APIModel):
    """One data family a key reaches, with its access mode."""

    donnee: ModuleEnum = Field(description="Module, e.g. `sites_batiments`.")
    mode: PermissionEnum = Field(description="`read` or `write`.")


class PartnerMeResponse(APIModel):
    """What a key may learn about itself — identity and reach, never the secret.

    Partner-facing counterpart of :class:`PartnerKeyResponse`, trimmed to what
    a third-party tool needs to configure itself.
    """

    nom: str
    prefixe: str = Field(description="Public prefix shown in the back-office.")
    usage: PartnerKeyUsage
    portee: PartnerKeyPortee
    donnees: list[PartnerMeDonneeResponse] = Field(
        description="Data families granted on the whole reach, with their mode."
    )
    ops: list[PartnerKeyOpSimple] = Field(
        description='Covered OPs (SIREN and name); empty for "tous_les_op".'
    )
    expires_at: datetime | None = Field(
        description="Expiry date; null for a key without expiry."
    )
