"""Unit tests for the external diff payload contract.

``app.schemas.data_diff.external_payload`` validates the diffs of the data
team's own tables (``adresse``, ``rnb``, ``parcelle``) before they reach the
merged ``referentiel_*`` tables: pure validation, no I/O. The payload fixtures
come from the real export analysed in ``docs/data-diff-external-applier.md``
(§4.1).
"""

import struct
from typing import Any

import pytest
from shapely import from_wkt, wkb
from shapely.geometry import MultiPolygon, Point

from app.enums.data_diff import DataDiffSkipReasonEnum, DataDiffTypeEnum
from app.schemas.data_diff import external_payload as external_payload_module
from app.schemas.data_diff.external_payload import (
    _INT4_MAX,
    _INT4_MIN,
    EXTERNAL_TABLE_SPECS,
    AdressePatch,
    ParcellePatch,
    RnbPatch,
    load_external_diff_payload,
    normalize_referentiel_geometry,
)
from app.schemas.data_diff.payload import (
    EXTERNAL_DIFF_TABLES,
    TABLE_SPECS,
    DiffPayloadError,
    ExternalTableError,
    MissingKeyError,
    UnknownColumnError,
    UnknownTableError,
    ValidatedDiff,
    load_diff_payload,
)
from app.utils.geometry import parse_ewkb_hex


# --- fixtures (real values, extracted from the referentiels database) ---------

#: WGS 84 EWKB hex values, the encoding the data team ships.
POINT_HEX = "0101000020e61000005ebef561bd01124069c878944a324640"
#: Same point, re-serialised with a sub-centimetre difference (a "phantom"
#: position of §2.4: 21.7% of the position updates move the point by < 1 m).
PHANTOM_POINT_HEX = "0101000020e610000005bbab68bd011240d408a2934a324640"
MULTIPOLYGON_HEX = (
    "0106000020e6100000010000000103000000010000000600000011f758fad0b51340"
    "a952c46f5c164740e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dcc"
    "fc611647403181b63066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916"
    "474011f758fad0b51340a952c46f5c164740"
)
OTHER_MULTIPOLYGON_HEX = (
    "0106000020e6100000010000000103000000010000000800000079b82e466eaf1340"
    "5dda80441b134740b75e1d119daf13402edf9eb714134740c3fb60cf8daf13400e7f85"
    "f713134740f21cdb7c6daf134041095a62121347402d0b708b43af13409e88a56210"
    "134740d1031f8315af134063765f0a171347402b5e1be038af134085eae5a218134740"
    "79b82e466eaf13405dda80441b134740"
)
#: The single part of ``MULTIPOLYGON_HEX``: what the writer ships as ``emprise``
#: (94% of the ``emprise`` values are Polygons).
POLYGON_HEX = (
    "0103000020e6100000010000000600000011f758fad0b51340a952c46f5c164740"
    "e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dccfc611647403181b6"
    "3066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916474011f758fad0b5"
    "1340a952c46f5c164740"
)

#: Keys from the real dump, with the awkward characters of §4.1.
SPACE_KEY = "07228_0106_00001_lot n°12"
COMMA_KEY = "07291_0080_00388_a,b,c"

#: §4.1 payloads, verbatim.
ADRESSE_INSERT_PAYLOAD = {
    "key": {"cle_interop_ban": "03286_0n7pad_00016"},
    "new": {
        "rep": None,
        "nom_ld": "Fromenteau",
        "numero": 16,
        "nom_voie": "Chemin de Fromenteau",
        "position": "0101000020E6100000DB4FC6F830BB0A4057790261A7444740",
        "code_insee": "03286",
        "code_postal": "03400",
        "nom_commune": "Toulon-sur-Allier",
        "cle_interop_ban": "03286_0n7pad_00016",
    },
}
ADRESSE_UPDATE_PAYLOAD = {
    "key": {"cle_interop_ban": "01004_0650_00029"},
    "new": {"position": "0101000020E6100000EE26F8A6E97315407E8E8F1667FA4640"},
    "old": {"position": "0101000020E610000003081F4AB47415404D8578245EFA4640"},
}
ADRESSE_DELETE_PAYLOAD = {
    "key": {"cle_interop_ban": "11228_z2h0ir_00052"},
    "old": {
        "rep": None,
        "nom_ld": None,
        "numero": 52,
        "nom_voie": "chemin de Faris",
        "position": "0101000020E61000000B2AAA7EA59300401F6ADB300A924540",
        "code_insee": "11228",
        "code_postal": "11240",
        "nom_commune": "Mazerolles-du-Razès",
        "cle_interop_ban": "11228_z2h0ir_00052",
    },
}
RNB_INSERT_PAYLOAD = {
    "key": {"rnb_id": "ABC1234567"},
    "new": {
        "position": POINT_HEX,
        "emprise": MULTIPOLYGON_HEX,
        "cle_interop_ban": ["75115_8669_00001"],
        "hauteur": 1200,
    },
}
PARCELLE_UPDATE_PAYLOAD = {
    "key": {"reference_cadastrale": "75115000AB0045"},
    "new": {"emprise": MULTIPOLYGON_HEX},
    "old": {"emprise": OTHER_MULTIPOLYGON_HEX},
}

