"""Service for managing data-collection consents (Enedis and GRDF)."""

from datetime import UTC, date, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.constants.audit import ENTITY_CONSENTEMENT_COLLECTE
from app.enums.bandeau_consentement_variante import BandeauConsentementVarianteEnum
from app.enums.consentement_collecte_statut import ConsentementCollecteStatutEnum
from app.enums.consentement_provider import ConsentementProviderEnum
from app.exceptions.consentement import (
    ConsentementCollecteAlreadyActiveError,
    ConsentementCollecteAlreadyRevokedError,
    ConsentementCollecteExpiredError,
    ConsentementCollecteNotFoundError,
    ConsentementRevokeRequesterNotFoundError,
    ConsentementTitulaireRequiredError,
)
from app.exceptions.user import UserNotFoundError
from app.models.consentement_collecte import ConsentementCollecte
from app.schemas.consentement import (
    ConsentementBandeauResponse,
    ConsentementCollecteAdminResponse,
    ConsentementCollecteResponse,
    ConsentementTitulaireCreate,
)
from app.schemas.grdf_droit_acces import GrdfDroitAccesSummary
from app.schemas.session import RequestMetadata
from app.schemas.user import UserResponse
from app.services.audit.helper import (
    capture_changes,
    log_create_audit,
    log_update_audit,
)
from app.services.consentement_preuve import build_preuve
from app.services.enedis_sync import defer_op_verification
from app.services.grdf_droit_acces import (
    defer_declarer_droits_op,
    defer_revoquer_droits_consentement,
    get_droits_resume,
    list_grdf_pces,
    perimetre_demande,
    resolve_codes_postaux,
)
from app.services.organisme_public import get_op_name_by_id
from app.services.permission import is_op_admin
from app.services.user import get_user_by_id
from app.services.user_role import get_active_admins_by_op_id


def _audit_entity_name(provider: ConsentementProviderEnum, op_label: str) -> str:
    """Human-readable audit entity name, e.g. "Enedis — Ville de Lyon"."""
    return f"{provider.label} — {op_label}"


def _titulaire_audit_values(
    titulaire: ConsentementTitulaireCreate | None, date_debut: date | None
) -> dict[str, str | None]:
    """Holder fields logged in the audit trail (the IP and user-agent of the
    proof trace are deliberately left out)."""
    if titulaire is None:
        return {}
    return {
        "titulaire_raison_sociale": titulaire.raison_sociale,
        "titulaire_courriel": titulaire.courriel,
        "titulaire_telephone": titulaire.telephone,
        "date_debut": date_debut.isoformat() if date_debut else None,
        "date_fin": titulaire.date_fin.isoformat(),
        "texte_consentement_version": titulaire.texte_consentement_version,
    }


def _to_response(
    consentement: ConsentementCollecte,
) -> ConsentementCollecteResponse:
    return ConsentementCollecteResponse.model_validate(consentement)


async def get_consentement_by_id(
    db: AsyncSession, consentement_id: UUID
) -> ConsentementCollecte:
    stmt = select(ConsentementCollecte).where(
        ConsentementCollecte.id == consentement_id
    )
    result = await db.execute(stmt)
    consentement = result.scalar_one_or_none()
    if consentement is None:
        raise ConsentementCollecteNotFoundError(consentement_id=consentement_id)
    return consentement


async def get_active_consentement_by_op_id(
    db: AsyncSession, op_id: str, provider: ConsentementProviderEnum
) -> ConsentementCollecte | None:
    stmt = select(ConsentementCollecte).where(
        ConsentementCollecte.op_id == op_id,
        ConsentementCollecte.provider == provider.value,
        ConsentementCollecte.status == ConsentementCollecteStatutEnum.active.value,
    )
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


def _bandeau_variante(
    *, consentement_actif: bool, is_admin: bool, has_admin: bool
) -> BandeauConsentementVarianteEnum:
    """Banner variant, most favourable situation first."""
    if consentement_actif:
        return BandeauConsentementVarianteEnum.aucun
    if is_admin:
        return BandeauConsentementVarianteEnum.admin
    if has_admin:
        return BandeauConsentementVarianteEnum.relancer_admin
    return BandeauConsentementVarianteEnum.proposer_admin


async def get_bandeau_consentement(
    db: AsyncSession, user: UserResponse, op_id: str
) -> ConsentementBandeauResponse:
    """Electricity-consent banner status of ``user`` on one OP.

    ``is_admin`` comes from :func:`is_op_admin` (ability to grant the consent),
    so the caller always gets the variant matching what they can actually do.
    ``admin_emails`` lists the active OP admins, sorted for a stable response.
    """
    consentement = await get_active_consentement_by_op_id(
        db, op_id, ConsentementProviderEnum.enedis
    )
    admins = await get_active_admins_by_op_id(db, op_id)
    admin_emails = sorted({admin.email for admin in admins})
    consentement_actif = consentement is not None
    is_admin = is_op_admin(user, op_id)
    has_admin = len(admin_emails) > 0
    return ConsentementBandeauResponse(
        consentement_enedis_actif=consentement_actif,
        is_admin=is_admin,
        has_admin=has_admin,
        admin_emails=admin_emails,
        variante=_bandeau_variante(
            consentement_actif=consentement_actif,
            is_admin=is_admin,
            has_admin=has_admin,
        ),
    )


