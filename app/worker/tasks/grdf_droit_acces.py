"""GRDF ADICT access rights tasks.

``grdf_declarer_droits_op`` fans the declaration out to every GRDF PCE of an
OP (GRDF consent creation); ``grdf_declarer_droit_pdl`` declares one PDL
(fan-out, gas PDL creation, manual re-declaration);
``grdf_revoquer_droits_consentement`` revokes at GRDF the live rights of a
revoked consent; ``grdf_sync_droits_daily`` (periodic) first expires the
consents whose end date has passed and reminds those ending soon, then
mirrors the state GRDF holds; that sync then defers the proofs check
(``app.worker.tasks.grdf_preuve``). Business logic lives in
``app.services.grdf_droit_acces`` and ``app.services.consentement_expiration``.

Retry policy (``app.worker.retry.grdf_retry_strategy``): only transient ADICT
failures are retried. Every call to GRDF is skipped when
``GRDF_ADICT_SYNC_ENABLED`` is false; the expiry pass of the daily task still
runs, it only touches IPPER data.

Service modules are imported lazily inside the tasks: the service defers to
this module, a module-level import would be a cycle on the worker's cold
import.
"""

import logging
import uuid

from app.constants.grdf import GRDF_SYNC_DROITS_LOCK
from app.core.settings import get_grdf_adict_settings
from app.worker.app import procrastinate_app
from app.worker.retry import grdf_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

GRDF_QUEUE = "grdf"
SKIPPED_SYNC_DISABLED = {"status": "skipped_sync_disabled"}


def _sync_disabled(label: str) -> bool:
    if get_grdf_adict_settings().sync_enabled:
        return False
    logger.info("GRDF %s skipped: sync disabled", label)
    return True


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_declarer_droits_op(*, op_id: str) -> dict:
    """Defer the declaration of every GRDF PCE of an OP, one job per PDL."""
    from app.services import grdf_droit_acces as service

    if _sync_disabled(f"declaration of OP {op_id}"):
        return SKIPPED_SYNC_DISABLED
    async with require_session_factory()() as session:
        result = await service.declarer_droits_op(session, op_id)
    return {"op_id": op_id, **result}


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_declarer_droit_pdl(*, pdl_id: str) -> dict:
    """Declare the access right of one gas PDL (``PUT /pce/{pce}/droit_acces``)."""
    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.services import grdf_droit_acces as service

    if _sync_disabled(f"declaration of PDL {pdl_id}"):
        return SKIPPED_SYNC_DISABLED
    async with (
        require_session_factory()() as session,
        get_grdf_adict_client() as client,
    ):
        result = await service.declarer_droit_pdl(session, client, uuid.UUID(pdl_id))
    logger.info("GRDF declaration of PDL %s: %s", pdl_id, result)
    return {"pdl_id": pdl_id, **result}


@procrastinate_app.task(queue=GRDF_QUEUE, retry=grdf_retry_strategy())
async def grdf_revoquer_droits_consentement(*, consentement_id: str) -> dict:
    """Revoke at GRDF the live access rights of a revoked consent."""
    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.services import grdf_droit_acces as service

    if _sync_disabled(f"revocation of consent {consentement_id}"):
        return SKIPPED_SYNC_DISABLED
    async with (
        require_session_factory()() as session,
        get_grdf_adict_client() as client,
    ):
        result = await service.revoquer_droits_consentement(
            session, client, uuid.UUID(consentement_id)
        )
    return {"consentement_id": consentement_id, **result}


@procrastinate_app.periodic(
    cron=get_grdf_adict_settings().droits_sync_cron,
    queueing_lock=GRDF_SYNC_DROITS_LOCK,
)
@procrastinate_app.task(
    queue=GRDF_QUEUE,
    retry=grdf_retry_strategy(),
    lock=GRDF_SYNC_DROITS_LOCK,
)
async def grdf_sync_droits_daily(*, timestamp: int) -> dict:
    """Daily pass on the consents and their access rights.

    The consents reaching their end are expired and those ending soon are
    reminded first: a local rule, run whatever the kill switch says, whose
    failure never prevents the sync. Then the access rights GRDF holds are
    mirrored (``GET /droits_acces``).
    """
    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.services import grdf_droit_acces as service

    echeances = await _traiter_echeances()
    if _sync_disabled("access rights sync"):
        return {**SKIPPED_SYNC_DISABLED, "echeances": echeances}
    async with (
        require_session_factory()() as session,
        get_grdf_adict_client() as client,
    ):
        result = await service.sync_droits_acces(session, client)
    return {**result, "echeances": echeances}


async def _traiter_echeances() -> dict:
    """Expiry pass of the consents, isolated in its own session."""
    from app.services import consentement_expiration

    try:
        async with require_session_factory()() as session:
            return await consentement_expiration.traiter_echeances(session)
    except Exception:
        logger.exception("Consent expiry pass failed")
        return {"status": "failed"}
