"""Real-connector tests for locked adresse cache replacements."""

from uuid import uuid4

from procrastinate import PsycopgConnector
from procrastinate.jobs import Status

from app.worker.app import build_conninfo, procrastinate_app
from app.worker.tasks.admin_task import run_admin_task
from app.worker.tasks.adresse_sync import (
    ADRESSE_SYNC_LOCK,
    ADRESSE_SYNC_QUEUE,
    adresse_cache_refresh_succeeded,
    defer_sync_adresses,
    sync_adresses_periodic,
)


async def test_replacement_is_fetchable_after_the_locked_job_fails(
    test_db_session_scope,
):
    """GIVEN a doing job holding the adresse sync lock and its todo replacement
    WHEN the doing job fails
    THEN the replacement is fetched and can run: the two do not strand each
    other."""
    connector = PsycopgConnector(conninfo=build_conninfo(), min_size=0, max_size=2)
    with procrastinate_app.replace_connector(connector):
        async with procrastinate_app.open_async():
            manager = procrastinate_app.job_manager
            worker_id = await manager.register_worker()
            try:
                first_id = await sync_adresses_periodic.configure(
                    lock=ADRESSE_SYNC_LOCK,
                    queueing_lock=ADRESSE_SYNC_LOCK,
                    schedule_in={"seconds": 0},
                ).defer_async(timestamp=1, attempt=0)
                first = await manager.fetch_job(
                    queues=[ADRESSE_SYNC_QUEUE], worker_id=worker_id
                )
                assert first is not None
                assert first.id == first_id

                second_id, already_queued = await defer_sync_adresses(timestamp=2)
                assert already_queued is False
                jobs = await manager.list_jobs_async(task=sync_adresses_periodic.name)
                assert any(job.id == second_id for job in jobs)

                await manager.finish_job_by_id_async(
                    job_id=first_id, status=Status.FAILED, delete_job=False
                )
                second = await manager.fetch_job(
                    queues=[ADRESSE_SYNC_QUEUE], worker_id=worker_id
                )

                assert second is not None
                assert second.id == second_id
                await manager.finish_job_by_id_async(
                    job_id=second_id, status=Status.SUCCEEDED, delete_job=False
                )
            finally:
                await manager.unregister_worker(worker_id)


async def test_pending_manual_sync_is_reused_instead_of_crashing(
    test_db_session_scope,
):
    """GIVEN a pending manual sync holding the adresse sync lock
    WHEN a refresh is deferred
    THEN the waiting manual job is reused instead of crashing, and once it has
    failed a fresh recovery job is deferred."""
    connector = PsycopgConnector(conninfo=build_conninfo(), min_size=0, max_size=2)
    with procrastinate_app.replace_connector(connector):
        async with procrastinate_app.open_async():
            manager = procrastinate_app.job_manager
            older_id = await sync_adresses_periodic.configure(
                lock=ADRESSE_SYNC_LOCK, queueing_lock=ADRESSE_SYNC_LOCK
            ).defer_async(timestamp=1, attempt=1)
            await manager.finish_job_by_id_async(
                job_id=older_id, status=Status.SUCCEEDED, delete_job=False
            )
            manual_id = await run_admin_task.configure(
                lock=ADRESSE_SYNC_LOCK, queueing_lock=ADRESSE_SYNC_LOCK
            ).defer_async(run_id=str(uuid4()), task_name="sync_adresses", params={})

            assert await defer_sync_adresses() == (
                manual_id,
                True,
            )

            await manager.finish_job_by_id_async(
                job_id=manual_id, status=Status.FAILED, delete_job=False
            )
            assert await adresse_cache_refresh_succeeded() is False

            recovery_id, already_queued = await defer_sync_adresses()
            assert already_queued is False
            assert recovery_id > manual_id
            await manager.finish_job_by_id_async(
                job_id=recovery_id, status=Status.SUCCEEDED, delete_job=False
            )


async def test_pending_periodic_job_is_reused(test_db_session_scope):
    """GIVEN a pending periodic adresse sync job
    WHEN a refresh is deferred
    THEN the pending job's id is returned and reported as already queued."""
    connector = PsycopgConnector(conninfo=build_conninfo(), min_size=0, max_size=2)
    with procrastinate_app.replace_connector(connector):
        async with procrastinate_app.open_async():
            manager = procrastinate_app.job_manager
            periodic_id = await sync_adresses_periodic.configure(
                lock=ADRESSE_SYNC_LOCK, queueing_lock=ADRESSE_SYNC_LOCK
            ).defer_async(timestamp=1, attempt=0)

            assert await defer_sync_adresses() == (periodic_id, True)

            await manager.finish_job_by_id_async(
                job_id=periodic_id, status=Status.SUCCEEDED, delete_job=False
            )