#: Providers whose consent must carry the contract holder block, and whose
#: grant is recorded as a frozen proof.
PROVIDERS_TITULAIRE_REQUIS = frozenset({ConsentementProviderEnum.grdf})


async def _record_preuve(
    db: AsyncSession,
    consentement: ConsentementCollecte,
    *,
    provider: ConsentementProviderEnum,
    op_name: str | None,
    titulaire: ConsentementTitulaireCreate,
    metadata: RequestMetadata | None,
) -> None:
    """Freeze the proof of a consent about to be committed.

    Everything is copied: the name and email of the signer, the meters of
    the OP with their postal code, the data perimeter that will be asked to
    GRDF. Nothing is read by join afterwards.
    """
    user = await get_user_by_id(user_id=consentement.granted_by_id, db=db)
    grdf_pces = await list_grdf_pces(db, consentement.op_id)
    codes_postaux = await resolve_codes_postaux(db, [pdl_id for pdl_id, _ in grdf_pces])
    pces = [(pce, codes_postaux[pdl_id]) for pdl_id, pce in grdf_pces]
    consentement.preuve = build_preuve(
        provider=provider,
        op_id=consentement.op_id,
        op_name=op_name,
        titulaire=titulaire,
        date_debut=consentement.date_debut,
        user=user,
        pces=pces,
        perimetre=perimetre_demande(titulaire.date_fin, date.today()),
        accepte_le=consentement.granted_at,
        metadata=metadata,
    )


async def create_consentement(
    db: AsyncSession,
    op_id: str,
    granted_by_id: UUID,
    provider: ConsentementProviderEnum,
    titulaire: ConsentementTitulaireCreate | None = None,
    metadata: RequestMetadata | None = None,
) -> ConsentementCollecteResponse:
    """Create a new active consent for the given (OP, provider).

    ``titulaire`` (holder, end of validity, consent text version) is required
    for GRDF and optional otherwise; the validity starts today. ``metadata``
    carries the caller's IP and user-agent, stored as the proof trace of the
    grant and never returned. A GRDF consent is committed together with the
    frozen proof of its grant.

    Raises `ConsentementTitulaireRequiredError` (422) if the holder block is
    missing for GRDF, `ConsentementCollecteAlreadyActiveError` (409) if an
    active consent already exists for this `(op_id, provider)` pair.
    """
    preuve_requise = provider in PROVIDERS_TITULAIRE_REQUIS
    if titulaire is None and preuve_requise:
        raise ConsentementTitulaireRequiredError(provider=provider)

    existing = await get_active_consentement_by_op_id(
        db=db, op_id=op_id, provider=provider
    )
    if existing is not None:
        raise ConsentementCollecteAlreadyActiveError(op_id=op_id, provider=provider)

    # The grant time is set here, not by the database, so the row and its
    # frozen proof carry the very same value.
    consentement = ConsentementCollecte(
        granted_at=datetime.now(UTC),
        op_id=op_id,
        provider=provider.value,
        status=ConsentementCollecteStatutEnum.active.value,
        granted_by_id=granted_by_id,
        granted_ip=metadata.ip if metadata else None,
        granted_user_agent=metadata.user_agent if metadata else None,
    )
    if titulaire is not None:
        consentement.titulaire_raison_sociale = titulaire.raison_sociale
        consentement.titulaire_courriel = titulaire.courriel
        consentement.titulaire_telephone = titulaire.telephone
        # The consent starts the day it is granted; only its end is chosen.
        consentement.date_debut = date.today()
        consentement.date_fin = titulaire.date_fin
        consentement.texte_consentement_version = titulaire.texte_consentement_version
    op_name = await get_op_name_by_id(db, op_id)
    if preuve_requise:
        await _record_preuve(
            db,
            consentement,
            provider=provider,
            op_name=op_name,
            titulaire=titulaire,
            metadata=metadata,
        )
    db.add(consentement)
    await db.commit()
    await db.refresh(consentement)

    await log_create_audit(
        entity_type=ENTITY_CONSENTEMENT_COLLECTE,
        entity_id=consentement.id,
        entity_name=_audit_entity_name(provider, op_name or op_id),
        new_values={
            "provider": provider.value,
            "status": consentement.status,
            "granted_by_id": str(granted_by_id),
            **_titulaire_audit_values(titulaire, consentement.date_debut),
        },
        op_id=op_id,
        op_name=op_name,
    )

    # A fresh Enedis consent triggers the Enedis verification of the OP's
    # electricity PDLs (now callable with consent, so ``est_communicant`` comes
    # from SGE); each verified communicating PDL then chains into its
    # full-history readings backfill. The consent row is committed above, so
    # the jobs can never observe a rolled-back consent; deferring never raises.
    if provider == ConsentementProviderEnum.enedis:
        await defer_op_verification(op_id)
    # A fresh GRDF consent declares one ADICT access right per GRDF PCE of
    # the OP (one job per PDL, staggered for the ADICT rate limit).
    elif provider == ConsentementProviderEnum.grdf:
        await defer_declarer_droits_op(op_id)

    return _to_response(consentement)


