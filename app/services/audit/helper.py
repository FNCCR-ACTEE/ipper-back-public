"""
DRY helpers for CRUD operation audit logging.

Provides utilities for:
- Logging CRUD operations (create, update, delete) with denormalized context
  (entity_name, parent entity, user_name, op_name are stored at write time)
- Re-exporting capture helpers from schemas
"""

import logging
from typing import Any, cast
from uuid import UUID

from app.constants.audit import (
    ACTION_CREATE,
    ACTION_DELETE,
    ACTION_IMPORT,
    ACTION_LINK,
    ACTION_LOGIN,
    ACTION_STATUS_CHANGE,
    ACTION_UNLINK,
    ACTION_UPDATE,
    AUDIT_ENTITY_NAME_WRAPPER,
    AUDIT_ERROR_MAX_LENGTH,
    AUDIT_ERROR_TRUNCATION_SUFFIX,
    ENTITY_BATIMENT,
    ENTITY_DISPLAY_NAMES,
    ENTITY_PDL,
    ENTITY_SITE,
    ENTITY_SITE_IMPORT,
    ENTITY_USER,
)
from app.core.context import (
    audit_source_ctx,
    request_id_ctx,
    user_id_ctx,
    user_name_ctx,
)
from app.core.settings import get_audit_settings
from app.db.database import db
from app.enums.audit_source import AuditSourceEnum
from app.enums.login_methode import LoginMethodeEnum
from app.models.audit.activity import AuditActivity
from app.models.pdl import PDL
from app.models.user import User
from app.schemas.audit.helper import (
    capture_changes,
    capture_changes_nested,
    extract_values,
)
from app.schemas.session import RequestMetadata
from app.utils.user import user_display_name


logger = logging.getLogger(__name__)


# Re-export for convenience
__all__ = [
    "capture_changes",
    "capture_changes_nested",
    "extract_values",
    "log_batiment_rnb_link_audit",
    "log_create_audit",
    "log_delete_audit",
    "log_import_audit",
    "log_login_audit",
    "log_pdl_link_audit",
    "log_site_parcelle_link_audit",
    "log_site_verification_audit",
    "log_update_audit",
]


async def _log_activity(
    action: str,
    entity_type: str,
    entity_id: UUID,
    description: str,
    entity_name: str | None = None,
    parent_entity_type: str | None = None,
    parent_entity_id: UUID | None = None,
    parent_entity_name: str | None = None,
    old_values: dict[str, Any] | None = None,
    new_values: dict[str, Any] | None = None,
    reason: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
    system_actor: str | None = None,
    actor_id: UUID | None = None,
    actor_name: str | None = None,
    actor_source: AuditSourceEnum | None = None,
) -> None:
    """
    Log a business action in audit_activity.

    INTERNAL FUNCTION: Only called by log_create_audit(), log_update_audit(), log_delete_audit().
    External services should use the helper functions, not this one directly.

    Creates a human-readable log of CRUD operations performed on IPPER entities.
    Context (entity_name, parent entity, user_name, op_name) is denormalized at
    write time so that reads never need cross-table joins or description parsing.

    Args:
        action: Action type (e.g., "CREATE", "UPDATE", "DELETE", "STATUS_CHANGE")
                Use constants from app.constants.audit
        entity_type: Entity type concerned (e.g., "batiment", "site_inventaire", "pdl")
                     Use ENTITY_* constants from app.constants.audit
        entity_id: UUID of the affected entity
        description: Human-readable message in French describing the action
        entity_name: Human-readable name of the entity at action time
        parent_entity_type: Type of the parent entity (e.g., "site" for a batiment)
        parent_entity_id: UUID of the parent entity (enables site aggregation)
        parent_entity_name: Human-readable name of the parent entity at action time
        old_values: Values before modification (for UPDATE/STATUS_CHANGE)
        new_values: Values after modification (for UPDATE/STATUS_CHANGE)
        reason: User-provided reason (e.g., deletion reason for sites/batiments)
        op_id: Organization ID (SIREN) if applicable (e.g., "219400801")
        op_name: Organization name at action time (denormalized)
        system_actor: Label of a non-human actor (e.g., "Système (Enedis)").
                      When set, the entry is attributed to it (user_id NULL)
                      instead of the request context user.
        actor_id, actor_name, actor_source: Explicit actor, for the events
                      written before the request has an authenticated context
                      (a login). Each one falls back to the context value.

    Returns:
        None

    Raises:
        Exception: If recording fails, exception is caught and logged
                   but does not block business operation
    """
    # Skip if activity audit disabled
    audit_settings = get_audit_settings()
    if not audit_settings.activity_logs:
        return

    try:
        # Get user_id, user_name and request_id from ContextVars; a system
        # actor (ingestion job) is attributed explicitly, never to the
        # request context user.
        if system_actor is not None:
            user_id = None
            user_name = system_actor
            source = AuditSourceEnum.system
        else:
            user_id = actor_id if actor_id is not None else user_id_ctx.get()
            user_name = actor_name if actor_name is not None else user_name_ctx.get()
            source = (
                actor_source if actor_source is not None else audit_source_ctx.get()
            )
        request_id = request_id_ctx.get()

        # Create audit entry
        async with db.session_factory() as session:
            activity_log = AuditActivity(
                user_id=user_id,
                user_name=user_name,
                source=source,
                action=action,
                entity_type=entity_type,
                entity_id=entity_id,
                entity_name=entity_name,
                description=description,
                parent_entity_type=parent_entity_type,
                parent_entity_id=parent_entity_id,
                parent_entity_name=parent_entity_name,
                old_values=old_values,
                new_values=new_values,
                reason=reason,
                request_id=request_id,
                op_id=op_id,
                op_name=op_name,
            )
            session.add(activity_log)
            await session.commit()

    except Exception:
        # Never crash the app due to audit, but make the lost row visible
        # (Sentry in production).
        logger.exception("Failed to log activity")


