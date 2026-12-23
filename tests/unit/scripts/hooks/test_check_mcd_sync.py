"""Unit tests for the MCD synchronisation hook.

The hook compares the SQLAlchemy models with ``docs/mcd_cible_v1.md``. It must
see the geographic reference tables too: they live on a second metadata object
(``ReferentielBase``, see app/db/base.py), and a table the hook cannot see is a
table nobody keeps documented.
"""

from pathlib import Path

from scripts.hooks.check_mcd_sync import (
    MCD_PATH,
    compare,
    load_model_tables,
    parse_mcd_entities,
)


REFERENTIEL_TABLES = {
    "referentiel_rnb": {"rnb_id", "emprise", "position", "cle_interop_ban", "hauteur"},
    "referentiel_adresse": {
        "cle_interop_ban",
        "numero",
        "rep",
        "nom_voie",
        "code_postal",
        "code_insee",
        "nom_commune",
        "nom_ld",
        "position",
    },
    "referentiel_adresse_bdnb": {
        "cle_interop_ban",
        "numero",
        "rep",
        "nom_voie",
        "code_postal",
        "code_insee",
        "nom_commune",
        "nom_ld",
        "lon",
        "lat",
    },
    "referentiel_parcelle": {"reference_cadastrale", "emprise"},
}


class TestLoadModelTables:
    def test_reference_tables_are_loaded_from_their_own_metadata(self):
        """GIVEN the models WHEN they are loaded THEN the referentiel_* tables of
        ReferentielBase are reported, with their columns."""
        models = load_model_tables()

        for table, columns in REFERENTIEL_TABLES.items():
            assert models[table] == columns

    def test_app_tables_are_still_loaded(self):
        models = load_model_tables()

        assert "site" in models
        assert "data_diff" in models


class TestCompare:
    def test_missing_reference_table_is_reported(self):
        """GIVEN a documented MCD without the reference tables WHEN it is
        compared THEN each one is reported as a missing entity."""
        models = load_model_tables()
        mcd = {
            table: columns
            for table, columns in parse_mcd_entities(MCD_PATH.read_text()).items()
            if not table.startswith("referentiel_")
        }

        errors = compare(mcd, models)

        assert any("referentiel_rnb" in error for error in errors)
        assert any("referentiel_adresse" in error for error in errors)
        assert any("referentiel_adresse_bdnb" in error for error in errors)
        assert any("referentiel_parcelle" in error for error in errors)

    def test_missing_reference_column_is_reported(self):
        models = {
            "referentiel_rnb": {"rnb_id", "emprise", "position", "hauteur"},
        }

        errors = compare({"referentiel_rnb": {"rnb_id", "emprise"}}, models)

        # Sorted, as the hook reports them.
        assert errors == [
            "referentiel_rnb.hauteur : colonne du modele absente du MCD",
            "referentiel_rnb.position : colonne du modele absente du MCD",
        ]


class TestCommittedMcd:
    def test_the_committed_mcd_documents_every_reference_column(self):
        """Every reference entity is in the committed MCD, with its columns."""
        mcd = parse_mcd_entities(Path(MCD_PATH).read_text())

        for table, columns in REFERENTIEL_TABLES.items():
            assert mcd[table] == columns

    def test_the_committed_mcd_is_in_sync_with_the_models(self):
        mcd = parse_mcd_entities(Path(MCD_PATH).read_text())

        assert compare(mcd, load_model_tables()) == []
