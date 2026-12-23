"""Unit tests for the diff payload contract (app.schemas.data_diff.payload.py)."""

from datetime import date
import struct
from uuid import UUID

import pytest
from shapely import wkb
from shapely.geometry import Point

from app.enums.data_diff import DataDiffSkipReasonEnum, DataDiffTypeEnum
from app.enums.energy_type import EnergyTypeEnum
from app.enums.mandate_status import MandateStatusEnum
from app.enums.pdl_class import PDLClassEnum
from app.schemas.data_diff import payload as payload_module
from app.schemas.data_diff.payload import (
    EXTERNAL_DIFF_TABLES,
    TABLE_SPECS,
    DiffPayloadError,
    ExternalTableError,
    MissingKeyError,
    UnknownColumnError,
    UnknownTableError,
    load_diff_payload,
)
from app.utils.geometry import parse_ewkb_hex


# Real WGS 84 EWKB hex values (the encoding the data team ships).
POINT_HEX = "0101000020E61000001E02632860A01340C4121A0A67FF4640"
MULTIPOLYGON_HEX = (
    "0106000020E61000000100000001030000000100000005000000"
    "12B8113D25C6F93F72109FB1E20946403708E703C9C5F93FE3F6976CE3094640"
    "35CCD4B3AEC5F93F8363D0E8E10946400A55667811C6F93FBD89812EE1094640"
    "12B8113D25C6F93F72109FB1E2094640"
)
SITE_ID = "001568a4-f9b8-5683-941d-f120bc3271d8"
BATIMENT_ID = "0000c5f9-b46e-5783-83eb-5d3b7b1e9bcf"
PDL_ID = "000a47f1-674f-5ef8-b74f-dc89457f3459"


def _ewkb_with_srid(geometry_hex: str, srid: int) -> str:
    """Re-encode a WKB hex value as EWKB with the given SRID."""
    data = bytes.fromhex(geometry_hex)
    byte_order = data[0]
    fmt = "<" if byte_order == 1 else ">"
    type_word = struct.unpack_from(f"{fmt}I", data, 1)[0]
    header = (
        bytes([byte_order])
        + struct.pack(f"{fmt}I", type_word | 0x20000000)
        + struct.pack(f"{fmt}I", srid)
    )
    return (header + data[5:]).hex()


class TestRegistry:
    def test_registered_tables_are_the_app_tables_the_applier_may_write(self):
        assert set(TABLE_SPECS) == {
            "batiment",
            "batiment_rnb",
            "consommation_pdl",
            "distribution_pdl",
            "pdl",
            "site",
            "site_parcelle",
        }

    def test_external_tables_are_accepted_but_not_applied_by_the_app(self):
        """GIVEN the data team's own tables WHEN their diffs are loaded THEN
        they are allowed in the inbox (not ``unknown_table``) and handed to the
        separate pipeline that owns them."""
        assert EXTERNAL_DIFF_TABLES == {"adresse", "rnb", "parcelle"}
        assert EXTERNAL_DIFF_TABLES.isdisjoint(TABLE_SPECS)

        for table_name in sorted(EXTERNAL_DIFF_TABLES):
            with pytest.raises(ExternalTableError) as exc:
                load_diff_payload(
                    table_name=table_name,
                    diff_type="update",
                    payload={"key": {"id": SITE_ID}},
                )
            assert exc.value.skip_reason is DataDiffSkipReasonEnum.external_table

    def test_no_write_spec_for_the_internal_adresse_table(self):
        """The app's ``adresse`` table is fed by the referentiel sync task: no
        data-diff write spec may target it in this feature."""
        assert "adresse" not in TABLE_SPECS
        assert not hasattr(payload_module, "AdressePatch")
        assert not hasattr(payload_module, "AdresseDiffPayload")

    def test_unresolved_tables_are_not_registered(self):
        """``organisme_public`` is out of the contract scope: it must surface as
        an ``unknown_table`` skip, never as a guess."""
        assert "organisme_public" not in TABLE_SPECS
        assert "organisme_public" not in EXTERNAL_DIFF_TABLES

    def test_link_tables_have_no_writable_columns(self):
        assert TABLE_SPECS["batiment_rnb"].writable_columns == ()
        assert TABLE_SPECS["site_parcelle"].writable_columns == ()

    def test_entity_tables_expose_their_writable_columns(self):
        assert "emprise" in TABLE_SPECS["site"].writable_columns
        assert "percentage" in TABLE_SPECS["distribution_pdl"].writable_columns


class TestDiffTypeNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("insert", DataDiffTypeEnum.insert),
            ("update", DataDiffTypeEnum.update),
            ("delete", DataDiffTypeEnum.delete),
        ],
    )
    def test_supported_vocabularies(self, raw, expected):
        result = load_diff_payload(
            table_name="site",
            diff_type=raw,
            payload={"key": {"id": SITE_ID}, "new": {"nom": "Site"}},
        )
        assert result.diff_type is expected

    @pytest.mark.parametrize("raw", ["create", "change", "INSERT", "insert ", ""])
    def test_unknown_diff_type_is_invalid_payload(self, raw):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type=raw,
                payload={"key": {"id": SITE_ID}, "new": {"nom": "Site"}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestKeyResolution:
    def test_key_is_the_app_primary_key(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={"key": {"id": SITE_ID}, "new": {"nom": "Site"}},
        )
        assert result.key == {"id": UUID(SITE_ID)}

    def test_extra_key_fields_are_ignored(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={
                "key": {"id": SITE_ID, "id_bdnb": "operat_ABC"},
                "new": {"nom": "Site"},
            },
        )
        assert result.key == {"id": UUID(SITE_ID)}

    def test_id_bdnb_only_key_is_a_missing_key(self):
        """id_bdnb is team-data internal: it must never be used as identity."""
        with pytest.raises(MissingKeyError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {"id_bdnb": "operat_ABC"}, "new": {"nom": "Site"}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.missing_key

    def test_empty_key_is_a_missing_key(self):
        with pytest.raises(MissingKeyError):
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {}, "new": {"nom": "Site"}},
            )

    def test_missing_key_object_is_a_missing_key(self):
        with pytest.raises(MissingKeyError):
            load_diff_payload(
                table_name="site", diff_type="update", payload={"new": {"nom": "Site"}}
            )

    def test_malformed_key_value_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {"id": "not-a-uuid"}, "new": {"nom": "Site"}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestPayloadShape:
    def test_unknown_table_is_skipped_with_its_reason(self):
        with pytest.raises(UnknownTableError) as exc:
            load_diff_payload(
                table_name="organisme_public",
                diff_type="update",
                payload={"key": {"id": SITE_ID}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.unknown_table

    def test_payload_must_be_an_object(self):
        with pytest.raises(DiffPayloadError):
            load_diff_payload(table_name="site", diff_type="update", payload=["nope"])

    def test_insert_requires_new(self):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="site", diff_type="insert", payload={"key": {"id": SITE_ID}}
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_update_requires_a_value(self):
        with pytest.raises(DiffPayloadError):
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {"id": SITE_ID}, "new": {}},
            )

    def test_link_table_insert_needs_no_values(self):
        result = load_diff_payload(
            table_name="batiment_rnb",
            diff_type="insert",
            payload={"key": {"batiment_id": BATIMENT_ID, "rnb_id": "72BFMVQ8RH1Y"}},
        )
        assert result.values == {}
        assert result.key == {
            "batiment_id": UUID(BATIMENT_ID),
            "rnb_id": "72BFMVQ8RH1Y",
        }

    def test_delete_uses_only_the_key_and_ignores_new(self):
        """A delete payload may carry values: harmless."""
        result = load_diff_payload(
            table_name="batiment",
            diff_type="delete",
            payload={"key": {"id": BATIMENT_ID}, "new": {"nom": "Ancien"}},
        )
        assert result.is_delete is True
        assert result.values == {}
        assert result.previous == {}

    def test_delete_keeps_the_previous_values_when_provided(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="delete",
            payload={"key": {"id": SITE_ID}, "old": {"nom": "Ancien nom"}},
        )
        assert result.previous == {"nom": "Ancien nom"}


