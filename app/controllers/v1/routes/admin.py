import io
import logging
import shutil
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import StreamingResponse
from procrastinate.exceptions import AlreadyEnqueued
from procrastinate.jobs import Job
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.constants.grdf import GRDF_SYNC_DROITS_LOCK
from app.controllers.dependencies.authorization import current_user_dependency
from app.core.constants import DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS
from app.core.settings import (
    get_enedis_sge_settings,
    get_grdf_adict_settings,
    get_rnb_referentiel_settings,
)
from app.db.database import get_db
from app.enums.module import ModuleEnum
from app.enums.permission import PermissionEnum
from app.enums.schema_format import SchemaFormat
from app.enums.worker_job_status import WorkerJobStatusEnum
from app.exceptions.enedis import EnedisSyncDisabledError
from app.exceptions.grdf import GrdfSyncDisabledError
from app.schemas.admin_task import (
    ADMIN_TASK_RUN_MAX_ERROR_LENGTH,
    AdminTaskRunCreateResponse,
    AdminTaskRunListResponse,
    AdminTaskRunResponse,
)
from app.schemas.data_diff.queue import (
    DataDiffListParams,
    DataDiffListResponse,
    DataDiffStatsResponse,
)
from app.schemas.declaration_op_enfant import (
    DeclarationOpEnfantImportHorsPlateformeRequest,
    DeclarationOpEnfantImportHorsPlateformeResponse,
)
from app.schemas.referentiel import (
    ReferentielAdresseBdnbSyncQueryParams,
    ReferentielAdresseSyncQueryParams,
)
from app.schemas.user import UserResponse
from app.services import (
    grdf_preuve as grdf_preuve_service,
    worker_job as worker_job_service,
)
import app.services.admin_task as admin_task_service
from app.services.adoption_email import ADOPTION_EMAIL_LOCK
from app.services.authorization import authorize
from app.services.data_diff import queue as data_diff_queue_service
from app.services.declaration_op_enfant import import_declaration_hors_plateforme
from app.services.declaration_op_enfant_fichier import (
    validate_file_extension_or_raise,
    validate_file_size_or_raise,
)
from app.utils.schema_diagram import generate_schema
from app.worker.tasks.admin_task import run_admin_task
from app.worker.tasks.data_diff_external import DATA_DIFF_EXTERNAL_LOCK
from app.worker.tasks.referentiel_adresse_sync import REFERENTIEL_ADRESSE_SYNC_LOCK


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", dependencies=[Depends(current_user_dependency)])

MEDIA_TYPES: dict[SchemaFormat, str] = {
    SchemaFormat.svg: "image/svg+xml",
    SchemaFormat.png: "image/png",
}


def _user_display_name(user: UserResponse) -> str:
    """Human-readable user name, denormalized on the admin task run.

    Mirrors the formatting used by AuthContextMiddleware and
    ``consommation_pdl`` for denormalized user names: 'Prenom Nom' when
    both are present, email otherwise.
    """
    full_name = f"{user.prenom} {user.nom}".strip() if user.prenom and user.nom else ""
    return full_name or user.email


def _conflict_detail(base: str, job: Job | None) -> str:
    """409 detail naming the procrastinate job that holds the queueing lock.

    A 409 can be caused by a job the caller knows nothing about (e.g. the
    periodic ``sync_adresses_periodic`` cron shares the ``adresse-sync``
    lock and creates no ``admin_task_run`` row): naming the blocking job
    makes the rejection diagnosable without database access.
    """
    if job is None:
        return base
    return f"{base} (procrastinate job {job.id}, status: {job.status})"


def _reject_conflict(base_detail: str, job: Job | None) -> HTTPException:
    """Build the 409 for a queueing lock already held by another job."""
    return HTTPException(
        status_code=409,
        detail=_conflict_detail(base_detail, job),
    )