async def log_create_audit(
    entity_type: str,
    entity_id: UUID,
    entity_name: str,
    new_values: dict | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
    parent_entity_type: str | None = None,
    parent_entity_id: UUID | None = None,
    parent_entity_name: str | None = None,
    system_actor: str | None = None,
) -> None:
    """
    Log a CREATE action in audit_activity with auto-generated description.

    Automatically generates a creation description and calls log_activity()
    to record the audit.

    Args:
        entity_type: Entity type (use ENTITY_* constants)
        entity_id: UUID of created entity
        entity_name: Human-readable name or identifier
        new_values: Created values (entity data)
        op_id: Organization ID (SIREN) if applicable (e.g., "219400801")
        op_name: Organization name at action time (denormalized)
        parent_entity_type: Type of the parent entity (e.g., "site")
        parent_entity_id: UUID of the parent entity (enables site aggregation)
        parent_entity_name: Name of the parent entity at action time
        system_actor: Label of a non-human actor (e.g., "Système (Enedis)")

    Returns:
        None

    Example:
        >>> await log_create_audit(
        ...     entity_type=ENTITY_BATIMENT,
        ...     entity_id=UUID("..."),
        ...     entity_name="École Ferry",
        ...     new_values={"nom": "École Ferry", "surface": 500},
        ... )
        # Creates: "Création du bâtiment 'École Ferry'"
    """
    # Get display name and article partitif (with fallback)
    display_name, article_partitif = ENTITY_DISPLAY_NAMES.get(
        entity_type, (entity_type, "de")
    )

    # Build description
    description = f"Création {article_partitif} {display_name} '{entity_name}'"

    # Log the activity
    await _log_activity(
        action=ACTION_CREATE,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        description=description,
        new_values=new_values,
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=parent_entity_type,
        parent_entity_id=parent_entity_id,
        parent_entity_name=parent_entity_name,
        system_actor=system_actor,
    )