#: (table, diff type, payload) of every real fixture, for the invariants.
ALL_FIXTURES = [
    ("adresse", "insert", ADRESSE_INSERT_PAYLOAD),
    ("adresse", "update", ADRESSE_UPDATE_PAYLOAD),
    ("adresse", "delete", ADRESSE_DELETE_PAYLOAD),
    ("rnb", "insert", RNB_INSERT_PAYLOAD),
    ("parcelle", "update", PARCELLE_UPDATE_PAYLOAD),
]


def _load(table_name: str, diff_type: str, payload: dict | None) -> ValidatedDiff:
    return load_external_diff_payload(
        table_name=table_name, diff_type=diff_type, payload=payload
    )


def _ewkb_with_srid(geometry_hex: str, srid: int) -> str:
    """Re-encode a WKB hex value as EWKB with the given SRID."""
    data = bytes.fromhex(geometry_hex)
    fmt = "<" if data[0] == 1 else ">"
    type_word = struct.unpack_from(f"{fmt}I", data, 1)[0]
    header = (
        data[:1]
        + struct.pack(f"{fmt}I", type_word | 0x20000000)
        + struct.pack(f"{fmt}I", srid)
    )
    return (header + data[5:]).hex()


def _geometry(hex_value: str):
    """Decode a hex EWKB/WKB value (Shapely drops the SRID)."""
    return wkb.loads(bytes.fromhex(hex_value))


class TestRegistry:
    def test_registry_covers_exactly_the_external_tables(self):
        """The applier may only write the data team's own tables."""
        assert (
            set(EXTERNAL_TABLE_SPECS)
            == EXTERNAL_DIFF_TABLES
            == {
                "adresse",
                "rnb",
                "parcelle",
            }
        )

    def test_no_app_table_has_an_external_write_spec(self):
        assert set(EXTERNAL_TABLE_SPECS).isdisjoint(TABLE_SPECS)

    def test_key_columns(self):
        assert EXTERNAL_TABLE_SPECS["adresse"].key_columns == ("cle_interop_ban",)
        assert EXTERNAL_TABLE_SPECS["rnb"].key_columns == ("rnb_id",)
        assert EXTERNAL_TABLE_SPECS["parcelle"].key_columns == ("reference_cadastrale",)

    @pytest.mark.parametrize(
        ("table_name", "patch"),
        [
            ("adresse", AdressePatch),
            ("rnb", RnbPatch),
            ("parcelle", ParcellePatch),
        ],
    )
    def test_writable_columns_are_derived_from_the_patch_models(
        self, table_name, patch
    ):
        assert EXTERNAL_TABLE_SPECS[table_name].writable_columns == (
            patch.writable_columns()
        )

    def test_writable_columns_exclude_the_key(self):
        for spec in EXTERNAL_TABLE_SPECS.values():
            for key_column in spec.key_columns:
                assert key_column not in spec.writable_columns

    def test_writable_columns_per_table(self):
        assert set(EXTERNAL_TABLE_SPECS["adresse"].writable_columns) == {
            "numero",
            "rep",
            "nom_voie",
            "code_postal",
            "code_insee",
            "nom_commune",
            "nom_ld",
            "position",
        }
        assert set(EXTERNAL_TABLE_SPECS["rnb"].writable_columns) == {
            "emprise",
            "position",
            "cle_interop_ban",
            "hauteur",
        }
        assert set(EXTERNAL_TABLE_SPECS["parcelle"].writable_columns) == {"emprise"}

    def test_geometry_columns(self):
        assert EXTERNAL_TABLE_SPECS["adresse"].geometry_columns == {"position": Point}
        assert EXTERNAL_TABLE_SPECS["rnb"].geometry_columns == {
            "emprise": MultiPolygon,
            "position": Point,
        }
        assert EXTERNAL_TABLE_SPECS["parcelle"].geometry_columns == {
            "emprise": MultiPolygon
        }

    def test_geometry_columns_are_writable_columns(self):
        for spec in EXTERNAL_TABLE_SPECS.values():
            assert set(spec.geometry_columns) <= set(spec.writable_columns)

    def test_required_columns_are_the_not_null_columns_of_the_table(self):
        assert EXTERNAL_TABLE_SPECS["adresse"].required_columns == frozenset(
            {"code_postal", "code_insee", "nom_commune"}
        )
        assert EXTERNAL_TABLE_SPECS["rnb"].required_columns == frozenset(
            {"position", "cle_interop_ban"}
        )
        assert EXTERNAL_TABLE_SPECS["parcelle"].required_columns == frozenset()

    def test_required_columns_are_writable(self):
        for spec in EXTERNAL_TABLE_SPECS.values():
            assert spec.required_columns <= set(spec.writable_columns)


