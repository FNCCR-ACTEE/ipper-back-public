#!/usr/bin/env python3
"""
IPPER Dead Code Checker

Reports the definitions of the project that nothing references (GUIDELINES.md § 12),
using vulture as the analysis engine. The whole project is analysed on every run
because a definition is only dead when no other file uses it.

Only definition-level findings are reported: classes, functions, methods,
properties, imports and unreachable code. The "variable" and "attribute" kinds
of vulture are dropped on purpose: in a FastAPI application they are Pydantic
fields, SQLAlchemy columns and enum members, which are serialised by name and
never read through an attribute access. Reporting them would require
whitelisting every field of every schema.

Configuration lives in ``[tool.vulture]`` of ``pyproject.toml``: ``paths``,
``exclude``, ``min_confidence``, ``ignore_decorators`` (framework callbacks that
are never called by name) and ``ignore_names`` (the versioned whitelist, one
comment per entry).

Usage:
    python scripts/hooks/check_dead_code.py [vulture options] [paths...]

    Without argument the paths of pyproject.toml are analysed. Command line
    options follow the vulture CLI and override pyproject.toml.

Exit codes:
    0: No dead code (or warn-only mode enabled)
    1: Dead code detected

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Warning mode only (does not block commits)
                                   Applies to every IPPER custom hook
"""

import os
from pathlib import Path
import sys

import vulture
from vulture.config import make_config
from vulture.core import Item


# vulture kinds that denote a definition. "variable" and "attribute" are the
# serialised-by-name fields described in the module docstring.
REPORTED_KINDS = frozenset(
    {"class", "function", "method", "property", "import", "unreachable_code"}
)


def find_dead_code(argv: list[str]) -> list[Item]:
    """Run vulture with the pyproject.toml configuration and keep the definitions.

    Args:
        argv: vulture command line arguments (paths and options). They override
            the ``[tool.vulture]`` section of the pyproject.toml of the current
            directory, which is read in every case.

    Returns:
        The unused definitions, ordered by file and line.
    """
    config = make_config(argv)
    checker = vulture.Vulture(
        verbose=config["verbose"],
        ignore_names=config["ignore_names"],
        ignore_decorators=config["ignore_decorators"],
    )
    checker.scavenge(config["paths"], exclude=config["exclude"])
    unused = checker.get_unused_code(
        min_confidence=config["min_confidence"], sort_by_size=config["sort_by_size"]
    )
    return [item for item in unused if item.typ in REPORTED_KINDS]


def format_item(item: Item) -> str:
    """Format one finding as ``file:line: unused <kind> '<name>' (<confidence>%)``."""
    kind = item.typ.replace("_", " ")
    filename = Path(item.filename)
    if filename.is_absolute():
        try:
            filename = filename.relative_to(Path.cwd())
        except ValueError:
            pass
    return (
        f"{filename}:{item.first_lineno}: "
        f"unused {kind} '{item.name}' ({item.confidence}% confidence)"
    )


def main() -> int:
    """Entry point.

    Returns:
        0 on success, 1 when dead code is found
    """
    items = find_dead_code(sys.argv[1:])

    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    if items:
        if warn_only:
            print("⚠️  WARNINGS - Code mort détecté (définitions sans référence):\n")
        else:
            print("❌ Code mort détecté (définitions sans référence):\n")

        for item in items:
            print(f"  {format_item(item)}")

        count = len(items)
        plural = "s" if count > 1 else ""
        print(f"\n📊 Total: {count} définition{plural} sans référence")
        print(
            "📖 Voir GUIDELINES.md § 12. Hooks Prek (ipper-check-dead-code) : "
            "supprimer la définition, ou l'ajouter commentée à "
            "[tool.vulture].ignore_names si elle est utilisée dynamiquement"
        )

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Aucun code mort détecté")
    return 0


if __name__ == "__main__":
    sys.exit(main())
