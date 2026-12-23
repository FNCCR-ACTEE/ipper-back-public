import enum


class SiteBatchDeleteStatutEnum(enum.StrEnum):
    """Per-site outcome of ``POST /sites/batch-delete``."""

    success = "success"
    failure = "failure"