class TestTableRouting:
    @pytest.mark.parametrize(
        ("table_name", "payload"),
        [
            ("adresse", ADRESSE_UPDATE_PAYLOAD),
            ("rnb", RNB_INSERT_PAYLOAD),
            ("parcelle", PARCELLE_UPDATE_PAYLOAD),
        ],
    )
    def test_external_tables_are_accepted(self, table_name, payload):
        result = _load(table_name, "update", payload)
        assert result.table_name == table_name

    @pytest.mark.parametrize("table_name", sorted(TABLE_SPECS))
    def test_app_tables_are_unknown_table(self, table_name):
        """The external applier must never write an app table."""
        with pytest.raises(UnknownTableError) as exc:
            _load(table_name, "update", {"key": {"id": "not-written"}})
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.unknown_table

    def test_unknown_table_is_unknown_table(self):
        with pytest.raises(UnknownTableError):
            _load("organisme_public", "update", {"key": {"id": 1}})
        with pytest.raises(UnknownTableError):
            _load("commune", "update", {"key": {"code_insee": "03286"}})

    def test_the_two_appliers_are_disjoint(self):
        """Pinned in both directions: each applier refuses the other's tables."""
        with pytest.raises(ExternalTableError):
            load_diff_payload(
                table_name="adresse",
                diff_type="update",
                payload=ADRESSE_UPDATE_PAYLOAD,
            )
        with pytest.raises(UnknownTableError):
            _load("site", "update", {"key": {"id": "not-written"}})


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
        result = _load("adresse", raw, ADRESSE_INSERT_PAYLOAD)
        assert result.diff_type is expected

    @pytest.mark.parametrize("raw", ["create", "change", "INSERT", "update ", ""])
    def test_unknown_diff_type_is_invalid_payload(self, raw):
        with pytest.raises(DiffPayloadError) as exc:
            _load("adresse", raw, ADRESSE_UPDATE_PAYLOAD)
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestKeyResolution:
    def test_key_comes_from_the_key_object(self):
        result = _load("adresse", "insert", ADRESSE_INSERT_PAYLOAD)
        assert result.key == {"cle_interop_ban": "03286_0n7pad_00016"}

    def test_extra_key_fields_are_ignored(self):
        result = _load(
            "rnb",
            "update",
            {
                "key": {"rnb_id": "ABC1234567", "id_bdnb": "operat_ABC"},
                "new": {"position": POINT_HEX},
            },
        )
        assert result.key == {"rnb_id": "ABC1234567"}

    def test_missing_key_object_is_a_missing_key(self):
        with pytest.raises(MissingKeyError) as exc:
            _load("adresse", "update", {"new": {"numero": 1}})
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.missing_key

    def test_empty_key_is_a_missing_key(self):
        with pytest.raises(MissingKeyError):
            _load("adresse", "update", {"key": {}, "new": {"numero": 1}})

    def test_null_key_value_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load("adresse", "update", {"key": {"cle_interop_ban": None}})
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    @pytest.mark.parametrize("key", [SPACE_KEY, COMMA_KEY])
    def test_awkward_keys_are_accepted(self, key):
        """Spaces, ``°`` and commas are valid BAN keys (how a key is bound to
        a statement is the writer's problem, not the contract's)."""
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": key}, "new": {"numero": 1}},
        )
        assert result.key == {"cle_interop_ban": key}

    def test_key_length_is_bounded_by_the_column(self):
        _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a" * 30}, "new": {"numero": 1}},
        )
        with pytest.raises(DiffPayloadError):
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a" * 31}, "new": {"numero": 1}},
            )
        _load(
            "parcelle",
            "update",
            {"key": {"reference_cadastrale": "a" * 255}, "new": {"emprise": None}},
        )
        with pytest.raises(DiffPayloadError):
            _load(
                "parcelle",
                "update",
                {"key": {"reference_cadastrale": "a" * 256}, "new": {"emprise": None}},
            )


