import enum


class MandateStatusEnum(enum.StrEnum):
    not_applicable = "not_applicable"
    pending = "pending"
    terminated = "terminated"
    not_requested = "not_requested"
