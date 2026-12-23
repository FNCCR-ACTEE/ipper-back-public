"""Unit tests of the pure ADICT answer parsers."""

import pytest

from app.integrations.grdf.parsing import (
    ParseError,
    extract_code_message,
    parse_json,
    parse_ndjson_stream,
    split_statuts,
)


class TestParseJson:
    def test_empty_body_is_none(self):
        assert parse_json("") is None
        assert parse_json(None) is None
        assert parse_json("  \n") is None

    def test_decodes_objects_and_lists(self):
        assert parse_json('{"a": 1}') == {"a": 1}
        assert parse_json("[1, 2]") == [1, 2]

    def test_invalid_json_raises(self):
        with pytest.raises(ParseError, match="JSON invalide"):
            parse_json("{not json")

    def test_tolerates_the_non_breaking_spaces_of_the_sandbox(self):
        body = '{\n\xa0\xa0"code_statut_traitement":\xa0"1000000005",\n\xa0"message":\xa0"Le\xa0PCE"\n}'

        assert parse_json(body) == {
            "code_statut_traitement": "1000000005",
            "message": "Le PCE",
        }
        assert list(parse_ndjson_stream([body.replace("\n", "")])) == [
            {"code_statut_traitement": "1000000005", "message": "Le PCE"}
        ]


class TestParseNdjsonStream:
    def test_skips_blank_lines(self):
        lines = ['{"a": 1}', "", "   ", '{"a": 2}']

        assert list(parse_ndjson_stream(lines)) == [{"a": 1}, {"a": 2}]

    def test_reports_the_faulty_line_number(self):
        with pytest.raises(ParseError, match="ligne 2"):
            list(parse_ndjson_stream(['{"a": 1}', "{broken"]))

    def test_refuses_a_non_object_line(self):
        with pytest.raises(ParseError, match="objet attendu"):
            list(parse_ndjson_stream(["[1, 2]"]))


class TestSplitStatuts:
    def test_separates_data_blocks_from_status_blocks(self):
        records = [
            {
                "pce": {"id_pce": "1"},
                "consommation": None,
                "statut_restitution": {"code": "1000008", "message": "rien"},
            },
            {
                "pce": {"id_pce": "1"},
                "consommation": {"energie": 1},
                "statut_restitution": None,
            },
            {"pce": {"id_pce": "1"}, "consommation": {"energie": 2}},
        ]

        data, statuts = split_statuts(records)

        assert [d["consommation"]["energie"] for d in data] == [1, 2]
        assert [(s.code, s.message) for s in statuts] == [("1000008", "rien")]

    def test_status_wins_over_data_in_the_same_block(self):
        records = [
            {"consommation": {"energie": 1}, "statut_restitution": {"code": "2000100"}}
        ]

        data, statuts = split_statuts(records)

        assert data == [] and statuts[0].code == "2000100"

    def test_droits_acces_trailer_is_a_status_block(self):
        records = [
            {"id_droit_acces": "x", "id_pce": "1", "code_statut_traitement": "ignored"},
            {"code_statut_traitement": "0000000000", "message_retour_traitement": "OK"},
        ]

        data, statuts = split_statuts(records)

        assert len(data) == 1
        assert [(s.code, s.message) for s in statuts] == [("0000000000", "OK")]

    def test_empty_code_is_not_a_status(self):
        data, statuts = split_statuts([{"statut_restitution": {"code": ""}}])

        assert len(data) == 1 and statuts == []


class TestExtractCodeMessage:
    def test_statut_restitution_shape(self):
        body = {
            "pce": {},
            "statut_restitution": {"code": 1000002, "message": "Aucun droit"},
        }

        assert extract_code_message(body) == ("1000002", "Aucun droit")

    def test_statut_traitement_shape(self):
        body = {
            "code_statut_traitement": "1000000003",
            "message_retour_traitement": "Existe",
        }

        assert extract_code_message(body) == ("1000000003", "Existe")

    def test_oauth_shape(self):
        body = {"error": "invalid_client", "error_description": "Bad secret"}

        assert extract_code_message(body) == ("invalid_client", "Bad secret")

    def test_bare_status_shape(self):
        assert extract_code_message({"code": "2000000", "message": "KO"}) == (
            "2000000",
            "KO",
        )

    def test_non_dict_or_empty_bodies(self):
        assert extract_code_message(None) == (None, None)
        assert extract_code_message([1]) == (None, None)
        assert extract_code_message({"code": "", "message": None}) == (None, None)
