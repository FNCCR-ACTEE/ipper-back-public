"""Unit tests for the geographic reference models (schema introspection, no database).

The ``referentiel_*`` tables hold a copy of the reference dataset. These tests
pin the details that are easy to lose and that the operational load and
``alembic check`` depend on: the exact column types (``rnb_id`` is an unbounded
``varchar``, ``cle_interop_ban`` is a ``text[]``), the ``hauteur`` comment, the
absence of audit columns and foreign keys, and the canonical names of the
primary keys and indexes.
"""

from geoalchemy2 import Geometry
from sqlalchemy import ARRAY, Float, Integer, MetaData, String, Text
from sqlalchemy.dialects.postgresql import TEXT

from app.db.base import Base, ReferentielBase
from app.enums.diagram_group import DiagramGroup
from app.models.referentiel import (
    ReferentielAdresse,
    ReferentielAdresseBdnb,
    ReferentielParcelle,
    ReferentielRnb,
)


REFERENTIEL_MODELS = (
    ReferentielRnb,
    ReferentielAdresse,
    ReferentielAdresseBdnb,
    ReferentielParcelle,
)


def _indexes(model) -> dict[str, object]:
    return {index.name: index for index in model.__table__.indexes}


class TestReferentielBase:
    def test_reference_tables_live_on_their_own_metadata(self):
        """GIVEN the reference models
        WHEN their metadata is inspected
        THEN they are registered on ReferentielBase, not on the app metadata
        (Base injects created_at/updated_at, these tables must not have them).
        """
        assert ReferentielBase is not Base
        assert not issubclass(ReferentielBase, Base)
        assert isinstance(ReferentielBase.metadata, MetaData)
        assert ReferentielBase.metadata is not Base.metadata

        for model in REFERENTIEL_MODELS:
            assert model.metadata is ReferentielBase.metadata
            assert model.__table__.name not in Base.metadata.tables

    def test_the_naming_convention_is_the_app_one(self):
        """Same convention, so the constraints and indexes stay canonical."""
        assert (
            ReferentielBase.metadata.naming_convention
            == Base.metadata.naming_convention
        )

    def test_audit_columns_are_absent(self):
        for model in REFERENTIEL_MODELS:
            columns = set(model.__table__.columns.keys())
            assert columns.isdisjoint({"created_at", "updated_at"})

    def test_no_foreign_key_to_the_app_tables(self):
        """The dataset is replaced wholesale: no FK, by design."""
        for model in REFERENTIEL_MODELS:
            assert model.__table__.foreign_key_constraints == set()
            assert not any(column.foreign_keys for column in model.__table__.columns)

    def test_every_model_is_grouped_as_referentiel(self):
        for model in REFERENTIEL_MODELS:
            assert model.__table_group__ is DiagramGroup.referentiel


class TestReferentielRnbModel:
    def test_table_and_primary_key(self):
        assert ReferentielRnb.__tablename__ == "referentiel_rnb"
        assert [
            column.name for column in ReferentielRnb.__table__.primary_key.columns
        ] == ["rnb_id"]
        assert ReferentielRnb.__table__.primary_key.name == "referentiel_rnb_pkey"

    def test_rnb_id_is_an_unbounded_varchar(self):
        """No constraint bounds the length (not String(15)): a longer identifier
        of a future dataset must be accepted."""
        column = ReferentielRnb.__table__.columns["rnb_id"]

        assert isinstance(column.type, String)
        assert column.type.length is None
        assert column.nullable is False

    def test_geometries_are_wgs84(self):
        emprise = ReferentielRnb.__table__.columns["emprise"]
        position = ReferentielRnb.__table__.columns["position"]

        assert isinstance(emprise.type, Geometry)
        assert emprise.type.geometry_type == "MULTIPOLYGON"
        assert emprise.type.srid == 4326
        assert emprise.nullable is True

        assert isinstance(position.type, Geometry)
        assert position.type.geometry_type == "POINT"
        assert position.type.srid == 4326
        assert position.nullable is False

    def test_ban_keys_are_a_text_array(self):
        column = ReferentielRnb.__table__.columns["cle_interop_ban"]

        assert isinstance(column.type, ARRAY)
        assert isinstance(column.type.item_type, TEXT)
        assert column.nullable is False

    def test_hauteur_keeps_its_unit_comment(self):
        """The unit lives in the comment only, and ``alembic check`` compares
        comments too."""
        column = ReferentielRnb.__table__.columns["hauteur"]

        assert isinstance(column.type, Integer)
        assert column.nullable is True
        assert column.comment == "Hauteur du bâtiment, en centimètres."

    def test_indexes_are_canonical(self):
        """The two GiST indexes are those GeoAlchemy2 declares (one per geometry
        column) plus the GIN index the model declares, all under canonical
        names."""
        indexes = _indexes(ReferentielRnb)

        assert set(indexes) == {
            "idx_referentiel_rnb_cle_interop_ban",
            "idx_referentiel_rnb_emprise",
            "idx_referentiel_rnb_position",
        }
        assert dict(indexes["idx_referentiel_rnb_cle_interop_ban"].dialect_kwargs) == {
            "postgresql_using": "gin"
        }
        assert [
            column.name for column in indexes["idx_referentiel_rnb_emprise"].columns
        ] == ["emprise"]
        assert dict(indexes["idx_referentiel_rnb_emprise"].dialect_kwargs) == {
            "postgresql_using": "gist"
        }
        assert dict(indexes["idx_referentiel_rnb_position"].dialect_kwargs) == {
            "postgresql_using": "gist"
        }


