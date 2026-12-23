"""Unit tests for the Alembic autogenerate filters.

``include_object`` decides what ``alembic check`` compares. Two decisions matter
for the geographic reference tables:

- the **GiST** index of a geometry column is created by GeoAlchemy2 and its
  canonical name is enforced by the ``canonical_gist_indexes_on_spatial_columns``
  migration, so comparing it would report drift on every legacy name → excluded;
- the **GIN** index of ``referentiel_rnb.cle_interop_ban`` is declared by the
  model → compared, so a missing or renamed GIN index is reported by
  ``alembic check``.
"""

from geoalchemy2 import Geometry
from sqlalchemy import Column, Index, Integer, MetaData, String, Table, text

from app.db.alembic_filters import include_object
from app.db.base import Base, ReferentielBase
from app.models.admin_task_run import AdminTaskRun
from app.models.referentiel import (
    ReferentielAdresse,
    ReferentielParcelle,
    ReferentielRnb,
)


def _included(obj, name: str, type_: str) -> bool:
    return include_object(obj, name, type_, reflected=False, compare_to=None)


def _index(model, name: str) -> Index:
    return next(index for index in model.__table__.indexes if index.name == name)


def _geometry_table_with_index(name: str, **index_kwargs) -> tuple[Table, Index]:
    """A scratch table carrying one geometry column and one index on it.

    The geometry column declares ``spatial_index=False`` so GeoAlchemy2 does not
    add its own index next to the one under test.
    """
    scratch = Table(
        f"scratch_{name}",
        ReferentielBase.metadata,
        Column("rnb_id", String, primary_key=True),
        Column(
            "emprise",
            Geometry(geometry_type="MULTIPOLYGON", srid=4326, spatial_index=False),
        ),
        Index(name, "emprise", **index_kwargs),
    )
    return scratch, next(iter(scratch.indexes))


class TestReferentielTables:
    def test_the_three_tables_are_compared(self):
        for model in (ReferentielRnb, ReferentielAdresse, ReferentielParcelle):
            assert _included(model.__table__, model.__tablename__, "table") is True

    def test_the_gin_index_is_managed(self):
        assert (
            _included(
                _index(ReferentielRnb, "idx_referentiel_rnb_cle_interop_ban"),
                "idx_referentiel_rnb_cle_interop_ban",
                "index",
            )
            is True
        )

    def test_gist_indexes_are_not_compared(self):
        for model, name in (
            (ReferentielRnb, "idx_referentiel_rnb_emprise"),
            (ReferentielRnb, "idx_referentiel_rnb_position"),
            (ReferentielAdresse, "idx_referentiel_adresse_position"),
            (ReferentielParcelle, "idx_referentiel_parcelle_emprise"),
        ):
            assert _included(_index(model, name), name, "index") is False

    def test_a_gist_index_under_a_legacy_name_is_ignored(self):
        """The GiST indexes may still carry their pre-rename name
        (``idx_rnb_emprise``): that must not be reported as drift."""
        scratch, index = _geometry_table_with_index(
            "idx_rnb_emprise", postgresql_using="gist"
        )
        try:
            assert _included(index, "idx_rnb_emprise", "index") is False
        finally:
            ReferentielBase.metadata.remove(scratch)

    def test_an_index_without_an_access_method_stays_unmanaged(self):
        """A reflected index whose access method cannot be read is excluded, not
        reported: the safe direction."""
        scratch, index = _geometry_table_with_index("idx_scratch_no_method")
        try:
            assert _included(index, "idx_scratch_no_method", "index") is False
        finally:
            ReferentielBase.metadata.remove(scratch)

    def test_an_ix_named_gin_index_is_compared(self):
        """The exclusion is about the ``idx_`` prefix, not about GIN in general."""
        scratch, index = _geometry_table_with_index(
            "ix_scratch_gin", postgresql_using="gin"
        )
        try:
            assert _included(index, "ix_scratch_gin", "index") is True
        finally:
            ReferentielBase.metadata.remove(scratch)


class TestAppSchema:
    def test_a_regular_index_is_compared(self):
        table = Table(
            "scratch_index_table",
            Base.metadata,
            Column("id", Integer, primary_key=True),
            Column("nom", String),
            Index("ix_scratch_index_table_nom", "nom"),
        )
        try:
            assert (
                _included(
                    table.indexes.copy().pop(), "ix_scratch_index_table_nom", "index"
                )
                is True
            )
        finally:
            Base.metadata.remove(table)

    def test_a_gist_index_of_an_app_geometry_table_is_ignored(self):
        """``site.emprise`` and friends keep their GeoAlchemy2-managed index."""
        site_table = Base.metadata.tables["site"]
        gist = next(
            index for index in site_table.indexes if index.name == "idx_site_emprise"
        )

        assert _included(gist, "idx_site_emprise", "index") is False

    def test_partial_index_predicate_survives(self):
        """A non-``idx_`` index is compared, whatever its table."""
        table = Table(
            "scratch_partial_table",
            Base.metadata,
            Column("id", Integer, primary_key=True),
            Column("status", String),
            Index(
                "ix_scratch_partial_status",
                "status",
                postgresql_where=text("status = 'pending'"),
            ),
        )
        try:
            assert (
                _included(
                    table.indexes.copy().pop(), "ix_scratch_partial_status", "index"
                )
                is True
            )
        finally:
            Base.metadata.remove(table)


class TestForeignObjects:
    def test_the_procrastinate_schema_is_ignored(self):
        assert (
            include_object(
                None, "procrastinate_jobs", "table", reflected=True, compare_to=None
            )
            is False
        )

    def test_an_app_column_named_with_the_procrastinate_prefix_is_compared(self):
        """GIVEN an app table column whose name starts with ``procrastinate_``
        WHEN the filter judges it
        THEN it is compared: a column is judged by its table, so its comment
        and type changes reach the migrations."""
        column = AdminTaskRun.__table__.columns["procrastinate_job_id"]

        assert _included(column, "procrastinate_job_id", "column") is True

    def test_a_column_of_a_procrastinate_table_is_ignored(self):
        """GIVEN a column of a ``procrastinate_*`` table
        WHEN the filter judges it
        THEN it stays out of the comparison, like its table."""
        table = Table("procrastinate_jobs", MetaData(), Column("id", Integer))

        assert _included(table.columns["id"], "id", "column") is False

    def test_the_postgis_table_is_ignored(self):
        table = Table(
            "spatial_ref_sys",
            MetaData(),
            Column("srid", Integer, primary_key=True),
        )

        assert _included(table, "spatial_ref_sys", "table") is False
