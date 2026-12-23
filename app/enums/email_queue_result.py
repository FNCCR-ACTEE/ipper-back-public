import enum


class EmailQueueResultEnum(enum.StrEnum):
    """Outcome of queueing a transactional email on the worker.

    ``already_queued`` is a success for the caller: an identical job holding the
    same ``queueing_lock`` is still waiting, so the email will be sent. Only
    ``failed`` means nothing was queued.
    """

    queued = "queued"
    already_queued = "already_queued"
    failed = "failed"

    @property
    def is_queued(self) -> bool:
        """Whether the email is on its way (queued now or already waiting)."""
        return self is not EmailQueueResultEnum.failed
