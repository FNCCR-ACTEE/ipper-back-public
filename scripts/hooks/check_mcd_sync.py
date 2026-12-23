#!/usr/bin/env python3
"""
IPPER MCD Sync Checker

Verifie que le MCD (docs/mcd_cible_v1.md) reste synchronise avec les modeles
SQLAlchemy : memes tables, memes colonnes. Compare uniquement les NOMS
(les types mermaid sont volontairement simplifies et ne sont pas verifies).

Toute table ou colonne ajoutee/supprimee dans app/models/ doit etre reportee
dans l'entite mermaid correspondante du MCD, et inversement.

Variables d'environnement:
    CUSTOM_HOOKS_WARN_ONLY=1       Mode warning seulement (ne bloque pas les commits)
"""

import os
from pathlib import Path
import re
import sys


# Ensure the project root is importable when run from the repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

MCD_PATH = Path("docs/mcd_cible_v1.md")

# Mermaid entity block: 4-space indented "name {" ... 4-space indented "}"
ENTITY_RE = re.compile(r"^\s{4}(\w+)\s*\{\n(.*?)^\s{4}\}", re.M | re.S)


def parse_mcd_entities(text: str) -> dict[str, set[str]]:
    """Extract {entity: {column names}} from the mermaid erDiagram blocks.

    Each attribute line is "<type> <name> [PK|FK|UK] ["comment"]": the column
    name is always the second whitespace-separated token.
    """
    entities: dict[str, set[str]] = {}
    for match in ENTITY_RE.finditer(text):
        name, body = match.group(1), match.group(2)
        columns = {
            tokens[1]
            for line in body.strip().splitlines()
            if len(tokens := line.split()) >= 2
        }
        entities[name] = columns
    return entities


def load_model_tables() -> dict[str, set[str]]:
    """Import the SQLAlchemy metadata and return {table: {column names}}.

    Both metadata objects are read: the app schema (``Base``) and the
    geographic reference tables (``ReferentielBase``), which live on their own
    metadata (see app/db/base.py).
    """
    from app.db.base import Base, ReferentielBase
    import app.models  # noqa: F401 - registers every model on both metadata

    return {
        table.name: {column.name for column in table.columns}
        for metadata in (Base.metadata, ReferentielBase.metadata)
        for table in metadata.sorted_tables
    }


def compare(
    mcd: dict[str, set[str]], models: dict[str, set[str]]
) -> list[str]:
    errors: list[str] = []
    for table in sorted(set(models) - set(mcd)):
        errors.append(f"Table '{table}' : presente dans les modeles, absente du MCD")
    for table in sorted(set(mcd) - set(models)):
        errors.append(f"Entite '{table}' : presente dans le MCD, aucun modele associe")
    for table in sorted(set(mcd) & set(models)):
        for column in sorted(models[table] - mcd[table]):
            errors.append(f"{table}.{column} : colonne du modele absente du MCD")
        for column in sorted(mcd[table] - models[table]):
            errors.append(f"{table}.{column} : colonne du MCD absente du modele")
    return errors


def main() -> int:
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    if not MCD_PATH.exists():
        print(f"❌ MCD introuvable: {MCD_PATH}")
        return 0 if warn_only else 1

    mcd = parse_mcd_entities(MCD_PATH.read_text())
    if not mcd:
        print(f"❌ Aucune entite mermaid trouvee dans {MCD_PATH}")
        return 0 if warn_only else 1

    errors = compare(mcd, load_model_tables())

    if errors:
        if warn_only:
            print("⚠️  WARNINGS - MCD desynchronise des modeles SQLAlchemy:\n")
        else:
            print("❌ MCD desynchronise des modeles SQLAlchemy:\n")

        for error in errors:
            print(f"  {error}")

        error_count = len(errors)
        print(
            f"\n📊 Total: {error_count} ecart{'s' if error_count > 1 else ''} detecte{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Mettre a jour {MCD_PATH} pour refleter app/models/")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY active - commit autorise malgre les ecarts")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ MCD synchronise avec les modeles SQLAlchemy")
    return 0


if __name__ == "__main__":
    sys.exit(main())