class TestColumnWhitelist:
    def test_unknown_column_reports_the_offending_names(self):
        with pytest.raises(UnknownColumnError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {"id": SITE_ID}, "new": {"nope": 1, "also_nope": 2}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.unknown_column
        assert exc.value.columns == ["also_nope", "nope"]

    def test_unknown_column_in_old_is_rejected_too(self):
        with pytest.raises(UnknownColumnError):
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={
                    "key": {"id": SITE_ID},
                    "new": {"nom": "Site"},
                    "old": {"nope": 1},
                },
            )

    def test_unknown_top_level_key_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={
                    "key": {"id": SITE_ID},
                    "new": {"nom": "Site"},
                    "payload": {"nom": "Site"},
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_adresse_manuelle_is_dropped_and_reported(self):
        """The user-typed manual address is never written by a diff."""
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={
                "key": {"id": SITE_ID},
                "new": {"nom": "Site", "adresse_manuelle": "Lieu-dit"},
            },
        )
        assert set(result.values) == {"nom"}
        assert result.ignored_columns == frozenset({"adresse_manuelle"})

    def test_computed_columns_are_dropped_and_reported(self):
        """Computed caches shipped by the writer must not be applied."""
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={
                "key": {"id": SITE_ID},
                "new": {
                    "surface_totale": 61.0,
                    "niveau_hpe": "non_renseigne",
                    "emprise": MULTIPOLYGON_HEX,
                },
            },
        )
        assert set(result.values) == {"emprise"}
        assert result.ignored_columns == frozenset({"surface_totale", "niveau_hpe"})

    def test_primary_key_echoed_in_new_is_ignored(self):
        """Identity comes from `key`; an `id` inside `new` must not be written."""
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={"key": {"id": SITE_ID}, "new": {"id": BATIMENT_ID, "nom": "Site"}},
        )
        assert result.values == {"nom": "Site"}
        assert result.ignored_columns == frozenset({"id"})

    def test_app_managed_columns_are_ignored(self):
        result = load_diff_payload(
            table_name="pdl",
            diff_type="update",
            payload={
                "key": {"id": PDL_ID},
                "new": {
                    "pdl_identifier": "PRM0000000000",
                    "distributeur": "enedis",
                    "est_communicant": True,
                    "custom_identifier": "user-label",
                    "distributeur_eau": "Régie des eaux",
                },
            },
        )
        assert result.values == {"pdl_identifier": "PRM0000000000"}
        assert result.ignored_columns == frozenset(
            {
                "distributeur",
                "est_communicant",
                "custom_identifier",
                "distributeur_eau",
            }
        )

    def test_id_bdnb_is_a_plain_data_column(self):
        """No special casing: it is written as-is when present."""
        result = load_diff_payload(
            table_name="batiment",
            diff_type="update",
            payload={"key": {"id": BATIMENT_ID}, "new": {"id_bdnb": "operat_ABC"}},
        )
        assert result.values == {"id_bdnb": "operat_ABC"}
        assert result.ignored_columns == frozenset()

    def test_explicit_null_is_a_value_not_an_absence(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={"key": {"id": SITE_ID}, "new": {"emprise": None}},
        )
        assert result.values == {"emprise": None}

    def test_absent_column_is_not_part_of_the_diff(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={"key": {"id": SITE_ID}, "new": {"nom": "Site"}},
        )
        assert "emprise" not in result.values


