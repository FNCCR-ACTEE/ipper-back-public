"""Data-diff schemas package.

- ``payload``: the writer contract of the **app** tables (per-table key/patch
  models, validation entrypoint ``load_diff_payload``, ``ValidatedDiff``);
- ``external_payload``: the writer contract of the **external** tables
  (``adresse``, ``rnb``, ``parcelle``), applied to the merged ``referentiel_*``
  tables (``EXTERNAL_TABLE_SPECS``, validation entrypoint
  ``load_external_diff_payload``);
- ``queue``: response schemas of the admin endpoints (list, stats).
"""

from app.schemas.data_diff.external_payload import (
    EXTERNAL_TABLE_SPECS,
    ExternalTableSpec,
    load_external_diff_payload,
)
from app.schemas.data_diff.payload import (
    EXTERNAL_DIFF_TABLES,
    TABLE_SPECS,
    DiffPayloadError,
    DiffTableSpec,
    ExternalTableError,
    MissingKeyError,
    UnknownColumnError,
    UnknownTableError,
    ValidatedDiff,
    load_diff_payload,
)
from app.schemas.data_diff.queue import (
    DATA_DIFF_MAX_ERROR_LENGTH,
    DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH,
    DataDiffListParams,
    DataDiffListResponse,
    DataDiffResponse,
    DataDiffStatsResponse,
)


__all__ = [
    "DATA_DIFF_MAX_ERROR_LENGTH",
    "DATA_DIFF_MAX_PAYLOAD_PREVIEW_LENGTH",
    "EXTERNAL_DIFF_TABLES",
    "EXTERNAL_TABLE_SPECS",
    "TABLE_SPECS",
    "DataDiffListParams",
    "DataDiffListResponse",
    "DataDiffResponse",
    "DataDiffStatsResponse",
    "DiffPayloadError",
    "DiffTableSpec",
    "ExternalTableError",
    "ExternalTableSpec",
    "MissingKeyError",
    "UnknownColumnError",
    "UnknownTableError",
    "ValidatedDiff",
    "load_diff_payload",
    "load_external_diff_payload",
]
