from enum import Enum


class WorkerJobStatusEnum(str, Enum):
    """API status of a background worker job (shared wire vocabulary).

    Maps the Procrastinate job statuses to a stable vocabulary used by every
    endpoint exposing a job status: todo → queued, doing → running,
    succeeded/failed/cancelled kept as is, aborting/aborted → aborted.
    Application task-run rows (``admin_task_run``) store the same values.
    """

    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"
    aborted = "aborted"
