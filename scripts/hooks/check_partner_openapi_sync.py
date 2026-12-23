#!/usr/bin/env python3
"""
IPPER Partner API Sync Checker

Verifie que le contrat OpenAPI de l'API partenaire versionne dans le depot
(docs/api/partner-openapi-v1.json) reste identique a celui que le code genere.
Tout ecart signifie qu'une route, un champ, un parametre ou un libelle a change
sans que l'instantane soit regenere : lancer `make partner-openapi` et committer
le fichier dans la PR qui change le contrat, avec le bump de PARTNER_API_VERSION
et sa ligne dans PARTNER_API_CHANGELOG (app/partner_api.py).

La comparaison porte sur le texte du fichier : quand le hook est vert,
`make partner-openapi` ne modifie rien.

Variables d'environnement:
    CUSTOM_HOOKS_WARN_ONLY=1       Mode warning seulement (ne bloque pas les commits)
"""

import json
import os
from pathlib import Path
import sys


# Ensure the project root is importable when run from the repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from scripts.export_partner_openapi import (  # noqa: E402
    SNAPSHOT_PATH,
    render_partner_openapi,
)


def _operations(document: dict) -> set[str]:
    """``{"GET /v1/sites", ...}`` for every operation of the document."""
    return {
        f"{method.upper()} {path}"
        for path, operations in document.get("paths", {}).items()
        for method in operations
    }


def _schemas(document: dict) -> set[str]:
    return set(document.get("components", {}).get("schemas", {}))


def summarize_drift(committed: dict, generated: dict) -> list[str]:
    """Human-readable differences between the committed and the generated contract.

    Only the structure is summarised (version, operations, schemas); a change
    inside an operation or a schema is reported as a single generic line. Empty
    when both documents are equal.
    """
    lines: list[str] = []

    committed_version = committed.get("info", {}).get("version")
    generated_version = generated.get("info", {}).get("version")
    if committed_version != generated_version:
        lines.append(
            f"Version du contrat : {committed_version} dans l'instantane, "
            f"{generated_version} dans le code"
        )

    committed_operations, generated_operations = (
        _operations(committed),
        _operations(generated),
    )
    for operation in sorted(generated_operations - committed_operations):
        lines.append(
            f"Operation {operation} : presente dans le code, absente de l'instantane"
        )
    for operation in sorted(committed_operations - generated_operations):
        lines.append(
            f"Operation {operation} : presente dans l'instantane, absente du code"
        )

    committed_schemas, generated_schemas = _schemas(committed), _schemas(generated)
    for schema in sorted(generated_schemas - committed_schemas):
        lines.append(
            f"Schema '{schema}' : present dans le code, absent de l'instantane"
        )
    for schema in sorted(committed_schemas - generated_schemas):
        lines.append(
            f"Schema '{schema}' : present dans l'instantane, absent du code"
        )

    if not lines and committed != generated:
        lines.append(
            "Contenu d'une operation ou d'un schema modifie "
            "(champ, type, parametre, description...)"
        )
    return lines


def main() -> int:
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    if not SNAPSHOT_PATH.exists():
        print(f"❌ Contrat partenaire introuvable: {SNAPSHOT_PATH}")
        print("📖 Lancer make partner-openapi et committer le fichier")
        return 0 if warn_only else 1

    committed_text = SNAPSHOT_PATH.read_text(encoding="utf-8")
    generated_text = render_partner_openapi()
    if committed_text == generated_text:
        print("✅ Contrat partenaire synchronise avec le code")
        return 0

    errors = summarize_drift(json.loads(committed_text), json.loads(generated_text))
    if not errors:
        errors.append("Formatage different de celui de make partner-openapi")

    if warn_only:
        print("⚠️  WARNINGS - Contrat partenaire desynchronise du code:\n")
    else:
        print("❌ Contrat partenaire desynchronise du code:\n")

    for error in errors:
        print(f"  {error}")

    error_count = len(errors)
    print(
        f"\n📊 Total: {error_count} ecart{'s' if error_count > 1 else ''} detecte{'s' if error_count > 1 else ''}"
    )
    print(
        f"📖 Lancer make partner-openapi et committer {SNAPSHOT_PATH} "
        "(avec le bump de PARTNER_API_VERSION)"
    )

    if warn_only:
        print("\n⚠️  Mode WARN-ONLY active - commit autorise malgre les ecarts")
        print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
