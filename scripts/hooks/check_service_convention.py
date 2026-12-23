#!/usr/bin/env python3
"""
IPPER Service Conventions Checker

Vérifie les conventions de nommage des Services selon GUIDELINES.md § 8.

Conventions Services IPPER:
+-----------------------+---------------------------+------------------------+------------------------------+
| Élément               | Convention                | Exemple                | Notes                        |
+=======================+===========================+========================+==============================+
| Fichier service       | {entity}.py               | user.py                | Singulier                    |
| Récupérer un          | get_{entity}_by_{field}   | get_user_by_id()       | Singulier, critère explicite |
| Récupérer plusieurs   | get_{entities}            | get_users()            | Pluriel                      |
| Créer                 | create_{entity}           | create_user()          | Singulier                    |
| Mettre à jour         | update_{entity}           | update_user()          | Singulier                    |
| Supprimer             | delete_{entity}           | delete_user()          | Singulier                    |
| Vérifier              | check_{condition}         | check_email_exists()   | Retourne boolean             |
| Valider               | validate_{entity}         | validate_user_data()   | Raise exception si invalide  |
+-----------------------+---------------------------+------------------------+------------------------------+

Usage:
    python scripts/hooks/check_service_convention.py [files...]

Exit codes:
    0: Tous les checks passent (ou mode warn-only activé)
    1: Violations détectées

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Mode warning seulement (ne bloque pas les commits)
                                   Utile pendant le nettoyage du projet
                                   S'applique à tous les hooks personnalisés IPPER
"""

import ast
import os
import re
import sys
from pathlib import Path
from typing import List, Tuple


class ServiceConventionsChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions des Services."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []

        # Patterns de nommage acceptés pour les fonctions
        self.function_patterns = {
            "get_one": r"^get_[a-z][a-z0-9_]*_by_[a-z][a-z0-9_]+$",  # get_{entity}_by_{field}
            "get_many": r"^get_[a-z][a-z0-9_]*s$",  # get_{entities} (pluriel)
            "create": r"^create_[a-z][a-z0-9_]*$",  # create_{entity}
            "update": r"^update_[a-z][a-z0-9_]*$",  # update_{entity}
            "delete": r"^delete_[a-z][a-z0-9_]*$",  # delete_{entity}
            "check": r"^check_[a-z][a-z0-9_]*$",  # check_{condition}
            "validate": r"^validate_[a-z][a-z0-9_]*$",  # validate_{entity}
        }

        # Préfixes obligatoires pour certaines opérations
        self.crud_prefixes = ["get_", "create_", "update_", "delete_"]
        self.validation_prefixes = ["check_", "validate_"]

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Vérifie les noms de fonctions de service."""
        func_name = node.name

        # Skip fonctions spéciales et privées
        if func_name.startswith("_"):
            self.generic_visit(node)
            return

        # Vérifier si c'est une fonction de service (pas de décorateur @router, pas async def dans controllers)
        # Heuristique : les fonctions de service sont des fonctions normales ou async
        # Pour l'instant, on vérifie juste le naming

        # 1. Vérifier snake_case
        if not re.match(r"^[a-z][a-z0-9_]*$", func_name):
            self.errors.append(
                (
                    node.lineno,
                    f"Fonction service '{func_name}' : doit être snake_case",
                )
            )

        # 2. Vérifier les patterns selon le préfixe
        self._check_function_pattern(func_name, node.lineno)

        self.generic_visit(node)

    def _check_function_pattern(self, func_name: str, lineno: int) -> None:
        """Vérifie que la fonction suit un pattern de nommage accepté."""
        # Détecter le type d'opération selon le préfixe
        if func_name.startswith("get_"):
            self._check_get_pattern(func_name, lineno)
        elif func_name.startswith("create_"):
            self._check_singular_pattern(func_name, "create_", lineno)
        elif func_name.startswith("update_"):
            self._check_singular_pattern(func_name, "update_", lineno)
        elif func_name.startswith("delete_"):
            self._check_singular_pattern(func_name, "delete_", lineno)
        elif func_name.startswith("check_"):
            # check_ est flexible (check_email_exists, check_permission, etc.)
            if not re.match(self.function_patterns["check"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Fonction check '{func_name}' : doit suivre le pattern check_{{condition}} (ex: check_email_exists)",
                    )
                )
        elif func_name.startswith("validate_"):
            # validate_ doit être suivi d'un nom d'entité
            if not re.match(self.function_patterns["validate"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Fonction validate '{func_name}' : doit suivre le pattern validate_{{entity}} (ex: validate_user_data)",
                    )
                )

    def _check_get_pattern(self, func_name: str, lineno: int) -> None:
        """Vérifie les patterns get_* (singulier avec by_ ou pluriel)."""
        # Deux formes acceptées :
        # 1. get_{entity}_by_{field} - récupérer un seul élément avec critère
        # 2. get_{entities} - récupérer plusieurs éléments (pluriel en 's')

        if "_by_" in func_name:
            # Forme 1: get_{entity}_by_{field}
            if not re.match(self.function_patterns["get_one"], func_name):
                # Vérifier si le problème est le pluriel avant by_
                parts = func_name.split("_by_")
                if len(parts) == 2:
                    entity_part = parts[0].replace("get_", "")
                    if entity_part.endswith("s"):
                        suggestion = func_name.replace(entity_part, entity_part.rstrip("s"))
                        self.errors.append(
                            (
                                lineno,
                                f"Fonction get '{func_name}' : avec critère by_, l'entité doit être au singulier (ex: {suggestion})",
                            )
                        )
                    else:
                        self.errors.append(
                            (
                                lineno,
                                f"Fonction get '{func_name}' : pattern invalide, attendu get_{{entity}}_by_{{field}}",
                            )
                        )
        else:
            # Forme 2: get_{entities} - doit être au pluriel
            entity_part = func_name.replace("get_", "")

            # Vérifier que ça se termine par 's' (pluriel)
            if not entity_part.endswith("s"):
                # Exceptions : certains mots au pluriel ne finissent pas par 's' (rare en français/anglais)
                # Pour l'instant, on suggère d'ajouter 's'
                suggestion = f"{func_name}s"
                self.errors.append(
                    (
                        lineno,
                        f"Fonction get '{func_name}' : sans critère by_, doit retourner plusieurs éléments (pluriel) (ex: {suggestion})",
                    )
                )

    def _check_singular_pattern(self, func_name: str, prefix: str, lineno: int) -> None:
        """Vérifie que l'entité après le préfixe est au singulier."""
        entity_part = func_name.replace(prefix, "")

        # Vérifier que ça NE se termine PAS par 's' (singulier)
        # Heuristique simple : si finit par 's' après une voyelle, c'est probablement un pluriel
        if entity_part.endswith("s") and len(entity_part) > 2:
            # Vérifier si c'est un pluriel évident
            if entity_part[-2] in "aeiouy":  # Voyelle avant le 's'
                suggestion = func_name.rstrip("s")
                self.errors.append(
                    (
                        lineno,
                        f"Fonction {prefix.rstrip('_')} '{func_name}' : l'entité doit être au singulier (ex: {suggestion})",
                    )
                )


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions Service d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # Vérifier uniquement les fichiers du dossier app/services/
    # app/services/*.py (pas tests/services/)
    if "services" not in filepath.parts or "app" not in filepath.parts:
        return []  # Skip non-service files

    # Skip __init__.py
    if filepath.name == "__init__.py":
        return []

    # Vérifier le nom du fichier (devrait être au singulier)
    # Heuristique : si le fichier se termine par 's.py' après une voyelle, c'est probablement un pluriel
    filename_without_ext = filepath.stem  # Nom sans .py

    # Exceptions: suffixes français/latins se terminant par 's' au singulier
    singular_suffixes = (
        "_acces",   # French: "accès" is already singular
        "_enedis",  # "Enedis" is a proper noun (ENEDIS = fournisseur)
    )

    if not filename_without_ext.endswith(singular_suffixes) and filename_without_ext.endswith("s") and len(filename_without_ext) > 2:
        if filename_without_ext[-2] in "aeiouy":
            suggestion = filename_without_ext.rstrip("s") + ".py"
            all_errors.append(
                f"{filepath}:1: Fichier service '{filepath.name}' : devrait être au singulier (ex: {suggestion})"
            )

    # Parser le fichier
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = ServiceConventionsChecker(str(filepath))
        checker.visit(tree)

        for lineno, msg in checker.errors:
            all_errors.append(f"{filepath}:{lineno}: {msg}")

    except SyntaxError:
        # Fichier Python invalide, skip (Ruff le catchera)
        pass
    except Exception as e:
        all_errors.append(f"{filepath}: Erreur parsing: {e}")

    return all_errors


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

    # Filtrer: ne garder que les fichiers app/services/ (pas tests/services/)
    files_to_check = [
        f for f in files
        if "services" in f.parts and "app" in f.parts and f.name != "__init__.py"
    ]

    if not files_to_check:
        print("✅ Aucun fichier Service à vérifier")
        return 0

    # Vérifier chaque fichier
    all_errors = []
    for filepath in files_to_check:
        errors = check_file(filepath)
        all_errors.extend(errors)

    # Vérifier le mode warn-only
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    # Afficher résultats
    if all_errors:
        if warn_only:
            print("⚠️  WARNINGS - Violations des conventions Services IPPER:\n")
        else:
            print("❌ Violations des conventions Services IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 8. Services et Logique Métier")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions Services IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