async def log_update_audit(
    entity_type: str,
    entity_id: UUID,
    entity_name: str,
    old_values: dict,
    new_values: dict,
    op_id: str | None = None,
    op_name: str | None = None,
    parent_entity_type: str | None = None,
    parent_entity_id: UUID | None = None,
    parent_entity_name: str | None = None,
    reason: str | None = None,
    system_actor: str | None = None,
) -> None:
    """
    Log an UPDATE action in audit_activity with auto-generated description.

    Automatically generates a human-readable change description and
    calls log_activity() to record the audit.

    Args:
        entity_type: Entity type (use ENTITY_* constants)
        entity_id: UUID of modified entity
        entity_name: Human-readable name or identifier
        old_values: Values before modification
        new_values: Values after modification
        op_id: Organization ID (SIREN) if applicable (e.g., "219400801")
        op_name: Organization name at action time (denormalized)
        parent_entity_type: Type of the parent entity (e.g., "site")
        parent_entity_id: UUID of the parent entity (enables site aggregation)
        parent_entity_name: Name of the parent entity at action time
        reason: User-provided reason for the change (e.g., conflict
            arbitration motif)
        system_actor: Label of a non-human actor (e.g., "Système (Enedis)")

    Returns:
        None

    Note:
        If old_values is empty, no log is created (no changes).

    Example:
        >>> await log_update_audit(
        ...     entity_type=ENTITY_BATIMENT,
        ...     entity_id=UUID("..."),
        ...     entity_name="École Ferry",
        ...     old_values={"surface": 500, "nom": "Old"},
        ...     new_values={"surface": 750, "nom": "New"},
        ... )
        # Creates: "Modification du bâtiment 'École Ferry': surface: 500 → 750, nom: Old → New"
    """
    # Skip if no changes
    if not old_values:
        return

    # Get display name and article partitif (with fallback)
    display_name, article_partitif = ENTITY_DISPLAY_NAMES.get(
        entity_type, (entity_type, "de")
    )

    # Build description (without change details - they're in old_values/new_values)
    description = f"Modification {article_partitif} {display_name} '{entity_name}'"

    # Log the activity
    await _log_activity(
        action=ACTION_UPDATE,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        description=description,
        old_values=old_values,
        new_values=new_values,
        reason=reason,
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=parent_entity_type,
        parent_entity_id=parent_entity_id,
        parent_entity_name=parent_entity_name,
        system_actor=system_actor,
    )


def pdl_parent_audit_kwargs(pdl: PDL | None) -> dict:
    """Denormalized parent-PDL context of the audit logs of a PDL's data
    (consumptions, deliveries)."""
    if pdl is None:
        return {}
    return {
        "op_id": str(pdl.op_id) if pdl.op_id else None,
        "parent_entity_type": ENTITY_PDL,
        "parent_entity_id": pdl.id,
        "parent_entity_name": pdl.pdl_identifier,
    }


async def log_delete_audit(
    entity_type: str,
    entity_id: UUID,
    *,
    old_values: dict,
    entity_name: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
    parent_entity_type: str | None = None,
    parent_entity_id: UUID | None = None,
    parent_entity_name: str | None = None,
) -> None:
    """
    Log a DELETE action in audit_activity with auto-generated description.

    Automatically generates a deletion description and calls log_activity()
    to record the audit.

    Every argument after ``entity_id`` is keyword-only.

    Args:
        entity_type: Entity type (use ENTITY_* constants)
        entity_id: UUID of deleted entity
        old_values: Copy of the deleted object's data, captured BEFORE the DELETE
            with ``extract_values`` (plus any denormalized links such as the
            distribution rows). Mandatory (no default): a DELETE entry without
            a snapshot is useless to the activity history (IS-1278).
        entity_name: Human-readable name or identifier (optional, None falls
            back to the UUID in the description)
        op_id: Organization ID (SIREN) if applicable (e.g., "219400801")
        op_name: Organization name at action time (denormalized)
        parent_entity_type: Type of the parent entity (e.g., "site")
        parent_entity_id: UUID of the parent entity (enables site aggregation)
        parent_entity_name: Name of the parent entity at action time

    Returns:
        None

    Note:
        The entity_name is now stored directly in the entity_name column. Callers
        should pass it (the deleted object is typically already loaded). When it is
        None, the description falls back to the entity_id.

    Example without name (uses UUID fallback):
        >>> await log_delete_audit(
        ...     entity_type=ENTITY_PDL,
        ...     entity_id=UUID("a1b2c3d4-..."),
        ...     entity_name=None,
        ...     old_values=extract_values(pdl),
        ... )
        # Creates: "Suppression du PDL 'a1b2c3d4-...'"
    """
    # Get display name and article partitif (with fallback)
    display_name, article_partitif = ENTITY_DISPLAY_NAMES.get(
        entity_type, (entity_type, "de")
    )

    # Use entity_name if provided, otherwise fallback to entity_id for the
    # human-readable description. The name is also stored in the entity_name
    # column (source of truth); the wrapper here is purely cosmetic.
    display_entity = entity_name if entity_name else str(entity_id)
    wrapped = AUDIT_ENTITY_NAME_WRAPPER.format(name=display_entity)

    # Build description
    description = f"Suppression {article_partitif} {display_name} {wrapped}"

    # Log the activity
    await _log_activity(
        action=ACTION_DELETE,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_name=entity_name,
        description=description,
        old_values=old_values,
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=parent_entity_type,
        parent_entity_id=parent_entity_id,
        parent_entity_name=parent_entity_name,
    )


