#!/usr/bin/env python3
"""
IPPER DB Comments Checker

Every table and every column declared by the SQLAlchemy models must carry a
PostgreSQL comment (``comment=`` on the column, ``"comment"`` in
``__table_args__`` for the table). The comments are the schema documentation
of the data teams, who read the database (DBeaver...) without access to this
repository: they are written in French, for a data reader (business meaning,
unit, source, meaning of NULL, "Calculé" / "Technique" markers).

No existing gap is tolerated: the hook fails on the first table or column
without a comment. Both metadata objects are read: the app schema (``Base``)
and the geographic reference tables (``ReferentielBase``). Third-party tables
(Procrastinate, PostGIS, Alembic) are not in the metadata, so they are out of
scope by construction.

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Warning-only mode (does not block commits)
"""

import os
from pathlib import Path
import sys

from sqlalchemy import MetaData


# Ensure the project root is importable when run from the repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from app.db.base import Base, ReferentielBase  # noqa: E402
import app.models  # noqa: E402, F401 - registers every model on both metadata


def missing_comments(metadatas: tuple[MetaData, ...]) -> list[str]:
    """Tables and columns of ``metadatas`` that declare no comment, sorted."""
    errors: list[str] = []
    tables = sorted(
        (table for metadata in metadatas for table in metadata.tables.values()),
        key=lambda table: table.name,
    )
    for table in tables:
        if not table.comment:
            errors.append(f"Table '{table.name}' : commentaire de table manquant")
        for column in table.columns:
            if not column.comment:
                errors.append(
                    f"{table.name}.{column.name} : commentaire de colonne manquant"
                )
    return errors


def main() -> int:
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    errors = missing_comments((Base.metadata, ReferentielBase.metadata))

    if errors:
        if warn_only:
            print("⚠️  WARNINGS - Commentaires de base de données manquants :\n")
        else:
            print("❌ Commentaires de base de données manquants :\n")

        for error in errors:
            print(f"  {error}")

        error_count = len(errors)
        print(
            f"\n📊 Total : {error_count} commentaire{'s' if error_count > 1 else ''} "
            f"manquant{'s' if error_count > 1 else ''}"
        )
        print(
            "💡 Ajouter comment=\"...\" sur la colonne et \"comment\" dans "
            "__table_args__ pour la table, en français, pour un lecteur data "
            "(sens métier, unité, source, sens de NULL), puis "
            'make revise-db MSG="..."'
        )
        print("📖 Voir GUIDELINES.md - Base de Données, Commentaires")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les manques")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Toutes les tables et colonnes ont un commentaire")
    return 0


if __name__ == "__main__":
    sys.exit(main())