async def revoke_consentement(
    db: AsyncSession,
    consentement_id: UUID,
    revoked_by_id: UUID,
    revoke_requested_by_id: UUID,
) -> ConsentementCollecteResponse:
    """Revoke an existing consent (admin action).

    `revoked_by_id` is the admin performing the operation;
    `revoke_requested_by_id` is the user who requested the revocation
    (typically via the support mailbox) and must belong to the consent's OP.

    Raises 404 if unknown, 409 if already revoked or expired, 422 if the requester is
    unknown or not a member of the consent's OP.
    """
    consentement = await get_consentement_by_id(db=db, consentement_id=consentement_id)

    if consentement.status == ConsentementCollecteStatutEnum.revoked.value:
        raise ConsentementCollecteAlreadyRevokedError(consentement_id=consentement_id)
    # An expired consent is over: its rights ended at GRDF with it, there is
    # nothing left to revoke.
    if consentement.status == ConsentementCollecteStatutEnum.expired.value:
        raise ConsentementCollecteExpiredError(consentement_id=consentement_id)

    # Validate the requester exists before committing: an unknown id would
    # otherwise surface as a raw FK violation (HTTP 500) on commit.
    try:
        requester = await get_user_by_id(user_id=revoke_requested_by_id, db=db)
    except UserNotFoundError:
        raise ConsentementRevokeRequesterNotFoundError(
            user_id=revoke_requested_by_id
        ) from None

    # The requester must hold a role on the consent's OP. A global role
    # (op_id NULL) does not count. Same 422 as "not found" so an OP admin
    # cannot enumerate platform-wide user ids.
    if not any(role.op_id == consentement.op_id for role in requester.roles):
        raise ConsentementRevokeRequesterNotFoundError(user_id=revoke_requested_by_id)

    old_values, new_values = capture_changes(
        consentement,
        {
            "status": ConsentementCollecteStatutEnum.revoked.value,
            "revoked_by_id": revoked_by_id,
            "revoke_requested_by_id": revoke_requested_by_id,
        },
    )

    consentement.status = ConsentementCollecteStatutEnum.revoked.value
    consentement.revoked_by_id = revoked_by_id
    consentement.revoke_requested_by_id = revoke_requested_by_id
    consentement.revoked_at = datetime.now(UTC)

    await db.commit()
    await db.refresh(consentement)

    op_name = await get_op_name_by_id(db, consentement.op_id)
    await log_update_audit(
        entity_type=ENTITY_CONSENTEMENT_COLLECTE,
        entity_id=consentement.id,
        entity_name=_audit_entity_name(
            ConsentementProviderEnum(consentement.provider),
            op_name or consentement.op_id,
        ),
        old_values=old_values,
        new_values=new_values,
        op_id=consentement.op_id,
        op_name=op_name,
    )

    # The rights declared at GRDF under this consent must be revoked there
    # too (GRDF must be told within 2 working days); deferring never raises.
    if consentement.provider == ConsentementProviderEnum.grdf.value:
        await defer_revoquer_droits_consentement(consentement.id)

    return _to_response(consentement)


async def get_consentement_and_op_id(
    db: AsyncSession, consentement_id: UUID
) -> tuple[ConsentementCollecte, str] | None:
    """Fetch a consentement and return (consentement, op_id) for authorization checks."""
    stmt = select(ConsentementCollecte).where(
        ConsentementCollecte.id == consentement_id
    )
    result = await db.execute(stmt)
    consentement = result.scalar_one_or_none()
    if not consentement:
        return None
    return consentement, consentement.op_id


async def list_consentements(
    db: AsyncSession,
    op_id: str | None = None,
    provider: ConsentementProviderEnum | None = None,
) -> list[ConsentementCollecteAdminResponse]:
    """Return all consents ordered from oldest to most recent.

    Eagerly loads the related OP and user rows so the admin response can be
    built in a single query. Optionally filtered by `op_id` and/or `provider`.
    """
    stmt = (
        select(ConsentementCollecte)
        .options(
            selectinload(ConsentementCollecte.organisme_public),
            selectinload(ConsentementCollecte.granted_by),
            selectinload(ConsentementCollecte.revoked_by),
            selectinload(ConsentementCollecte.revoke_requested_by),
        )
        .order_by(ConsentementCollecte.created_at.asc())
    )
    if op_id is not None:
        stmt = stmt.where(ConsentementCollecte.op_id == op_id)
    if provider is not None:
        stmt = stmt.where(ConsentementCollecte.provider == provider.value)

    result = await db.execute(stmt)
    rows = result.scalars().all()
    resumes = await get_droits_resume(
        db,
        [row.id for row in rows if row.provider == ConsentementProviderEnum.grdf.value],
    )
    items = []
    for row in rows:
        item = ConsentementCollecteAdminResponse.model_validate(row)
        if row.provider == ConsentementProviderEnum.grdf.value:
            item.grdf_droits_resume = resumes.get(row.id, GrdfDroitAccesSummary())
        items.append(item)
    return items
