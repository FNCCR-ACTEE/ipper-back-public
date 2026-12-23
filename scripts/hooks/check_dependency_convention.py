#!/usr/bin/env python3
"""
IPPER Dependency Conventions Checker

Vérifie les conventions de nommage des Dependencies FastAPI selon GUIDELINES.md § 8.

Conventions Dependencies FastAPI IPPER:
+------------------------+-------------------------+--------------------------------------------------+----------------------------------------------+
| Type                   | Pattern                 | Exemple                                          | Usage                                        |
+========================+=========================+==================================================+==============================================+
| Récupération DB        | get_{entity}            | get_db(), get_http_client()                      | Session DB, connection pool, resources       |
| Auth utilisateur       | current_{role}          | current_user(), current_admin()                  | User authentifié avec rôle                   |
| Vérification rôle      | is_{role}               | is_super_admin(), is_moderator()                 | Vérifie permission, retourne User ou raise   |
| Validation existence   | check_{entity}[_exists] | check_user(), check_site_exists()                | Retourne entité ou HTTPException 404         |
| Vérification accès     | check_{access}          | check_op_access(), check_write_permission()      | Vérifie accès métier, retourne result/raise  |
+------------------------+-------------------------+--------------------------------------------------+----------------------------------------------+

Note: Le pattern check_ unifie deux usages (validation existence + vérification accès).

Usage:
    python scripts/hooks/check_dependency_convention.py [files...]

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


class DependencyConventionsChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions des Dependencies FastAPI."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []

        # Patterns de nommage acceptés pour les dependencies
        self.dependency_patterns = {
            "get": r"^get_[a-z][a-z0-9_]*$",  # get_{entity} (DB, connection pool, resources)
            "current": r"^current_[a-z][a-z0-9_]*$",  # current_{role} (auth)
            "is": r"^is_[a-z][a-z0-9_]*$",  # is_{role} (role verification)
            "check": r"^check_[a-z][a-z0-9_]*$",  # check_{entity/access} (validation existence + access verification)
        }

        # Préfixes acceptés pour les dependencies
        self.accepted_prefixes = ["get_", "current_", "is_", "check_"]

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Vérifie les noms de fonctions de dependency."""
        func_name = node.name

        # Skip fonctions spéciales et privées
        if func_name.startswith("_"):
            self.generic_visit(node)
            return

        # Vérifier si c'est une dependency FastAPI
        # Heuristique : fonction avec des annotations de paramètres utilisant Depends()
        # Pour l'instant, on vérifie juste le naming des fonctions publiques

        # 1. Vérifier snake_case
        if not re.match(r"^[a-z][a-z0-9_]*$", func_name):
            self.errors.append(
                (
                    node.lineno,
                    f"Fonction dependency '{func_name}' : doit être snake_case",
                )
            )

        # 2. Vérifier les patterns selon le préfixe
        self._check_dependency_pattern(func_name, node.lineno)

        self.generic_visit(node)

    def _check_dependency_pattern(self, func_name: str, lineno: int) -> None:
        """Vérifie que la dependency suit un pattern accepté."""
        # Vérifier si la fonction commence par un préfixe accepté
        has_valid_prefix = any(func_name.startswith(prefix) for prefix in self.accepted_prefixes)

        if not has_valid_prefix:
            # La fonction ne suit aucun pattern de dependency connu
            # Note : on ne génère pas d'erreur car il peut y avoir des fonctions utilitaires
            # dans le fichier dependencies qui ne sont pas des dependencies elles-mêmes
            return

        # Vérifier le pattern selon le préfixe
        if func_name.startswith("get_"):
            if not re.match(self.dependency_patterns["get"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Dependency get '{func_name}' : doit suivre le pattern get_{{entity}} (ex: get_db)",
                    )
                )
            # get_ peut être singulier (get_db) ou pluriel selon le contexte
            # On ne force pas le singulier/pluriel pour get_

        elif func_name.startswith("current_"):
            if not re.match(self.dependency_patterns["current"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Dependency auth '{func_name}' : doit suivre le pattern current_{{role}} (ex: current_user, current_admin)",
                    )
                )
            # Vérifier singulier (user, admin, pas users, admins)
            role_part = func_name.replace("current_", "")
            self._check_singular(role_part, func_name, "current_", lineno)

        elif func_name.startswith("is_"):
            if not re.match(self.dependency_patterns["is"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Dependency role verification '{func_name}' : doit suivre le pattern is_{{role}} (ex: is_super_admin, is_moderator)",
                    )
                )
            # Vérifier singulier (role, pas roles)
            role_part = func_name.replace("is_", "")
            self._check_singular(role_part, func_name, "is_", lineno)

        elif func_name.startswith("check_"):
            if not re.match(self.dependency_patterns["check"], func_name):
                self.errors.append(
                    (
                        lineno,
                        f"Dependency access verification '{func_name}' : doit suivre le pattern check_{{access}} (ex: check_op_access, check_write_permission)",
                    )
                )
            # check_ peut être singulier ou pluriel selon le contexte (access, permissions, etc.)
            # On ne force pas le singulier/pluriel pour check_

    def _check_singular(self, entity_part: str, func_name: str, prefix: str, lineno: int) -> None:
        """Vérifie que l'entité est au singulier."""
        # Heuristique : si finit par 's' après une voyelle, c'est probablement un pluriel
        if entity_part.endswith("s") and len(entity_part) > 2:
            if entity_part[-2] in "aeiouy":
                suggestion = func_name.rstrip("s")
                self.errors.append(
                    (
                        lineno,
                        f"Dependency {prefix.rstrip('_')} '{func_name}' : l'entité/rôle doit être au singulier (ex: {suggestion})",
                    )
                )


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions Dependency d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # Vérifier uniquement les fichiers du dossier dependencies
    # app/controllers/dependencies/*.py ou app/dependencies/*.py
    if "dependencies" not in filepath.parts:
        return []  # Skip non-dependency files

    # Skip __init__.py
    if filepath.name == "__init__.py":
        return []

    # Parser le fichier
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = DependencyConventionsChecker(str(filepath))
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

    # Filtrer: ne garder que les fichiers dependencies
    files_to_check = [
        f for f in files
        if "dependencies" in f.parts and f.name != "__init__.py"
    ]

    if not files_to_check:
        print("✅ Aucun fichier Dependency à vérifier")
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
            print("⚠️  WARNINGS - Violations des conventions Dependencies IPPER:\n")
        else:
            print("❌ Violations des conventions Dependencies IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 8. Dependencies FastAPI")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions Dependencies IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