class TestPayloadShape:
    def test_payload_must_be_an_object(self):
        with pytest.raises(DiffPayloadError):
            _load("adresse", "update", ["nope"])
        with pytest.raises(DiffPayloadError):
            _load("adresse", "update", None)

    @pytest.mark.parametrize("diff_type", ["insert", "update"])
    def test_values_require_new(self, diff_type):
        with pytest.raises(DiffPayloadError) as exc:
            _load("adresse", diff_type, {"key": {"cle_interop_ban": "a"}})
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_new_without_writable_value_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError):
            _load("adresse", "update", {"key": {"cle_interop_ban": "a"}, "new": {}})

    def test_new_holding_only_the_key_is_invalid_payload(self):
        """The key echo is dropped: an update with no other column writes
        nothing."""
        with pytest.raises(DiffPayloadError):
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"cle_interop_ban": "a"}},
            )

    def test_delete_needs_no_new(self):
        result = _load("adresse", "delete", ADRESSE_DELETE_PAYLOAD)
        assert result.is_delete is True
        assert result.values == {}

    def test_delete_ignores_a_new_block(self):
        """Real deletes carry no ``new``: a stray one must stay harmless."""
        result = _load(
            "adresse",
            "delete",
            {
                "key": {"cle_interop_ban": "11228_z2h0ir_00052"},
                "new": {"nom_commune": "Ailleurs"},
            },
        )
        assert result.values == {}
        assert result.is_delete is True

    def test_delete_keeps_the_old_row_as_diagnostics(self):
        result = _load("adresse", "delete", ADRESSE_DELETE_PAYLOAD)
        assert result.previous == {
            "rep": None,
            "nom_ld": None,
            "numero": 52,
            "nom_voie": "chemin de Faris",
            "position": "0101000020e61000000b2aaa7ea59300401f6adb300a924540",
            "code_insee": "11228",
            "code_postal": "11240",
            "nom_commune": "Mazerolles-du-Razès",
        }

    def test_malformed_old_is_invalid_payload_even_on_a_delete(self):
        """``old`` never gates the write (D1) but it is still contract-checked:
        a malformed previous row is a writer bug worth surfacing."""
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "delete",
                {
                    "key": {"cle_interop_ban": "a"},
                    "old": {
                        "position": _ewkb_with_srid(
                            wkb.dumps(Point(700000.0, 6600000.0), hex=True), 2154
                        )
                    },
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_unknown_top_level_key_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {
                    "key": {"cle_interop_ban": "a"},
                    "new": {"numero": 1},
                    "payload": {"numero": 1},
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestNotNullColumns:
    def test_insert_must_carry_every_not_null_column(self):
        """D2/D8: an insert on a key the referentiels does not hold cannot be
        completed by the applier, and PostgreSQL validates NOT NULL before the
        upsert conflict."""
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "insert",
                {"key": {"cle_interop_ban": "a"}, "new": {"numero": 1}},
            )
        assert "code_insee" in str(exc.value)
        assert "code_postal" in str(exc.value)
        assert "nom_commune" in str(exc.value)

    def test_insert_with_all_not_null_columns_is_accepted(self):
        result = _load("adresse", "insert", ADRESSE_INSERT_PAYLOAD)
        assert result.values["code_postal"] == "03400"

    def test_insert_with_a_null_not_null_column_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "insert",
                {
                    "key": {"cle_interop_ban": "a"},
                    "new": {
                        "code_insee": "03286",
                        "code_postal": "03400",
                        "nom_commune": None,
                    },
                },
            )
        assert "nom_commune" in str(exc.value)

    def test_update_does_not_require_the_not_null_columns(self):
        result = _load("adresse", "update", ADRESSE_UPDATE_PAYLOAD)
        assert set(result.values) == {"position"}

    def test_update_may_not_null_a_not_null_column(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"code_postal": None}},
            )
        assert "code_postal" in str(exc.value)

    @pytest.mark.parametrize("column", ["position", "cle_interop_ban"])
    def test_rnb_update_may_not_null_a_not_null_column(self, column):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "rnb",
                "update",
                {"key": {"rnb_id": "ABC1234567"}, "new": {column: None}},
            )
        assert column in str(exc.value)

    def test_parcelle_update_may_null_its_only_column(self):
        """``parcelle.emprise`` is nullable, unlike the rnb columns."""
        result = _load(
            "parcelle",
            "update",
            {"key": {"reference_cadastrale": "a"}, "new": {"emprise": None}},
        )
        assert result.values == {"emprise": None}

    @pytest.mark.parametrize("column", ["position", "cle_interop_ban"])
    def test_rnb_insert_requires_geometry_and_ban_keys(self, column):
        payload = {
            "key": {"rnb_id": "ABC1234567"},
            "new": {
                "position": POINT_HEX,
                "cle_interop_ban": ["75115_8669_00001"],
            },
        }
        del payload["new"][column]
        with pytest.raises(DiffPayloadError) as exc:
            _load("rnb", "insert", payload)
        assert column in str(exc.value)

    def test_parcelle_insert_has_no_not_null_column(self):
        result = _load("parcelle", "insert", PARCELLE_UPDATE_PAYLOAD)
        assert set(result.values) == {"emprise"}