async def log_pdl_link_audit(
    action: str,
    site_id: UUID,
    pdl_id: UUID,
    pdl_identifier: str | None,
    batiment_id: UUID | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
    site_name: str | None = None,
) -> None:
    """Log a LINK or UNLINK event as a PDL event parented to the site.

    The event entity is the PDL (entity_name = its identifier), and the site is
    its denormalized parent (parent_entity_id = site_id). get_activities_by_site()
    surfaces it via the parent filter, and the windowing logic reads
    new_values["pdl_id"] to bound the PDL's own history on this site.

    Args:
        action: ACTION_LINK or ACTION_UNLINK
        site_id: Site UUID the PDL is (un)linked to — stored as parent_entity_id
        pdl_id: PDL UUID that was linked or unlinked (the event entity)
        pdl_identifier: Human-readable PDL identifier (e.g. '14250002814847')
        batiment_id: Optional batiment UUID when the distribution targets a batiment
        op_id: Organization ID (SIREN) if applicable
        op_name: Organization name at action time (denormalized)
        site_name: Site name at action time (denormalized as parent_entity_name)
    """
    label = pdl_identifier or str(pdl_id)
    site_label = site_name or str(site_id)
    if action == ACTION_LINK:
        description = (
            f"Rattachement du point de livraison '{label}' au site '{site_label}'"
        )
    else:
        description = (
            f"Détachement du point de livraison '{label}' du site '{site_label}'"
        )
    if batiment_id:
        description += f" (bâtiment {batiment_id})"

    new_vals: dict = {"pdl_id": str(pdl_id), "pdl_identifier": label}
    if batiment_id:
        new_vals["batiment_id"] = str(batiment_id)

    await _log_activity(
        action=action,
        entity_type=ENTITY_PDL,
        entity_id=pdl_id,
        entity_name=label,
        description=description,
        new_values=new_vals,
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=ENTITY_SITE,
        parent_entity_id=site_id,
        parent_entity_name=site_name,
    )


async def log_site_parcelle_link_audit(
    action: str,
    site_id: UUID,
    reference_cadastrale: str,
    site_name: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
) -> None:
    """Log the LINK or UNLINK of a cadastral parcelle as a site event.

    The parcelle is not an audited entity: the event is carried by the site
    (entity_type='site', no parent) and ``new_values`` names the reference.
    ``get_activities_by_site`` lists it as a direct site event; its PDL
    windowing ignores it because ``new_values`` has no ``pdl_id``.
    """
    site_label = site_name or str(site_id)
    if action == ACTION_LINK:
        description = f"Rattachement de la parcelle '{reference_cadastrale}' au site '{site_label}'"
    elif action == ACTION_UNLINK:
        description = f"Détachement de la parcelle '{reference_cadastrale}' du site '{site_label}'"
    else:
        raise ValueError(f"Unsupported parcelle link action: {action}")

    await _log_activity(
        action=action,
        entity_type=ENTITY_SITE,
        entity_id=site_id,
        entity_name=site_name,
        description=description,
        new_values={"reference_cadastrale": reference_cadastrale},
        op_id=op_id,
        op_name=op_name,
    )


async def log_site_verification_audit(
    site_id: UUID,
    site_name: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
) -> None:
    """Log the Brouillon -> Vérifié transition of a site as a STATUS_CHANGE event.

    Only the successful transition is audited: callers must skip the call when
    the site was already verified (idempotent re-verification) or when the
    verification failed (incomplete site). The event is carried by the site
    itself (entity_type='site', no parent) and ``old_values``/``new_values``
    record the ``est_verifie`` flag flip so the entry reads like any other change.
    """
    site_label = site_name or str(site_id)
    description = f"Vérification du site '{site_label}'"

    await _log_activity(
        action=ACTION_STATUS_CHANGE,
        entity_type=ENTITY_SITE,
        entity_id=site_id,
        entity_name=site_name,
        description=description,
        old_values={"est_verifie": False},
        new_values={"est_verifie": True},
        op_id=op_id,
        op_name=op_name,
    )


def _bounded_error(erreur: str) -> str:
    """Keep the first ``AUDIT_ERROR_MAX_LENGTH`` characters of an error text."""
    if len(erreur) <= AUDIT_ERROR_MAX_LENGTH:
        return erreur
    return erreur[:AUDIT_ERROR_MAX_LENGTH] + AUDIT_ERROR_TRUNCATION_SUFFIX


