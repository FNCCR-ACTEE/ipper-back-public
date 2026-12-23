"""Unit tests for the IPPER DB comments hook."""

from sqlalchemy import Column, Integer, MetaData, Table

from app.db.base import Base, ReferentielBase
from scripts.hooks import check_db_comment
from scripts.hooks.check_db_comment import missing_comments


def _metadata(table_comment: str | None, column_comment: str | None) -> MetaData:
    """A scratch metadata holding one table with one column."""
    metadata = MetaData()
    Table(
        "scratch",
        metadata,
        Column("id", Integer, primary_key=True, comment=column_comment),
        comment=table_comment,
    )
    return metadata


class TestMissingComments:
    def test_a_fully_commented_table_passes(self):
        """
        GIVEN a table and its column, both commented
        WHEN the hook checks the metadata
        THEN nothing is reported
        """
        metadata = _metadata("Table de test.", "Identifiant.")

        assert missing_comments((metadata,)) == []

    def test_a_table_without_comment_is_reported(self):
        """
        GIVEN a table without comment whose column is commented
        WHEN the hook checks the metadata
        THEN the table is reported
        """
        metadata = _metadata(None, "Identifiant.")

        assert missing_comments((metadata,)) == [
            "Table 'scratch' : commentaire de table manquant"
        ]

    def test_a_column_without_comment_is_reported(self):
        """
        GIVEN a commented table whose column has no comment
        WHEN the hook checks the metadata
        THEN the column is reported
        """
        metadata = _metadata("Table de test.", None)

        assert missing_comments((metadata,)) == [
            "scratch.id : commentaire de colonne manquant"
        ]

    def test_an_empty_comment_counts_as_missing(self):
        """
        GIVEN a table and a column whose comments are empty strings
        WHEN the hook checks the metadata
        THEN both are reported
        """
        metadata = _metadata("", "")

        assert len(missing_comments((metadata,))) == 2


class TestRepository:
    def test_every_model_table_and_column_is_commented(self):
        """
        GIVEN the app and referentiel metadata
        WHEN the hook checks them
        THEN no table nor column lacks a comment
        """
        assert missing_comments((Base.metadata, ReferentielBase.metadata)) == []


class TestMain:
    def test_main_fails_on_a_missing_comment(self, monkeypatch, capsys):
        """
        GIVEN a model column without comment, warn-only mode off
        WHEN the hook runs
        THEN it exits with 1 and names the column
        """
        monkeypatch.delenv("CUSTOM_HOOKS_WARN_ONLY", raising=False)
        monkeypatch.setattr(
            check_db_comment,
            "missing_comments",
            lambda _metadatas: ["scratch.id : commentaire de colonne manquant"],
        )

        assert check_db_comment.main() == 1
        assert "scratch.id" in capsys.readouterr().out

    def test_main_only_warns_in_warn_only_mode(self, monkeypatch):
        """
        GIVEN a missing comment and CUSTOM_HOOKS_WARN_ONLY=1
        WHEN the hook runs
        THEN it exits with 0
        """
        monkeypatch.setenv("CUSTOM_HOOKS_WARN_ONLY", "1")
        monkeypatch.setattr(
            check_db_comment,
            "missing_comments",
            lambda _metadatas: ["scratch.id : commentaire de colonne manquant"],
        )

        assert check_db_comment.main() == 0
