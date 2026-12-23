#!/usr/bin/env python3
"""
IPPER Migration Naming Checker

Vérifie les conventions de nommage des fichiers de migration Alembic selon GUIDELINES.md.

Convention de nommage:
+---------------------+--------------------------------------+------------------------------------------+
| Élément             | Convention                           | Exemple                                  |
+=====================+======================================+==========================================+
| Fichier migration   | YYYY_MM_DD_HHMM_{description}        | 2025_01_15_0930_create_user_table.py     |
| Description         | snake_case                           | add_batiment_surface_column              |
+---------------------+--------------------------------------+------------------------------------------+

Usage:
    python scripts/hooks/check_migration_naming.py [files...]

Exit codes:
    0: Tous les checks passent (ou mode warn-only activé)
    1: Violations détectées

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Mode warning seulement (ne bloque pas les commits)
                                   Utile pendant le nettoyage du projet
                                   S'applique à tous les hooks personnalisés IPPER
"""

import os
import re
import sys
from pathlib import Path
from typing import List


def check_migration_filename(filepath: Path) -> List[str]:
    """
    Vérifie le nommage d'un fichier de migration Alembic.

    Format attendu: YYYY_MM_DD_HHMM_{description}.py
    - YYYY: Année (4 chiffres)
    - MM: Mois (2 chiffres, 01-12)
    - DD: Jour (2 chiffres, 01-31)
    - HHMM: Heure et minute (4 chiffres, 0000-2359)
    - description: snake_case descriptif

    Returns:
        Liste des erreurs
    """
    errors = []

    # Vérifier uniquement les fichiers dans app/migrations/versions/
    if "migrations" not in filepath.parts or "versions" not in filepath.parts:
        return []  # Skip non-migration files

    # Skip __init__.py et fichiers spéciaux
    if filepath.name.startswith("_") or filepath.name == "__pycache__":
        return []

    filename = filepath.stem  # Nom sans .py

    # Pattern complet: YYYY_MM_DD_HHMM_{description}
    pattern = r"^(\d{4})_(\d{2})_(\d{2})_(\d{4})_([a-z][a-z0-9_]*)$"
    match = re.match(pattern, filename)

    if not match:
        # Analyser le problème spécifique
        errors.append(_diagnose_filename_issue(filename, filepath))
    else:
        # Vérifier la validité de la date/heure
        year, month, day, time, description = match.groups()

        # Vérifier mois (01-12)
        if not (1 <= int(month) <= 12):
            errors.append(f"{filepath}: Mois invalide '{month}' (doit être 01-12)")

        # Vérifier jour (01-31) - simplification, on ne vérifie pas les jours par mois
        if not (1 <= int(day) <= 31):
            errors.append(f"{filepath}: Jour invalide '{day}' (doit être 01-31)")

        # Vérifier heure (0000-2359)
        hour = int(time[:2])
        minute = int(time[2:])
        if not (0 <= hour <= 23):
            errors.append(f"{filepath}: Heure invalide '{time[:2]}' (doit être 00-23)")
        if not (0 <= minute <= 59):
            errors.append(f"{filepath}: Minute invalide '{time[2:]}' (doit être 00-59)")

        # Vérifier description snake_case (déjà validé par le pattern, mais on peut ajouter des checks)
        if "__" in description:
            errors.append(
                f"{filepath}: Description '{description}' contient '__' (double underscore invalide)"
            )

    return errors