class TestGeometry:
    def test_hex_ewkb_point_is_accepted(self):
        result = load_diff_payload(
            table_name="pdl",
            diff_type="update",
            payload={
                "key": {"id": PDL_ID},
                "new": {"position": POINT_HEX},
            },
        )
        assert parse_ewkb_hex(result.values["position"]).srid == 4326

    def test_hex_ewkb_multipolygon_is_accepted(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={"key": {"id": SITE_ID}, "new": {"emprise": MULTIPOLYGON_HEX}},
        )
        assert parse_ewkb_hex(result.values["emprise"]).geometry_type == 6

    def test_geojson_is_accepted_and_normalized(self):
        result = load_diff_payload(
            table_name="site",
            diff_type="update",
            payload={
                "key": {"id": SITE_ID},
                "new": {
                    "emprise": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [
                                [
                                    [2.0, 48.0],
                                    [3.0, 48.0],
                                    [3.0, 49.0],
                                    [2.0, 49.0],
                                    [2.0, 48.0],
                                ]
                            ]
                        ],
                    }
                },
            },
        )
        assert parse_ewkb_hex(result.values["emprise"]).geometry_type == 6

    def test_wrong_geometry_type_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="site",
                diff_type="update",
                payload={"key": {"id": SITE_ID}, "new": {"emprise": POINT_HEX}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload
        assert "MultiPolygon" in str(exc.value)

    def test_wrong_srid_is_invalid_payload(self):
        lambert = _ewkb_with_srid(wkb.dumps(Point(2.0, 48.0)).hex(), 2154)
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="pdl",
                diff_type="update",
                payload={
                    "key": {"id": PDL_ID},
                    "new": {"position": lambert},
                },
            )
        assert "SRID" in str(exc.value)

    def test_malformed_geometry_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            load_diff_payload(
                table_name="pdl",
                diff_type="update",
                payload={
                    "key": {"id": PDL_ID},
                    "new": {"position": "not-hex"},
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestTypedValues:
    def test_pdl_enum_and_date_values(self):
        result = load_diff_payload(
            table_name="pdl",
            diff_type="insert",
            payload={
                "key": {"id": PDL_ID},
                "new": {
                    "energy_class": "gaz_naturel",
                    "type_energie": "gaz_naturel",
                    "mandat_status": "not_applicable",
                    "date_debut_contrat": "2026-01-01",
                    "unit": "kwh",
                },
            },
        )
        assert result.values["energy_class"] is PDLClassEnum.gaz_naturel
        assert result.values["type_energie"] is EnergyTypeEnum.gaz_naturel
        assert result.values["mandat_status"] is MandateStatusEnum.not_applicable
        assert result.values["date_debut_contrat"] == date(2026, 1, 1)

    def test_unknown_pdl_enum_value_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError):
            load_diff_payload(
                table_name="pdl",
                diff_type="update",
                payload={"key": {"id": PDL_ID}, "new": {"type_energie": "charbon"}},
            )

    def test_distribution_percentage_is_bounded(self):
        with pytest.raises(DiffPayloadError):
            load_diff_payload(
                table_name="distribution_pdl",
                diff_type="update",
                payload={
                    "key": {"id": PDL_ID},
                    "new": {"percentage": 120.0},
                },
            )

    def test_consommation_month_and_year_are_bounded(self):
        with pytest.raises(DiffPayloadError):
            load_diff_payload(
                table_name="consommation_pdl",
                diff_type="update",
                payload={"key": {"id": PDL_ID}, "new": {"mois": 13}},
            )
        with pytest.raises(DiffPayloadError):
            load_diff_payload(
                table_name="consommation_pdl",
                diff_type="update",
                payload={"key": {"id": PDL_ID}, "new": {"annee": 2019}},
            )

    def test_consommation_api_fields_are_ignored(self):
        result = load_diff_payload(
            table_name="consommation_pdl",
            diff_type="update",
            payload={
                "key": {"id": PDL_ID},
                "new": {
                    "consommation": 1234.5,
                    "consommation_api": 1200.0,
                    "source_retenue": "api",
                },
            },
        )
        assert result.values == {"consommation": 1234.5}
        assert result.ignored_columns == frozenset(
            {"consommation_api", "source_retenue"}
        )

    def test_batiment_hpe_fields_are_ignored(self):
        result = load_diff_payload(
            table_name="batiment",
            diff_type="update",
            payload={
                "key": {"id": BATIMENT_ID},
                "new": {
                    "surface_plancher": 1270.0,
                    "niveau_hpe": "en_cours",
                    "reference_audit": "ADEME-1",
                },
            },
        )
        assert result.values == {"surface_plancher": 1270.0}
        assert result.ignored_columns == frozenset({"niveau_hpe", "reference_audit"})