class TestRnbHauteur:
    """``referentiel.rnb.hauteur``: an ``int4``, nullable column.

    The data team's writer ships full rows on insert/delete, so the column must
    be *writable*: an unknown column would skip the whole payload — its
    ``position``/``emprise`` change included — and a height-only update would
    carry no writable value at all.
    """

    def test_a_height_only_update_is_writable(self):
        result = _load(
            "rnb",
            "update",
            {"key": {"rnb_id": "ABC1234567"}, "new": {"hauteur": 1200}},
        )

        assert result.values == {"hauteur": 1200}
        assert result.ignored_columns == frozenset()

    def test_a_full_row_insert_carries_the_height(self):
        result = _load("rnb", "insert", RNB_INSERT_PAYLOAD)

        assert result.values["hauteur"] == 1200
        assert result.ignored_columns == frozenset()

    def test_a_missing_height_leaves_the_column_untouched(self):
        """Absent key = column untouched: the upsert body only carries the
        columns the payload declared, so the current height survives."""
        result = _load(
            "rnb",
            "insert",
            {
                "key": {"rnb_id": "ABC1234567"},
                "new": {"position": POINT_HEX, "cle_interop_ban": []},
            },
        )

        assert "hauteur" not in result.values

    def test_an_explicit_null_height_is_written(self):
        """Nullable column: ``null`` clears the height, it is not "untouched"."""
        result = _load(
            "rnb",
            "update",
            {"key": {"rnb_id": "ABC1234567"}, "new": {"hauteur": None}},
        )

        assert result.values == {"hauteur": None}

    def test_a_full_old_row_carrying_the_height_is_accepted(self):
        """The ``old`` block of a delete holds the full row (key included)."""
        result = _load(
            "rnb",
            "delete",
            {
                "key": {"rnb_id": "ABC1234567"},
                "old": {
                    "rnb_id": "ABC1234567",
                    "position": POINT_HEX,
                    "cle_interop_ban": [],
                    "hauteur": 1200,
                },
            },
        )

        assert result.values == {}
        assert result.previous["hauteur"] == 1200

    @pytest.mark.parametrize("value", [0, 1, _INT4_MAX])
    def test_the_accepted_range_is_zero_to_int4_max(self, value):
        """``0`` is the floor: the int4 minimum is not a valid height."""
        result = _load(
            "rnb",
            "update",
            {"key": {"rnb_id": "ABC1234567"}, "new": {"hauteur": value}},
        )

        assert result.values["hauteur"] == value

    @pytest.mark.parametrize("value", [-1, -1200, _INT4_MIN])
    def test_a_negative_height_is_refused(self, value):
        """A negative height is not a height: refused locally, so the row is a
        readable ``skipped``/``invalid_payload`` instead of a ``400/23514``
        row-level error from a referentiels ``CHECK``."""
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "rnb",
                "update",
                {"key": {"rnb_id": "ABC1234567"}, "new": {"hauteur": value}},
            )

        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload
        assert "hauteur" in str(exc.value)

    @pytest.mark.parametrize(
        "value", [_INT4_MIN - 1, _INT4_MAX + 1, 2**40, 12.5, "douze"]
    )
    def test_an_invalid_height_is_invalid_payload(self, value):
        """Above int4 or not an integer: the referentiel would answer ``4xx``
        (``22003`` / ``22P02``), so the contract refuses it locally instead."""
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "rnb",
                "update",
                {"key": {"rnb_id": "ABC1234567"}, "new": {"hauteur": value}},
            )

        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload


class TestColumnWhitelist:
    def test_unknown_column_reports_the_offending_names(self):
        with pytest.raises(UnknownColumnError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"nope": 1, "also_nope": 2}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.unknown_column
        assert exc.value.columns == ["also_nope", "nope"]

    def test_unknown_column_in_old_is_rejected_too(self):
        with pytest.raises(UnknownColumnError):
            _load(
                "adresse",
                "update",
                {
                    "key": {"cle_interop_ban": "a"},
                    "new": {"numero": 1},
                    "old": {"nope": 1},
                },
            )

    @pytest.mark.parametrize(
        ("table_name", "key", "column"),
        [
            ("adresse", {"cle_interop_ban": "a"}, "rnb_id"),
            ("rnb", {"rnb_id": "a"}, "numero"),
            ("parcelle", {"reference_cadastrale": "a"}, "position"),
        ],
    )
    def test_a_column_of_another_table_is_unknown(self, table_name, key, column):
        with pytest.raises(UnknownColumnError):
            _load(table_name, "update", {"key": key, "new": {column: 1}})

    def test_key_echoed_in_new_is_ignored_and_reported(self):
        result = _load("adresse", "insert", ADRESSE_INSERT_PAYLOAD)
        assert "cle_interop_ban" not in result.values
        assert result.ignored_columns == frozenset({"cle_interop_ban"})

    def test_rnb_key_echoed_in_new_is_ignored(self):
        result = _load(
            "rnb",
            "update",
            {
                "key": {"rnb_id": "ABC1234567"},
                "new": {"rnb_id": "OTHER9999999", "position": POINT_HEX},
            },
        )
        assert result.values == {"position": POINT_HEX}
        assert result.ignored_columns == frozenset({"rnb_id"})

    def test_key_echoed_in_old_is_ignored(self):
        result = _load("adresse", "delete", ADRESSE_DELETE_PAYLOAD)
        assert "cle_interop_ban" not in result.previous
        assert result.ignored_columns == frozenset()

    def test_explicit_null_is_a_value_not_an_absence(self):
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"nom_ld": None, "numero": 4}},
        )
        assert result.values == {"nom_ld": None, "numero": 4}

    def test_absent_column_is_not_part_of_the_diff(self):
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"numero": 4}},
        )
        assert "nom_voie" not in result.values
        assert result.ignored_columns == frozenset()