LOGIN_METHODE_LABELS = {
    LoginMethodeEnum.oidc: "fournisseur d'identité",
    LoginMethodeEnum.magic_link: "lien magique",
}


async def log_login_audit(
    user: User,
    methode: LoginMethodeEnum,
    metadata: RequestMetadata,
    premiere_connexion: bool,
    fournisseur: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
) -> None:
    """Log a successful login as a LOGIN event carried by the user who logged in.

    The session is being created, so the request has no authenticated context
    yet: the actor is passed explicitly and ``user_id`` = ``entity_id`` = the
    user, with ``source`` = ``ui`` for both methods. A token refresh never
    calls this. ``new_values`` keeps the method, the identity provider name
    (``fournisseur``, for a provider login), whether this was the first login
    of the account, and the client details already computed for the session
    row (ip, user agent, device). ``op_id`` is the user's main OP when known.
    """
    name = user_display_name(user)
    libelle = fournisseur or LOGIN_METHODE_LABELS[methode]
    details: dict[str, Any] = {"methode": methode.value}
    if fournisseur:
        details["fournisseur"] = fournisseur
    user_id = cast(UUID, user.id)
    await _log_activity(
        action=ACTION_LOGIN,
        entity_type=ENTITY_USER,
        entity_id=user_id,
        entity_name=name,
        description=f"Connexion de '{name}' ({libelle})",
        new_values={
            **details,
            "premiere_connexion": premiere_connexion,
            "ip": metadata.ip,
            "user_agent": metadata.user_agent,
            "device": metadata.device,
        },
        op_id=op_id,
        op_name=op_name,
        actor_id=user_id,
        actor_name=name,
        actor_source=AuditSourceEnum.ui,
    )


async def log_import_audit(
    import_id: UUID,
    op_id: str,
    op_name: str | None,
    new_values: dict[str, Any],
    erreur: str | None = None,
) -> None:
    """Log the bulk import of an organisation's sites as an IMPORT event.

    One event per OP processed by the file, all sharing ``import_id`` (the
    request id of the upload) as ``entity_id`` so the rows of one file can be
    grouped. ``new_values`` carries the volumes written for the OP (sites,
    buildings, PDLs created and deleted, warnings). A failed OP is audited
    too: ``erreur`` is added to ``new_values``, bounded to
    ``AUDIT_ERROR_MAX_LENGTH`` characters, and the description says so.
    """
    op_label = op_name or op_id
    if erreur is None:
        description = f"Import de sites de l'organisme '{op_label}'"
    else:
        description = f"Échec de l'import de sites de l'organisme '{op_label}'"
        new_values = {**new_values, "erreur": _bounded_error(erreur)}

    await _log_activity(
        action=ACTION_IMPORT,
        entity_type=ENTITY_SITE_IMPORT,
        entity_id=import_id,
        entity_name=op_label,
        description=description,
        new_values=new_values,
        op_id=op_id,
        op_name=op_name,
    )


async def log_batiment_rnb_link_audit(
    action: str,
    batiment_id: UUID,
    rnb_id: str,
    batiment_name: str | None = None,
    site_id: UUID | None = None,
    site_name: str | None = None,
    op_id: str | None = None,
    op_name: str | None = None,
) -> None:
    """Log the LINK or UNLINK of an RNB identifier as a batiment event.

    Mirror of ``log_site_parcelle_link_audit``: the RNB is not an audited
    entity, the event is carried by the batiment (parented to its site) and
    ``new_values`` names the identifier. ``get_activities_by_site`` lists it
    through the parent filter; its PDL windowing ignores it because
    ``new_values`` has no ``pdl_id``.
    """
    batiment_label = batiment_name or str(batiment_id)
    if action == ACTION_LINK:
        description = (
            f"Rattachement de l'identifiant RNB '{rnb_id}' "
            f"au bâtiment '{batiment_label}'"
        )
    elif action == ACTION_UNLINK:
        description = (
            f"Détachement de l'identifiant RNB '{rnb_id}' "
            f"du bâtiment '{batiment_label}'"
        )
    else:
        raise ValueError(f"Unsupported RNB link action: {action}")

    await _log_activity(
        action=action,
        entity_type=ENTITY_BATIMENT,
        entity_id=batiment_id,
        entity_name=batiment_name,
        description=description,
        new_values={"rnb_id": rnb_id},
        op_id=op_id,
        op_name=op_name,
        parent_entity_type=ENTITY_SITE,
        parent_entity_id=site_id,
        parent_entity_name=site_name,
    )