async def _ensure_lock_free(base_detail: str, lock: str, task_name: str) -> None:
    """Reject with 409 if a queued or running job holds ``lock``.

    The queueing lock unique index only guards jobs waiting in the queue;
    jobs currently executing on a live worker are rejected explicitly.
    Stalled ``doing`` jobs (their worker died mid-run) hold nothing and are
    ignored here; the worker startup sweep transitions them to ``failed``
    (see ``worker_job_service.reap_stalled_jobs``). The 409 detail names the
    blocking job so the situation is diagnosable from the API alone.
    """
    blocking_job = await worker_job_service.find_blocking_job(lock)
    if blocking_job is None:
        return
    logger.warning(
        "Refusing admin task '%s': queueing lock '%s' is held by "
        "procrastinate job %s (status=%s)",
        task_name,
        lock,
        blocking_job.id,
        blocking_job.status,
    )
    raise HTTPException(
        status_code=409,
        detail=_conflict_detail(base_detail, blocking_job),
    )


async def _enqueue_task(
    db: AsyncSession,
    *,
    current_user: UserResponse,
    task_name: str,
    lock: str,
    base_detail: str,
    params: dict | None = None,
) -> AdminTaskRunCreateResponse:
    """Create the run row, commit it, then defer the job under both locks.

    Committing before the defer lets a free worker pick the job up
    immediately and find its run row. A defer failure (e.g. a race on the
    queueing lock) drops the row so no orphan run stays behind.
    """
    await _ensure_lock_free(base_detail, lock, task_name)

    run = await admin_task_service.create_task_run(
        db,
        task_name,
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(
            run_id=str(run.id),
            task_name=task_name,
            params=params or {},
        )
    except Exception as exc:
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.get(
    "/schema-diagram",
    summary="Generate database schema ER diagram",
    description="Generate an ER diagram of the database schema from SQLAlchemy models. Superadmin only.",
    response_class=StreamingResponse,
    responses={
        200: {"description": "Schema diagram file"},
        403: {"description": "Access denied - superadmin required"},
        503: {"description": "Graphviz 'dot' binary is not available on the server"},
    },
    status_code=200,
)
async def get_schema_diagram(
    output_format: SchemaFormat = Query(
        default=SchemaFormat.svg, description="Output format"
    ),
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
) -> StreamingResponse:
    """Generate and return the database schema ER diagram."""
    if shutil.which("dot") is None:
        raise HTTPException(
            status_code=503,
            detail="Graphviz 'dot' binary is not installed on the server.",
        )

    dot = generate_schema()
    image_bytes = dot.pipe(format=output_format.value)

    buffer = io.BytesIO(image_bytes)
    media_type = MEDIA_TYPES[output_format]
    filename = f"ipper_schema.{output_format.value}"

    logger.info("Schema diagram generated in %s format", output_format.value)

    return StreamingResponse(
        buffer,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/sites/recompute",
    summary="Recompute all sites computed fields (background)",
    description="Enqueue a background recomputation of all site computed fields. Returns immediately with a run ID.",
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "A recompute is already running or queued"},
    },
    status_code=202,
)
async def recompute_all_sites(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background recomputation of computed fields for all sites."""
    lock = "recompute-all-sites"
    base_detail = "A recompute is already running or queued"

    # The queueing lock only covers jobs waiting in the queue; reject
    # explicitly while a recompute is executing.
    await _ensure_lock_free(base_detail, lock, "recompute_all_sites")

    run = await admin_task_service.create_task_run(
        db,
        "recompute_all_sites",
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(run_id=str(run.id), task_name="recompute_all_sites")
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            # Race fallback: a job with this queueing lock landed in the
            # queue between the guard above and the defer.
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/enedis/backfill",
    summary="Backfill Enedis readings for all consented OPs (background)",
    description=(
        "Enqueue a full-history Enedis backfill for every OP holding an "
        "active Enedis collection consent. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "A backfill is already running or queued"},
        503: {"description": "Enedis collection is globally disabled"},
    },
    status_code=202,
)
async def backfill_enedis_consents(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background Enedis backfill for all consented OPs."""
    if not get_enedis_sge_settings().sync_enabled:
        raise EnedisSyncDisabledError()

    lock = "backfill-enedis-consents"
    base_detail = "A backfill is already running or queued"

    # The queueing lock only covers jobs waiting in the queue; reject
    # explicitly while a backfill sweep is executing.
    await _ensure_lock_free(base_detail, lock, "backfill_enedis_consents")

    run = await admin_task_service.create_task_run(
        db,
        "backfill_enedis_consents",
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(run_id=str(run.id), task_name="backfill_enedis_consents")
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            # Race fallback: a job with this queueing lock landed in the
            # queue between the guard above and the defer.
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


def _ensure_grdf_sync_enabled() -> None:
    """Kill switch of the GRDF admin tasks (503)."""
    if not get_grdf_adict_settings().sync_enabled:
        raise GrdfSyncDisabledError()


async def _enqueue_grdf_admin_task(
    db: AsyncSession,
    current_user: UserResponse,
    *,
    task_name: str,
    lock: str,
    base_detail: str,
    params: dict | None = None,
) -> AdminTaskRunCreateResponse:
    """Create the ``admin_task_run`` row of a GRDF admin task and defer it.

    Same sequence as ``backfill_enedis_consents``: kill switch, lock guard,
    row committed before the defer, row dropped when the defer fails.
    """
    _ensure_grdf_sync_enabled()

    # The queueing lock only covers jobs waiting in the queue; reject
    # explicitly while the task is executing.
    await _ensure_lock_free(base_detail, lock, task_name)

    run = await admin_task_service.create_task_run(
        db,
        task_name,
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(
            run_id=str(run.id),
            task_name=task_name,
            # Job arguments unchanged for the tasks that take no parameter.
            **({"params": params} if params else {}),
        )
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            # Race fallback: a job with this queueing lock landed in the
            # queue between the guard above and the defer.
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/grdf/sync-droits",
    summary="Sync the GRDF access rights now (background)",
    description=(
        "Enqueue the mirror of the access rights GRDF holds for IPPER "
        "(tacit activations, refusals, revocations), without waiting for the "
        "daily task. A right turning `Active` chains into the sync of its "
        "technical and contractual data and the collection of its "
        "consumption history. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "An access rights sync is already running or queued"},
        503: {"description": "GRDF collection is globally disabled"},
    },
    status_code=202,
)
async def create_grdf_droits_sync_run(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background sync of the GRDF access rights."""
    return await _enqueue_grdf_admin_task(
        db,
        current_user,
        task_name="sync_grdf_droits",
        lock=GRDF_SYNC_DROITS_LOCK,
        base_detail="An access rights sync is already running or queued",
    )


@router.post(
    "/grdf/droits/{droit_id}/preuves",
    summary="Send the consent proof of a GRDF access right now (background)",
    description=(
        "Enqueue the transmission to GRDF of the consent proof behind one "
        "access right (`droit_id` is the IPPER identifier of the right). The "
        "daily task sends a proof once, when GRDF opens a control; this route "
        "sends it whether or not it was already sent, and is the way to send "
        "it again. GRDF refuses a proof it did not ask for: the run then ends "
        "`failed` with GRDF's message. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        404: {"description": "Unknown access right"},
        409: {
            "description": (
                "The right was never declared to GRDF, or a transmission for "
                "this right is already running or queued"
            )
        },
        503: {"description": "GRDF collection is globally disabled"},
    },
    status_code=202,
)
async def create_grdf_preuve_transmission_run(
    droit_id: UUID,
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue the transmission of the consent proof of one access right."""
    # The kill switch answers first, as on the other GRDF admin routes: the
    # right is not even looked up while the collection is suspended.
    _ensure_grdf_sync_enabled()
    await grdf_preuve_service.get_droit_transmissible(db, droit_id)
    return await _enqueue_grdf_admin_task(
        db,
        current_user,
        task_name="transmettre_grdf_preuve",
        lock=f"grdf-preuve-{droit_id}",
        base_detail="A transmission for this right is already running or queued",
        params={"droit_id": str(droit_id)},
    )


@router.post(
    "/grdf/backfill",
    summary="Backfill GRDF consumptions for all active access rights (background)",
    description=(
        "Enqueue the collection of the full GRDF consumption history of "
        "every gas PDL holding an `Active` access right and not backfilled "
        "yet. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "A backfill is already running or queued"},
        503: {"description": "GRDF collection is globally disabled"},
    },
    status_code=202,
)
async def create_grdf_backfill_run(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background GRDF consumption backfill."""
    return await _enqueue_grdf_admin_task(
        db,
        current_user,
        task_name="backfill_grdf_consents",
        lock="backfill-grdf-consents",
        base_detail="A backfill is already running or queued",
    )


@router.post(
    "/enedis/verify-pdls",
    summary="Verify all electricity PDLs against Enedis (background)",
    description=(
        "Enqueue the Enedis DTC verification of the electricity PDLs whose "
        "identifier is a 14-digit PRM. Fills the computed `distributeur` and "
        "`est_communicant` fields; each verified Enedis PDL under an "
        "active Enedis consent then chains into its readings backfill. "
        "A verification never expires: by default only PDLs never verified "
        "(`distributeurVerifieAt` null) are picked, `force=true` re-checks "
        "every PRM PDL. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "A verification sweep is already running or queued"},
    },
    status_code=202,
)
async def verify_enedis_pdls(
    force: bool = Query(
        False,
        description=(
            "Re-vérifie aussi les PDL déjà vérifiés (par défaut seuls les PDL "
            "jamais vérifiés sont repassés)"
        ),
    ),
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background Enedis verification of the electricity PDLs."""
    lock = "verify-enedis-pdls"

    if await worker_job_service.has_running_job(lock):
        raise HTTPException(
            status_code=409,
            detail="A verification sweep is already running or queued",
        )

    run = await admin_task_service.create_task_run(
        db,
        "verify_enedis_pdls",
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(
            run_id=str(run.id),
            task_name="verify_enedis_pdls",
            params={"force": force},
        )
    except Exception as exc:
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            raise HTTPException(
                status_code=409,
                detail="A verification sweep is already running or queued",
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/adoption-emails/send",
    summary="Send the adoption emails now (background)",
    description=(
        "Enqueue one sweep of the adoption emails (first action J+5, "
        "inventory J+14, inactivity reminder) without waiting for the daily "
        "weekday slot. Every other rule of the daily sweep applies: one send "
        "per account and template, within the days following its due day. Returns "
        "immediately with a run ID; the run result holds the emails sent and "
        "failed per template."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "An adoption emails sweep is already running or queued"},
    },
    status_code=202,
)
async def send_adoption_emails_now(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue an on-demand sweep of the adoption emails."""
    task_name = "send_adoption_emails"
    lock = ADOPTION_EMAIL_LOCK
    base_detail = "An adoption emails sweep is already running or queued"

    # Same lock as the daily sweep: the queueing lock only covers jobs waiting
    # in the queue, so a sweep being executed is rejected explicitly.
    await _ensure_lock_free(base_detail, lock, task_name)

    run = await admin_task_service.create_task_run(
        db,
        task_name,
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(run_id=str(run.id), task_name=task_name)
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/adresses/sync",
    summary="Synchronize addresses with the referentiel (background)",
    description=(
        "Enqueue a background synchronization of the ``adresse`` table: "
        "refresh every address referenced by a site or building from the "
        "``referentiel_adresse`` table and prune rows that are no longer "
        "referenced. Returns immediately with a run ID."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {"description": "An adresse sync is already running or queued"},
    },
    status_code=202,
)
async def sync_adresses(
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background referential synchronization of all addresses."""
    lock = "adresse-sync"
    base_detail = "An adresse sync is already running or queued"

    # The queueing lock only covers jobs waiting in the queue; reject
    # explicitly while a sync is executing.
    await _ensure_lock_free(base_detail, lock, "sync_adresses")

    run = await admin_task_service.create_task_run(
        db,
        "sync_adresses",
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(run_id=str(run.id), task_name="sync_adresses")
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            # Race fallback: a job with this queueing lock landed in the
            # queue between the guard above and the defer.
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/referentiels/adresses/sync",
    summary="Synchronize referentiel_adresse from the BAN and the BDNB (background)",
    description=(
        "Enqueue a background synchronization of ``referentiel_adresse``: "
        "merge the national BAN file with the BDNB address table and apply "
        "only what changed. ``dryRun=true`` compares and counts without "
        "writing and records no watermark: the sources of the last real "
        "merge stay the reference, so the next run still skips them; "
        "``force=true`` merges even when the sources are the ones the last "
        "run merged; "
        "``allowMassDelete=true`` lifts the mass-deletion circuit breaker. "
        "Returns immediately with a run ID; a run already holding the shared "
        "lock (periodic or another manual run) or a disabled sync is refused "
        "with 409. The run is executed once: unlike the periodic pass, a "
        "transient failure is recorded on the run and not retried."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {
            "description": (
                "A referentiel adresse sync is already running or queued,"
                " or the sync is disabled"
            )
        },
    },
    status_code=202,
)
async def refresh_referentiel_adresse(
    params: Annotated[ReferentielAdresseSyncQueryParams, Query()],
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background synchronization of ``referentiel_adresse``."""
    if not get_rnb_referentiel_settings().ban_sync_enabled:
        raise HTTPException(
            status_code=409,
            detail=("The address referentiel sync is disabled: BAN_SYNC_ENABLED=false"),
        )
    return await _enqueue_task(
        db,
        current_user=current_user,
        task_name="sync_referentiel_adresse",
        lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
        base_detail="A referentiel adresse sync is already running or queued",
        params={
            "dry_run": params.dry_run,
            "force": params.force,
            "allow_mass_delete": params.allow_mass_delete,
        },
    )


@router.post(
    "/referentiels/adresses-bdnb/sync",
    summary="Reload referentiel_adresse_bdnb from the BDNB archive (background)",
    description=(
        "Enqueue a background reload of ``referentiel_adresse_bdnb`` from "
        "the BDNB address archive. Skipped when the archive ETag is the one "
        "the last succeeded run loaded, unless ``force=true``. Returns "
        "immediately with a run ID; a run already holding the shared lock "
        "(periodic or another manual run) or a disabled sync is refused "
        "with 409. The run is executed once: unlike the periodic pass, a "
        "transient failure is recorded on the run and not retried."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {
            "description": (
                "A referentiel adresse BDNB sync is already running or queued,"
                " or the sync is disabled"
            )
        },
    },
    status_code=202,
)
async def refresh_referentiel_adresse_bdnb(
    params: Annotated[ReferentielAdresseBdnbSyncQueryParams, Query()],
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue a background reload of ``referentiel_adresse_bdnb``."""
    if not get_rnb_referentiel_settings().bdnb_sync_enabled:
        raise HTTPException(
            status_code=409,
            detail=(
                "The BDNB address referentiel sync is disabled: BDNB_SYNC_ENABLED=false"
            ),
        )
    return await _enqueue_task(
        db,
        current_user=current_user,
        task_name="sync_referentiel_adresse_bdnb",
        lock=REFERENTIEL_ADRESSE_SYNC_LOCK,
        base_detail=("A referentiel adresse BDNB sync is already running or queued"),
        params={"force": params.force},
    )


@router.get(
    "/task-runs/{run_id}",
    summary="Get admin task run status",
    description=(
        "Return the full status and result of a background admin task run. "
        "The ``error`` field is truncated to "
        f"{ADMIN_TASK_RUN_MAX_ERROR_LENGTH} characters in the response "
        "(the full error is kept in the database)."
    ),
    response_model=AdminTaskRunResponse,
    responses={
        200: {"description": "Task run details"},
        403: {"description": "Access denied"},
        404: {"description": "Task run not found"},
    },
)
async def get_task_run(
    run_id: UUID,
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
):
    """Return the status and result of an admin task run.

    While the row is not terminal, the status is derived live from the
    Procrastinate job (shared vocabulary), so ``running`` is observable even
    between the row's bookkeeping commits. The ``error`` field is truncated
    in the response (see ``ADMIN_TASK_RUN_MAX_ERROR_LENGTH``); the database
    keeps the full value.
    """
    run = await admin_task_service.get_task_run(db, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Task run not found")

    response = AdminTaskRunResponse.model_validate(run)
    if (
        response.status
        not in (WorkerJobStatusEnum.succeeded, WorkerJobStatusEnum.failed)
        and run.procrastinate_job_id is not None
    ):
        job = await worker_job_service.get_job(run.procrastinate_job_id)
        if job is not None:
            response.status = worker_job_service.map_job_status(job.status)
    return response


@router.get(
    "/task-runs",
    summary="List admin task runs",
    description=(
        "List recent background admin task runs, optionally filtered by task "
        "name. Each run's ``error`` field is truncated to "
        f"{ADMIN_TASK_RUN_MAX_ERROR_LENGTH} characters in the response "
        "(the full error is kept in the database)."
    ),
    response_model=AdminTaskRunListResponse,
    responses={
        200: {"description": "List of recent task runs"},
        403: {"description": "Access denied"},
    },
)
async def list_task_runs(
    task_name: str | None = Query(default=None, alias="taskName"),
    limit: int = Query(default=20, ge=1, le=100),
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
):
    """List recent admin task runs, with optional task name filter."""
    runs = await admin_task_service.list_task_runs(db, task_name=task_name, limit=limit)
    return AdminTaskRunListResponse(
        items=[AdminTaskRunResponse.model_validate(r) for r in runs]
    )


@router.get(
    "/data-diff/stats",
    summary="Data-diff queue health",
    description=(
        "Counts by status, the age of the oldest ``pending`` row and the last "
        "``processed`` timestamp: the backlog signal of the data-team exchange "
        "(``pending_by_table`` shows which family is falling behind)."
    ),
    response_model=DataDiffStatsResponse,
    responses={
        200: {"description": "Queue health"},
        403: {"description": "Access denied"},
    },
)
async def get_data_diff_stats(
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> DataDiffStatsResponse:
    """Return the health of the ``data_diff`` inbox."""
    return await data_diff_queue_service.collect_stats(db)


@router.get(
    "/data-diff",
    summary="List data-diff queue rows",
    description=(
        "Most recent queue rows, newest first, optionally filtered by status "
        "and table. ``payload_preview`` is a truncated ``json.dumps`` of the "
        "row's payload and ``last_error`` is truncated too (the database keeps "
        "the full values); the payload is kept once a row is processed."
    ),
    response_model=DataDiffListResponse,
    responses={
        200: {"description": "Queue rows"},
        403: {"description": "Access denied"},
    },
)
async def list_data_diffs(
    params: Annotated[DataDiffListParams, Query()],
    _auth=authorize(PermissionEnum.read, ModuleEnum.administration, op_from="global"),
    db: AsyncSession = Depends(get_db),
) -> DataDiffListResponse:
    """List the most recent data-diff rows for diagnostics."""
    items = await data_diff_queue_service.get_diffs(
        db,
        status=params.status,
        table_name=params.table_name,
        limit=params.limit,
    )
    return DataDiffListResponse(items=items)


@router.post(
    "/data-diff/external/drain",
    summary="Apply the external data diffs to the referentiel data (background)",
    description=(
        "Enqueue the drain of the external ``data_diff`` rows (``adresse``, "
        "``rnb``, ``parcelle``) to the ``referentiel_*`` tables of the main "
        "database. ``dryRun=true`` "
        "(also accepted as ``dry_run``) validates and classifies without "
        "writing and does not consume the queue: the claimed rows go back to "
        "``pending`` unchanged (payload and diagnostics kept), a later live "
        "run applies them. Returns immediately with a run ID; a drain already "
        "holding the shared lock (a periodic pass, another manual run) is "
        "refused with 409, as is a disabled drain."
    ),
    response_model=AdminTaskRunCreateResponse,
    responses={
        202: {"description": "Task enqueued successfully"},
        403: {"description": "Access denied"},
        409: {
            "description": "A drain is already running or queued, or the drain is disabled"
        },
    },
    status_code=202,
)
async def drain_external_data_diff(
    dry_run: bool | None = Query(
        default=None,
        alias="dryRun",
        description=(
            "Validate and classify without writing (default: false; the "
            "claimed rows then go back to pending unchanged)."
        ),
    ),
    # The runbook of docs/data-diff-external-applier.md spells it ``dry_run``.
    # Accepting it (hidden from the schema, which documents ``dryRun`` only)
    # matters: a silently ignored ``dry_run=true`` would write to the
    # referentiels instead of validating the backlog.
    runbook_dry_run: bool | None = Query(
        default=None, alias="dry_run", include_in_schema=False
    ),
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
):
    """Enqueue the external data-diff drain."""
    if (
        dry_run is not None
        and runbook_dry_run is not None
        and dry_run != runbook_dry_run
    ):
        # Two spellings, two answers: refuse instead of picking one silently
        # (this endpoint is the one that triggers writes).
        raise HTTPException(
            status_code=422,
            detail="Conflicting dryRun and dry_run query parameters",
        )
    is_dry_run = dry_run if dry_run is not None else bool(runbook_dry_run)

    settings = get_rnb_referentiel_settings()
    # Same guard as the service (`app.services.data_diff.external`): the manual
    # trigger must not be laxer nor stricter than the periodic tick, or an
    # operator would act on a 409 that means nothing.
    if not settings.data_diff_external_enabled:
        raise HTTPException(
            status_code=409,
            detail=(
                "The external data-diff drain is disabled: "
                "DATA_DIFF_EXTERNAL_ENABLED=false"
            ),
        )

    lock = DATA_DIFF_EXTERNAL_LOCK
    task_name = "drain_external_diffs"
    base_detail = "An external data-diff drain is already running or queued"

    # The queueing lock only covers jobs waiting in the queue; reject
    # explicitly while a drain is executing.
    await _ensure_lock_free(base_detail, lock, task_name)

    run = await admin_task_service.create_task_run(
        db,
        task_name,
        triggered_by_id=current_user.id,
        triggered_by_name=_user_display_name(current_user),
    )
    # Commit before deferring: a free worker may pick the job up immediately
    # and must find the row.
    await db.commit()

    try:
        job_id = await run_admin_task.configure(
            queueing_lock=lock, lock=lock
        ).defer_async(
            run_id=str(run.id),
            task_name=task_name,
            params={"dry_run": is_dry_run},
        )
    except Exception as exc:
        # Drop the row we just created: no job will ever process it.
        await db.delete(run)
        await db.commit()
        if isinstance(exc, AlreadyEnqueued):
            # Race fallback: a job with this queueing lock landed in the
            # queue between the guard above and the defer.
            raise _reject_conflict(
                base_detail, await worker_job_service.find_blocking_job(lock)
            )
        raise

    run.procrastinate_job_id = job_id
    await db.commit()

    return AdminTaskRunCreateResponse(
        run_id=run.id,
        job_id=job_id,
        status=run.status,
    )


@router.post(
    "/declarations-op-enfants/import-hors-plateforme",
    summary="Import a SIREN file received outside the platform on behalf of an OP",
    description=(
        "Back-office import (IS-2005) for a perimeter file the IPPER team received "
        "by email (support / CSM mailbox) instead of through the platform. "
        "`multipart/form-data`: the `file` (`.csv` or `.xlsx`, 1 Mo max, SIREN in "
        "column A) plus the form fields `opId` (the parent OP), `expediteur` (who "
        "sent the file, free text) and the optional `commentaire` (e.g. « reçu "
        "sur support@ipper.fr le 14/10 »).\n\n"
        "The file goes through the same check as `POST "
        "/declarations-op-enfants/{op_id}/controle-fichier` (`format_incorrect`, "
        "`introuvable`, `op_parent` for the OP itself and its ancestors, "
        "duplicates), then the retained SIRENs **replace "
        "the whole perimeter of the OP** and the inherited roles are resynced, "
        "exactly like a user import (`source=import_utilisateur`). The former "
        "children leave the perimeter but their data is untouched; a file that "
        "keeps no known collectivité is refused (422) so an import can never empty "
        "a perimeter. Imports are repeatable (no 409).\n\n"
        "A declaration is recorded `accepted` with `source="
        "import_ipper_hors_plateforme`, declared and processed by the acting admin, "
        "and carries the sender, the comment, the file name and the check result. "
        "It is listed in the back-office verification queue (`GET "
        "/declarations-op-enfants/verifications`) directly `verifie` by the "
        "acting admin: no CSM email, nothing left to check. The response returns "
        "that declaration and the check result (ignored lines, duplicates)."
    ),
    response_model=DeclarationOpEnfantImportHorsPlateformeResponse,
    status_code=201,
    responses={
        201: {"description": "Perimeter replaced and declaration recorded"},
        403: {"description": "Access denied - must be an IPPER global admin"},
        404: {"description": "Organisme public not found"},
        413: {
            "description": (
                "File too large (max 1 Mo, or .xlsx declaring more than 20 Mo "
                "once decompressed)"
            )
        },
        415: {"description": "Unsupported file format (.csv or .xlsx expected)"},
        422: {
            "description": (
                "Missing or invalid form field, unreadable file, or file with no "
                "known collectivité"
            )
        },
    },
)
async def create_declaration_op_enfant_import_hors_plateforme(
    file: Annotated[
        UploadFile, File(description="Fichier .csv ou .xlsx, SIREN en colonne A")
    ],
    # Scalar form fields: a Pydantic model declared with Form() is embedded as a
    # single part when a File() is also declared, so the fields are listed here
    # and validated through the request schema below (same 422 shape).
    op_id: Annotated[
        str,
        Form(
            alias="opId",
            description="SIREN de l'OP parent pour le compte duquel le fichier est importé",
        ),
    ],
    expediteur: Annotated[
        str, Form(description="Expéditeur du fichier (nom et/ou email), texte libre")
    ],
    commentaire: Annotated[
        str | None,
        Form(
            description=(
                "Commentaire libre optionnel, ex. « envoyé par J. Dupont par email "
                "le 14/10 »"
            )
        ),
    ] = None,
    current_user: UserResponse = authorize(
        PermissionEnum.write, ModuleEnum.administration, op_from="global"
    ),
    db: AsyncSession = Depends(get_db),
) -> DeclarationOpEnfantImportHorsPlateformeResponse:
    """Check the file, replace the OP perimeter and record the traced declaration."""
    try:
        payload = DeclarationOpEnfantImportHorsPlateformeRequest(
            op_id=op_id, expediteur=expediteur, commentaire=commentaire
        )
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc

    # Same sequence as the user-facing file check: reject the format before
    # reading anything, then read at most MAX + 1 bytes so an oversized upload
    # is detected without buffering it entirely.
    validate_file_extension_or_raise(file.filename)
    content = await file.read(DECLARATION_OP_ENFANT_FICHIER_MAX_OCTETS + 1)
    validate_file_size_or_raise(len(content))
    return await import_declaration_hors_plateforme(
        db=db,
        admin_user=current_user,
        payload=payload,
        filename=file.filename,
        content=content,
    )