class TestReferentielAdresseModel:
    def test_table_and_primary_key(self):
        assert ReferentielAdresse.__tablename__ == "referentiel_adresse"
        assert [
            column.name for column in ReferentielAdresse.__table__.primary_key.columns
        ] == ["cle_interop_ban"]
        assert (
            ReferentielAdresse.__table__.primary_key.name == "referentiel_adresse_pkey"
        )

    def test_columns(self):
        columns = ReferentielAdresse.__table__.columns

        assert columns["cle_interop_ban"].type.length == 30
        assert columns["cle_interop_ban"].nullable is False
        assert isinstance(columns["numero"].type, Integer)
        assert columns["numero"].nullable is True
        for name in ("rep", "nom_voie", "nom_ld"):
            assert isinstance(columns[name].type, Text)
            assert columns[name].nullable is True
        for name in ("code_postal", "code_insee", "nom_commune"):
            assert isinstance(columns[name].type, Text)
            assert columns[name].nullable is False

    def test_position_is_nullable(self):
        """Some BAN entries carry no coordinate: the column is nullable."""
        column = ReferentielAdresse.__table__.columns["position"]

        assert isinstance(column.type, Geometry)
        assert column.type.geometry_type == "POINT"
        assert column.type.srid == 4326
        assert column.nullable is True

    def test_indexes_are_canonical(self):
        indexes = _indexes(ReferentielAdresse)

        assert set(indexes) == {"idx_referentiel_adresse_position"}
        assert dict(indexes["idx_referentiel_adresse_position"].dialect_kwargs) == {
            "postgresql_using": "gist"
        }


class TestReferentielAdresseBdnbModel:
    def test_table_and_primary_key(self):
        """GIVEN the BDNB address model
        WHEN its table is introspected
        THEN it carries the canonical name and the interoperability key as its
        primary key."""
        assert ReferentielAdresseBdnb.__tablename__ == "referentiel_adresse_bdnb"
        assert [
            column.name
            for column in ReferentielAdresseBdnb.__table__.primary_key.columns
        ] == ["cle_interop_ban"]
        assert (
            ReferentielAdresseBdnb.__table__.primary_key.name
            == "referentiel_adresse_bdnb_pkey"
        )

    def test_columns_mirror_referentiel_adresse(self):
        """GIVEN the merged address model
        WHEN the BDNB columns are compared to it
        THEN the scalar columns are the same, with the same types and the same
        nullability, so the merge compares two rows column by column."""
        columns = ReferentielAdresseBdnb.__table__.columns
        adresse_columns = ReferentielAdresse.__table__.columns
        shared = set(adresse_columns.keys()) - {"position"}

        assert set(columns.keys()) == shared | {"lon", "lat"}
        for name in sorted(shared):
            assert type(columns[name].type) is type(adresse_columns[name].type)
            assert columns[name].nullable == adresse_columns[name].nullable
        assert columns["cle_interop_ban"].type.length == 30

    def test_coordinates_are_plain_floats(self):
        """GIVEN the BDNB address model
        WHEN its coordinates are read
        THEN they are ``lon``/``lat`` floats — not a PostGIS point: the merge
        compares the numbers and nothing queries the table spatially."""
        columns = ReferentielAdresseBdnb.__table__.columns

        for name in ("lon", "lat"):
            assert isinstance(columns[name].type, Float)
            assert columns[name].nullable is True

    def test_no_index_beyond_the_primary_key(self):
        """GIVEN the BDNB address model
        WHEN its indexes are listed
        THEN only the primary key exists."""
        assert list(ReferentielAdresseBdnb.__table__.indexes) == []

    def test_table_and_columns_are_commented(self):
        """GIVEN the BDNB address model
        WHEN its comments are read
        THEN the table and every column are documented: the data team reads
        the schema without this repository."""
        table = ReferentielAdresseBdnb.__table__

        assert table.comment
        for column in table.columns:
            assert column.comment, column.name


class TestReferentielParcelleModel:
    def test_table_and_primary_key(self):
        assert ReferentielParcelle.__tablename__ == "referentiel_parcelle"
        assert [
            column.name for column in ReferentielParcelle.__table__.primary_key.columns
        ] == ["reference_cadastrale"]
        assert (
            ReferentielParcelle.__table__.primary_key.name
            == "referentiel_parcelle_pkey"
        )

    def test_columns(self):
        columns = ReferentielParcelle.__table__.columns

        assert columns["reference_cadastrale"].type.length == 255
        assert columns["reference_cadastrale"].nullable is False
        assert isinstance(columns["emprise"].type, Geometry)
        assert columns["emprise"].type.geometry_type == "MULTIPOLYGON"
        assert columns["emprise"].nullable is True

    def test_indexes_are_canonical(self):
        indexes = _indexes(ReferentielParcelle)

        assert set(indexes) == {"idx_referentiel_parcelle_emprise"}
        assert dict(indexes["idx_referentiel_parcelle_emprise"].dialect_kwargs) == {
            "postgresql_using": "gist"
        }
