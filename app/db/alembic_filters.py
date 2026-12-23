"""Filters handed to Alembic autogenerate (``app/migrations/env.py``).

They live in the app package rather than in the Alembic environment module so
they can be imported — and tested — without an Alembic context.
"""

from typing import Any

import geoalchemy2


# Tables that belong to PostGIS or to Alembic itself: the app does not own them,
# so autogenerate must never propose to create or drop them.
IGNORED_TABLES = frozenset(
    {
        "spatial_ref_sys",
        "alembic_version",
        "topology",
        "layer",
    }
)


def _is_geometry_table_index(obj: Any) -> bool:
    """Whether the object is an index of a table that has a geometry column."""
    table = getattr(obj, "table", None)
    if table is None:
        return False
    return any(
        isinstance(column.type, geoalchemy2.types.Geometry) for column in table.columns
    )


def _uses_access_method(obj: Any, method: str) -> bool:
    return obj.dialect_options["postgresql"].get("using") == method


def include_object(obj, name, type_, reflected, compare_to) -> bool:
    """Keep foreign and unmanaged objects out of the autogenerate comparison.

    - the ``procrastinate_*`` tables and indexes (own migration, absent from the
      metadata: without the exclusion autogenerate would propose to drop them);
    - the PostGIS / Alembic tables listed in ``IGNORED_TABLES``;
    - the ``idx_*`` indexes of geometry tables, **unless** they use GIN: in
      practice the GiST index GeoAlchemy2 creates per geometry column (with the
      canonical ``idx_{table}_{column}`` name for a new table, and renamed by
      ``canonical_gist_indexes_on_spatial_columns`` for the pre-existing
      columns), so a database built from an older dump easily carries a legacy
      name — comparing them would report drift on it;
    - but **not** the GIN indexes of geometry tables: they are managed, declared
      by the model (``referentiel_rnb.cle_interop_ban``), so a database whose GIN
      index is missing or renamed is reported by ``alembic check``.
    """
    related_table = (
        name if type_ == "table" else getattr(getattr(obj, "table", None), "name", None)
    )
    # A column is judged by its table only: ``admin_task_run.procrastinate_job_id``
    # is an app column whose name happens to start with the prefix.
    own_name = None if type_ == "column" else name
    if (own_name and own_name.startswith("procrastinate_")) or (
        related_table and related_table.startswith("procrastinate_")
    ):
        return False
    if type_ == "table" and name in IGNORED_TABLES:
        return False
    if (
        type_ == "index"
        and name
        and name.startswith("idx_")
        and _is_geometry_table_index(obj)
        and not _uses_access_method(obj, "gin")
    ):
        return False
    return True
