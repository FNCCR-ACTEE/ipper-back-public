from sqlalchemy.dialects import postgresql

from app.enums.energy_type import EnergyTypeEnum
from app.enums.usage_batiment import UsageBatimentEnum
from app.schemas.carto import SiteSearchParams
from app.services.site_search import (
    _ACCENT_GROUPS,
    _TRANSLATE_FROM,
    _TRANSLATE_TO,
    MAX_RESULTS,
    build_display_adresse,
    build_search_query,
    normalize_text,
    tokenize_query,
)


class TestNormalizeText:
    def test_folds_case_accents_and_punctuation(self):
        assert normalize_text("École Jules-Ferry") == "ecole jules ferry"

    def test_apostrophe_splits_the_article(self):
        assert normalize_text("L'ÉCOLE") == "l ecole"

    def test_ligatures_expand_to_two_letters(self):
        assert normalize_text("Cœur d'Alène") == "coeur d alene"

    def test_collapses_blank_runs_and_trims(self):
        assert normalize_text("  12, rue   de la  Paix ") == "12 rue de la paix"

    def test_empty_or_punctuation_only_gives_empty(self):
        assert normalize_text("") == ""
        assert normalize_text("##") == ""

    def test_every_mapped_char_folds_to_its_ascii(self):
        for source_chars, expected in _ACCENT_GROUPS.items():
            for char in source_chars:
                assert normalize_text(char) == expected


class TestTranslateMap:
    def test_from_and_to_have_the_same_length(self):
        # Postgres translate() silently DELETES characters when the `to`
        # string is shorter than `from`: the two must stay aligned.
        assert len(_TRANSLATE_FROM) == len(_TRANSLATE_TO)

    def test_no_duplicate_source_char(self):
        assert len(set(_TRANSLATE_FROM)) == len(_TRANSLATE_FROM)


class TestTokenizeQuery:
    def test_drops_linking_words(self):
        assert tokenize_query("mairie de saumur") == ["mairie", "saumur"]

    def test_keeps_tokens_when_all_are_linking_words(self):
        assert tokenize_query("de la") == ["de", "la"]

    def test_dedupes_preserving_order(self):
        assert tokenize_query("Mairie mairie") == ["mairie"]

    def test_punctuation_only_gives_no_token(self):
        assert tokenize_query("##") == []


class TestBuildDisplayAdresse:
    def _row(self, **overrides):
        row = {
            "cle_interop_ban": None,
            "numero": None,
            "rep": None,
            "nom_voie": None,
            "code_postal": None,
            "nom_commune": None,
            "adresse_manuelle": None,
            "adresse_label_import": None,
            "code_postal_import": None,
            "nom_commune_import": None,
        }
        row.update(overrides)
        return row

    def test_ban_address_wins(self):
        row = self._row(
            cle_interop_ban="49328_1234_00013",
            numero=13,
            rep="bis",
            nom_voie="rue Marcel Cachan",
            code_postal="49400",
            nom_commune="Saumur",
            adresse_manuelle="ignored",
        )
        assert build_display_adresse(row) == "13 bis rue Marcel Cachan, 49400 Saumur"

    def test_manual_address_before_import(self):
        row = self._row(
            adresse_manuelle=" Lieu-dit Les Landes ",
            adresse_label_import="ignored",
        )
        assert build_display_adresse(row) == "Lieu-dit Les Landes"

    def test_import_fallback(self):
        row = self._row(
            adresse_label_import="2 place de la Mairie",
            code_postal_import="49400",
            nom_commune_import="Saumur",
        )
        assert build_display_adresse(row) == "2 place de la Mairie, 49400 Saumur"

    def test_no_address_gives_none(self):
        assert build_display_adresse(self._row()) is None


class TestBuildSearchQuery:
    def _compile(self, params: SiteSearchParams) -> str:
        q = params.q.strip()
        stmt = build_search_query(params, "".join(q.split()), tokenize_query(q))
        return str(
            stmt.compile(
                dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
            )
        )

    def test_base_query_shape(self):
        sql = self._compile(SiteSearchParams(q="mairie", op_id="123456789"))

        assert f"LIMIT {MAX_RESULTS}" in sql
        assert "strpos(" in sql
        assert "regexp_replace(" in sql and "'g')" in sql
        assert "ESCAPE" in sql
        assert "site.op_id = '123456789'" in sql
        # The PDL lookup is scoped to the organisation (index on pdl.op_id)
        assert "pdl.op_id = '123456789'" in sql
        # Ties are ordered on the normalised name, not on the raw name whose
        # order depends on the database collation
        assert (
            sql.split("ORDER BY")[1]
            .rstrip()
            .endswith("sites.normalized_nom, sites.id \n LIMIT 20")
        )
        assert "lower(sites.nom)" not in sql
        # No filter clause when no filter is active
        assert "usage_principal IN" not in sql
        assert "surface_totale" not in sql
        assert "type_energie" not in sql

    def test_filters_are_applied_only_when_set(self):
        sql = self._compile(
            SiteSearchParams(
                q="mairie",
                op_id="123456789",
                usages=[UsageBatimentEnum.ecole],
                types_energie=[EnergyTypeEnum.gaz_naturel],
                surface_min=10,
                surface_max=500,
            )
        )

        assert "site.usage_principal IN ('ecole')" in sql
        assert "coalesce(site.surface_totale, 0) >= 10" in sql
        assert "coalesce(site.surface_totale, 0) <= 500" in sql
        assert "pdl.type_energie IN ('gaz_naturel')" in sql

    def test_like_wildcards_in_pdl_prefix_are_escaped(self):
        sql = self._compile(SiteSearchParams(q="12%_", op_id="123456789"))

        # `%` is doubled by the literal-binds renderer; what matters is that
        # the wildcards of the typed text are escaped and ESCAPE is set.
        assert "lower(pdl.pdl_identifier) LIKE '12/%%/_' || '%%' ESCAPE '/'" in sql

    def test_pdl_prefix_drops_whitespace(self):
        sql = self._compile(SiteSearchParams(q="12 345 6", op_id="123456789"))

        assert "lower(pdl.pdl_identifier) LIKE '123456' || '%%' ESCAPE '/'" in sql