def _diagnose_filename_issue(filename: str, filepath: Path) -> str:
    """Diagnostique le problème spécifique du nom de fichier."""
    # Vérifier si c'est un ancien format Alembic (hash_description.py)
    if re.match(r"^[a-f0-9]+_", filename):
        return (
            f"{filepath}: Format Alembic avec hash détecté. "
            f"Utilisez le format IPPER: YYYY_MM_DD_HHMM_{{description}} "
            f"(ex: 2025_01_15_0930_create_user_table)"
        )

    # Vérifier format date incomplet
    parts = filename.split("_")
    if len(parts) < 5:
        return (
            f"{filepath}: Format incomplet. Attendu: YYYY_MM_DD_HHMM_{{description}} "
            f"(ex: 2025_01_15_0930_create_user_table)"
        )

    # Vérifier si les 4 premières parties sont des chiffres
    date_parts = parts[:4]
    if not all(part.isdigit() for part in date_parts):
        return (
            f"{filepath}: Format date invalide. Attendu: YYYY_MM_DD_HHMM_{{description}} "
            f"(ex: 2025_01_15_0930_create_user_table)"
        )

    # Vérifier longueur des parties date
    if len(parts[0]) != 4:  # Année
        return f"{filepath}: Année invalide '{parts[0]}' (doit être 4 chiffres, ex: 2025)"
    if len(parts[1]) != 2:  # Mois
        return f"{filepath}: Mois invalide '{parts[1]}' (doit être 2 chiffres, ex: 01)"
    if len(parts[2]) != 2:  # Jour
        return f"{filepath}: Jour invalide '{parts[2]}' (doit être 2 chiffres, ex: 15)"
    if len(parts[3]) != 4:  # HHMM
        return f"{filepath}: Heure invalide '{parts[3]}' (doit être 4 chiffres, ex: 0930)"

    # Vérifier description snake_case
    description = "_".join(parts[4:])
    if not re.match(r"^[a-z][a-z0-9_]*$", description):
        return (
            f"{filepath}: Description '{description}' invalide. "
            f"Doit être snake_case (ex: create_user_table, add_column_to_batiment)"
        )

    # Cas générique
    return (
        f"{filepath}: Format invalide. Attendu: YYYY_MM_DD_HHMM_{{description}} "
        f"(ex: 2025_01_15_0930_create_user_table)"
    )


def main() -> int:
    """
    Point d'entrée principal.

    Returns:
        0 si succès, 1 si violations
    """
    # Fichiers à vérifier (depuis args ou stdin git)
    if len(sys.argv) > 1:
        # Collecter les fichiers depuis les arguments
        files = []
        for arg in sys.argv[1:]:
            path = Path(arg)
            if path.is_file() and path.suffix == ".py":
                files.append(path)
            elif path.is_dir():
                # Récursivement trouver tous les .py dans le répertoire
                files.extend(path.rglob("*.py"))
    else:
        # Lire depuis stdin (prek passe les fichiers staged)
        import subprocess  # nosec B404 # Git hook context: subprocess needed for git commands

        result = subprocess.run(  # nosec B603, B607 # Git hook: calling trusted git command with hardcoded args
            ["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"],
            capture_output=True,
            text=True,
        )
        files = [
            Path(f)
            for f in result.stdout.strip().split("\n")
            if f.endswith(".py") and Path(f).exists()
        ]

    if not files:
        print("✅ Aucun fichier Python à vérifier")
        return 0

    # Filtrer: ne garder que les fichiers migrations
    files_to_check = [
        f
        for f in files
        if "migrations" in f.parts and "versions" in f.parts and not f.name.startswith("_")
    ]

    if not files_to_check:
        print("✅ Aucun fichier de migration à vérifier")
        return 0

    # Vérifier chaque fichier
    all_errors = []
    for filepath in files_to_check:
        errors = check_migration_filename(filepath)
        all_errors.extend(errors)

    # Vérifier le mode warn-only
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    # Afficher résultats
    if all_errors:
        if warn_only:
            print("⚠️  WARNINGS - Violations des conventions Migration Naming IPPER:\n")
        else:
            print("❌ Violations des conventions Migration Naming IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md - Migrations Alembic")
        print(f"\n💡 Format attendu: YYYY_MM_DD_HHMM_{{description}}.py")
        print(f"   Exemple: 2025_01_15_0930_create_user_table.py")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions Migration Naming IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
