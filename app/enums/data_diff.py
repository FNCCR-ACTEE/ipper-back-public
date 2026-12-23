"""Vocabulary of the team-data diff inbox (``data_diff``).

The inbox table is written by an external pipeline ("team data") and consumed
by the app's ingestion tasks. Three vocabularies live here:

- ``DataDiffTypeEnum``: what a diff does to its target row;
- ``DataDiffStatusEnum``: how far the consumer got with it;
- ``DataDiffSkipReasonEnum``: why a row was intentionally not applied.

The table stores the explicit ``insert`` / ``update`` / ``delete`` values:
``DataDiffTypeEnum`` is the only accepted spelling of a diff type, and the
payload validator parses the raw column with it — an unknown value is a
malformed payload, never a synonym to guess.
"""

from enum import Enum


class DataDiffTypeEnum(str, Enum):
    """Effect of a diff on its target row (``name == value`` convention)."""

    insert = "insert"
    update = "update"
    delete = "delete"


class DataDiffStatusEnum(str, Enum):
    """Processing status of a queue row.

    - ``pending``: waiting to be claimed;
    - ``processing``: claimed by a running drain;
    - ``processed``: applied;
    - ``skipped``: intentionally not applied (see ``skip_reason``).
    """

    pending = "pending"
    processing = "processing"
    processed = "processed"
    skipped = "skipped"


#: Statuses a row reaches once its processing is over: no automatic pass will
#: touch it again.
TERMINAL_STATUSES: tuple[DataDiffStatusEnum, ...] = (
    DataDiffStatusEnum.processed,
    DataDiffStatusEnum.skipped,
)


class DataDiffSkipReasonEnum(str, Enum):
    """Why a row was intentionally not applied.

    Data errors are recorded here and visible in the admin stats so the writer
    contract can be fixed. ``external_table`` is not an error: it records a
    deliberate no-op.
    """

    #: ``table_name`` is not in the applier registry.
    unknown_table = "unknown_table"
    #: A column in the payload does not exist on the target table.
    unknown_column = "unknown_column"
    #: Malformed payload: bad JSON shape, missing ``key``, bad geometry...
    invalid_payload = "invalid_payload"
    #: The ``key`` object is absent or empty.
    missing_key = "missing_key"
    #: ``update``/``delete`` target row does not exist.
    target_not_found = "target_not_found"
    #: Delete refused because the row carries user-authored data.
    delete_guarded = "delete_guarded"
    #: The current value no longer matches ``old`` and the conflict policy is to skip.
    conflict_skipped = "conflict_skipped"
    #: External table (``adresse``, ``rnb``, ``parcelle``): the inbox accepts
    #: its diffs, but a separate pipeline owns them — the applier must never
    #: map them onto an app table of the same name.
    external_table = "external_table"
