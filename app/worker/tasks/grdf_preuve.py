"""GRDF ADICT consent proofs task.

``grdf_preuves_check`` sends to GRDF the proof of every access right under
control and warns the CSM about the ones left unsettled. It is deferred by
every sync of the access rights once they are mirrored (daily task and admin
run), so every day: the deadline alert depends on the date, not on a state
change. Business logic lives in ``app.services.grdf_preuve``.

A failure on one right is handled in the service (alert, next right); only a
transient ADICT failure outside of it is retried
(``app.worker.retry.grdf_retry_strategy``). No-op when
``GRDF_ADICT_SYNC_ENABLED`` is false.

Service modules are imported lazily inside the task, like the other GRDF
tasks (cold import cycles of the worker).
"""

import logging

from app.constants.grdf import GRDF_PREUVES_CHECK_LOCK
from app.core.settings import get_grdf_adict_settings
from app.worker.app import procrastinate_app
from app.worker.retry import grdf_retry_strategy
from app.worker.session import require_session_factory


logger = logging.getLogger(__name__)

GRDF_QUEUE = "grdf"
SKIPPED_SYNC_DISABLED = {"status": "skipped_sync_disabled"}


@procrastinate_app.task(
    queue=GRDF_QUEUE,
    retry=grdf_retry_strategy(),
    lock=GRDF_PREUVES_CHECK_LOCK,
)
async def grdf_preuves_check() -> dict:
    """Send the proofs GRDF asks for and alert on the unsettled ones."""
    from app.integrations.grdf.factory import get_grdf_adict_client
    from app.services import grdf_preuve as service

    if not get_grdf_adict_settings().sync_enabled:
        logger.info("GRDF proofs check skipped: sync disabled")
        return SKIPPED_SYNC_DISABLED
    async with (
        require_session_factory()() as session,
        get_grdf_adict_client() as client,
    ):
        return await service.verifier_preuves(session, client)