class TestGeometry:
    def test_hex_ewkb_point_is_passed_through(self):
        result = _load("adresse", "update", ADRESSE_UPDATE_PAYLOAD)
        value = result.values["position"]
        assert value == ADRESSE_UPDATE_PAYLOAD["new"]["position"].lower()
        assert parse_ewkb_hex(value).srid == 4326

    def test_hex_ewkb_multipolygon_is_passed_through_bit_for_bit(self):
        result = _load("parcelle", "update", PARCELLE_UPDATE_PAYLOAD)
        assert result.values["emprise"] == MULTIPOLYGON_HEX
        assert result.previous["emprise"] == OTHER_MULTIPOLYGON_HEX

    def test_uppercase_hex_is_normalized_to_lowercase(self):
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"position": POINT_HEX.upper()}},
        )
        assert result.values["position"] == POINT_HEX

    def test_sub_metre_phantom_position_keeps_its_coordinates(self):
        """D5 is the applier's business: the contract never rounds a geometry
        (21.7% of the position updates are sub-metre re-serialisations)."""
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"position": PHANTOM_POINT_HEX}},
        )
        assert result.values["position"] == PHANTOM_POINT_HEX
        assert (
            _geometry(result.values["position"]).distance(_geometry(POINT_HEX)) < 0.01
        )

    def test_plain_wkb_without_srid_gets_the_column_srid(self):
        plain = wkb.dumps(_geometry(POINT_HEX), hex=True)
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"position": plain}},
        )
        value = result.values["position"]
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value).equals_exact(_geometry(POINT_HEX), tolerance=0)

    def test_plain_wkb_multipolygon_gets_the_column_srid(self):
        plain = wkb.dumps(_geometry(MULTIPOLYGON_HEX), hex=True)
        result = _load(
            "parcelle",
            "update",
            {"key": {"reference_cadastrale": "a"}, "new": {"emprise": plain}},
        )
        value = result.values["emprise"]
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value).equals_exact(_geometry(MULTIPOLYGON_HEX), tolerance=0)

    def test_big_endian_ewkb_is_accepted_and_preserved(self):
        """Both byte orders are valid EWKB; PostGIS canonicalises them."""
        big_endian = _ewkb_with_srid(
            wkb.dumps(_geometry(POINT_HEX), hex=True, big_endian=True), 4326
        )
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"position": big_endian}},
        )
        value = result.values["position"]
        assert parse_ewkb_hex(value).byte_order == ">"
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value).equals_exact(_geometry(POINT_HEX), tolerance=0)

    def test_polygon_emprise_is_promoted_to_multipolygon(self):
        """A MULTIPOLYGON column refuses a Polygon (``22023``): the writer
        ships single-part emprises, promote rather than skip."""
        result = _load(
            "parcelle",
            "update",
            {"key": {"reference_cadastrale": "a"}, "new": {"emprise": POLYGON_HEX}},
        )
        value = result.values["emprise"]
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value).geom_type == "MultiPolygon"
        # Lossless: the promoted multipolygon is the original single-part one.
        assert value == MULTIPOLYGON_HEX

    def test_geojson_point_is_accepted(self):
        result = _load(
            "adresse",
            "update",
            {
                "key": {"cle_interop_ban": "a"},
                "new": {"position": {"type": "Point", "coordinates": [3.0, 45.0]}},
            },
        )
        value = result.values["position"]
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value) == Point(3.0, 45.0)

    @pytest.mark.parametrize(
        "geojson",
        [
            {"type": "MultiPolygon", "coordinates": []},
            {
                "type": "Polygon",
                "coordinates": [
                    [[2.0, 48.0], [3.0, 48.0], [3.0, 49.0], [2.0, 49.0], [2.0, 48.0]]
                ],
            },
        ],
    )
    def test_geojson_emprise_is_accepted(self, geojson):
        """A GeoJSON Polygon is promoted like its hex counterpart."""
        result = _load(
            "parcelle",
            "update",
            {"key": {"reference_cadastrale": "a"}, "new": {"emprise": geojson}},
        )
        value = result.values["emprise"]
        assert parse_ewkb_hex(value).srid == 4326
        assert _geometry(value).geom_type == "MultiPolygon"

    def test_wrong_geometry_type_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "parcelle",
                "update",
                {"key": {"reference_cadastrale": "a"}, "new": {"emprise": POINT_HEX}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload
        assert "MultiPolygon" in str(exc.value)

        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "rnb",
                "update",
                {"key": {"rnb_id": "a"}, "new": {"position": MULTIPOLYGON_HEX}},
            )
        assert "Point" in str(exc.value)

    def test_geojson_point_is_not_a_multipolygon(self):
        with pytest.raises(DiffPayloadError):
            _load(
                "parcelle",
                "update",
                {
                    "key": {"reference_cadastrale": "a"},
                    "new": {"emprise": {"type": "Point", "coordinates": [3.0, 45.0]}},
                },
            )

    def test_wrong_srid_is_invalid_payload(self):
        lambert = _ewkb_with_srid(wkb.dumps(Point(700000.0, 6600000.0), hex=True), 2154)
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"position": lambert}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload
        assert "SRID" in str(exc.value)

    @pytest.mark.parametrize("dimension", ["Z", "M"])
    def test_extra_dimensions_are_invalid_payload(self, dimension):
        """The referentiels columns are 2D: PostGIS refuses ``400/22023`` and
        §5.3 requires the contract to catch it locally."""
        ewkb = _ewkb_with_srid(
            wkb.dumps(from_wkt(f"POINT {dimension} (3 45 10)"), hex=True), 4326
        )
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"position": ewkb}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload
        assert dimension in str(exc.value)

    def test_geojson_extra_dimension_is_invalid_payload(self):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {
                    "key": {"cle_interop_ban": "a"},
                    "new": {"position": {"type": "Point", "coordinates": [3, 45, 10]}},
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_extra_dimensions_are_rejected_on_emprise_too(self):
        """Promotion must not let a Z Polygon through as a Z MultiPolygon."""
        polygon_z = from_wkt("POLYGON Z ((0 0 1, 1 0 1, 1 1 1, 0 0 1))")
        with pytest.raises(DiffPayloadError):
            _load(
                "parcelle",
                "update",
                {
                    "key": {"reference_cadastrale": "a"},
                    "new": {
                        "emprise": _ewkb_with_srid(wkb.dumps(polygon_z, hex=True), 4326)
                    },
                },
            )

    @pytest.mark.parametrize(
        "value",
        [
            "not-hex",
            "0101",
            "SRID=4326;POINT(3 45)",
            "0101000020e6100000",
            {"type": "Point"},
            {"type": "Point", "coordinates": "nope"},
            42,
        ],
    )
    def test_malformed_geometry_is_invalid_payload(self, value):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"position": value}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    @pytest.mark.parametrize(
        "value",
        [
            # Full 'type'/'coordinates' shape, but not a GeoJSON geometry:
            # Shapely raises AttributeError/KeyError on these, which must not
            # escape a validator (it would abort the whole drain). The two
            # "Feature" cases never reach Shapely: the contract's own guard
            # refuses them.
            {"type": 3, "coordinates": [3, 45]},
            {"type": None, "coordinates": [3, 45]},
            {"type": "Feature", "coordinates": [3, 45]},
            {"type": "Feature", "geometry": 5},
        ],
    )
    def test_non_geojson_mapping_is_invalid_payload(self, value):
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"position": value}},
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_absurdly_nested_coordinates_is_invalid_payload(self):
        coordinates: Any = [3.0, 45.0]
        for _ in range(1000):
            coordinates = [coordinates]
        with pytest.raises(DiffPayloadError) as exc:
            _load(
                "adresse",
                "update",
                {
                    "key": {"cle_interop_ban": "a"},
                    "new": {"position": {"type": "Point", "coordinates": coordinates}},
                },
            )
        assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_numero_is_bounded_by_the_int4_column(self):
        for numero in (_INT4_MIN, _INT4_MAX):
            result = _load(
                "adresse",
                "update",
                {"key": {"cle_interop_ban": "a"}, "new": {"numero": numero}},
            )
            assert result.values["numero"] == numero
        for numero in (_INT4_MIN - 1, _INT4_MAX + 1, 2**40):
            with pytest.raises(DiffPayloadError) as exc:
                _load(
                    "adresse",
                    "update",
                    {"key": {"cle_interop_ban": "a"}, "new": {"numero": numero}},
                )
            assert exc.value.skip_reason is DataDiffSkipReasonEnum.invalid_payload

    def test_ewkb_with_srid_helper_is_idempotent(self):
        """A second SRID header would silently corrupt the geometry."""
        add_srid = external_payload_module._ewkb_with_srid
        assert add_srid(POINT_HEX, 4326) == POINT_HEX

        plain = wkb.dumps(_geometry(POINT_HEX), hex=True)
        with_srid = add_srid(plain, 4326)
        assert with_srid == POINT_HEX
        assert _geometry(with_srid).equals_exact(_geometry(POINT_HEX), tolerance=0)

        with pytest.raises(ValueError):
            add_srid(POINT_HEX, 2154)
        with pytest.raises(ValueError):
            add_srid("0101", 4326)
        with pytest.raises(ValueError):
            add_srid(POINT_HEX[:12], 4326)  # SRID flag set, header truncated

    def test_nullable_geometry_accepts_an_explicit_null(self):
        """``adresse.position`` is nullable: null means "write NULL"."""
        result = _load(
            "adresse",
            "update",
            {"key": {"cle_interop_ban": "a"}, "new": {"position": None}},
        )
        assert result.values == {"position": None}

    @pytest.mark.parametrize(
        ("value", "expected_type", "expected_hex"),
        [
            (POINT_HEX, Point, POINT_HEX),
            (POINT_HEX.upper(), Point, POINT_HEX),
            (MULTIPOLYGON_HEX, MultiPolygon, MULTIPOLYGON_HEX),
            (POLYGON_HEX, MultiPolygon, MULTIPOLYGON_HEX),
        ],
    )
    def test_normalize_helper_returns_hex_ewkb_srid_4326(
        self, value, expected_type, expected_hex
    ):
        normalized = normalize_referentiel_geometry(value, expected_type)
        assert normalized == expected_hex
        # Never WKT: the value stays hex EWKB, SRID 4326, byte-for-byte.
        assert parse_ewkb_hex(normalized).srid == 4326

    def test_normalize_helper_converts_geojson_to_hex_ewkb(self):
        normalized = normalize_referentiel_geometry(
            {"type": "Point", "coordinates": [3.0, 45.0]}, Point
        )
        assert bytes.fromhex(normalized)
        assert parse_ewkb_hex(normalized).srid == 4326
        assert _geometry(normalized) == Point(3.0, 45.0)

    def test_normalize_helper_rejects_an_unsupported_value(self):
        with pytest.raises(ValueError):
            normalize_referentiel_geometry(42, Point)


class TestRealPayloadFixtures:
    def test_adresse_insert_fixture(self):
        result = _load("adresse", "insert", ADRESSE_INSERT_PAYLOAD)
        assert result.key == {"cle_interop_ban": "03286_0n7pad_00016"}
        assert result.values == {
            "rep": None,
            "nom_ld": "Fromenteau",
            "numero": 16,
            "nom_voie": "Chemin de Fromenteau",
            "position": ADRESSE_INSERT_PAYLOAD["new"]["position"].lower(),
            "code_insee": "03286",
            "code_postal": "03400",
            "nom_commune": "Toulon-sur-Allier",
        }
        assert result.ignored_columns == frozenset({"cle_interop_ban"})
        assert result.previous == {}

    def test_adresse_update_fixture(self):
        result = _load("adresse", "update", ADRESSE_UPDATE_PAYLOAD)
        assert result.values == {
            "position": ADRESSE_UPDATE_PAYLOAD["new"]["position"].lower()
        }
        assert result.previous == {
            "position": ADRESSE_UPDATE_PAYLOAD["old"]["position"].lower()
        }

    def test_adresse_delete_fixture(self):
        result = _load("adresse", "delete", ADRESSE_DELETE_PAYLOAD)
        assert result.is_delete is True
        assert result.values == {}
        assert result.previous["nom_voie"] == "chemin de Faris"

    def test_rnb_insert_fixture(self):
        result = _load("rnb", "insert", RNB_INSERT_PAYLOAD)
        assert result.key == {"rnb_id": "ABC1234567"}
        assert result.values == {
            "position": POINT_HEX,
            "emprise": MULTIPOLYGON_HEX,
            "cle_interop_ban": ["75115_8669_00001"],
            "hauteur": 1200,
        }

    def test_parcelle_update_fixture(self):
        result = _load("parcelle", "update", PARCELLE_UPDATE_PAYLOAD)
        assert result.key == {"reference_cadastrale": "75115000AB0045"}
        assert result.values == {"emprise": MULTIPOLYGON_HEX}
        assert result.previous == {"emprise": OTHER_MULTIPOLYGON_HEX}

    @pytest.mark.parametrize(("table_name", "diff_type", "payload"), ALL_FIXTURES)
    def test_values_never_leave_the_writable_columns(
        self, table_name, diff_type, payload
    ):
        """Invariant of the write-row construction (§6.5): only declared,
        writable, non-key columns are ever sent."""
        spec = EXTERNAL_TABLE_SPECS[table_name]
        result = _load(table_name, diff_type, payload)
        assert set(result.values) <= set(spec.writable_columns)
        assert set(result.key) == set(spec.key_columns)
        assert set(result.ignored_columns) <= set(spec.key_columns)

    def test_a_delete_without_any_new_key_is_processed_like_any_other(self):
        result = _load(
            "adresse",
            "delete",
            {
                "key": {"cle_interop_ban": COMMA_KEY},
                "old": {"numero": 388, "code_postal": "72000"},
            },
        )
        assert result.key == {"cle_interop_ban": COMMA_KEY}
        assert result.values == {}
        assert result.previous == {"numero": 388, "code_postal": "72000"}
