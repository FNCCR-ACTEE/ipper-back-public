#!/usr/bin/env python3
"""
IPPER Enum Conventions Checker

Vérifie les conventions des Enums et Constantes selon GUIDELINES.md § 6.

Conventions Enums et Constantes IPPER:
+---------------------+--------------------+---------------------------------+------------------------+
| Élément             | Convention         | Exemple                         | Notes                  |
+=====================+====================+=================================+========================+
| Enum classe         | PascalCase         | UserRole, EnergyType            | Nom descriptif         |
| Enum membre         | snake_case ⚠️      | admin, moderator, pending       | Pas UPPER_SNAKE_CASE   |
| Enum valeur         | Identique au nom   | admin = "admin"                 | Pattern name == value  |
| Enum base class     | (str, Enum)        | class UserRole(str, Enum):      | Sérialisation JSON     |
| Constante globale   | UPPER_SNAKE_CASE   | MAX_PAGE_SIZE = 100             | Valeur immuable        |
| Classe constantes   | PascalCase         | class ErrorCode:                | Groupement logique     |
+---------------------+--------------------+---------------------------------+------------------------+

Usage:
    python scripts/hooks/check_enum_convention.py [files...]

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


class EnumConventionsChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions des Enums et Constantes."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []
        self.in_enum_class = False
        self.current_enum_name = None

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Vérifie les noms de classes Enum et classes de constantes."""
        class_name = node.name

        # 1. Vérifier si c'est une Enum (hérite de Enum)
        is_enum = self._is_enum_class(node)

        if is_enum:
            # Vérifier PascalCase pour Enum
            if not re.match(r"^[A-Z][a-zA-Z0-9]*$", class_name):
                self.errors.append(
                    (
                        node.lineno,
                        f"Enum classe '{class_name}' : doit être PascalCase (ex: {self._to_pascal_case(class_name)})",
                    )
                )

            # Vérifier l'héritage (str, Enum) pour sérialisation JSON
            if not self._has_str_enum_inheritance(node):
                self.errors.append(
                    (
                        node.lineno,
                        f"Enum classe '{class_name}' : doit hériter de (str, Enum) pour la sérialisation JSON",
                    )
                )

            # Marquer qu'on entre dans une Enum pour vérifier les membres
            self.in_enum_class = True
            self.current_enum_name = class_name
            self.generic_visit(node)
            self.in_enum_class = False
            self.current_enum_name = None
        else:
            # 2. Vérifier si c'est une classe de constantes (pas d'héritage, uniquement des constantes)
            is_constants_class = self._is_constants_class(node)

            if is_constants_class:
                # Vérifier PascalCase pour classe de constantes
                if not re.match(r"^[A-Z][a-zA-Z0-9]*$", class_name):
                    self.errors.append(
                        (
                            node.lineno,
                            f"Classe constantes '{class_name}' : doit être PascalCase (ex: {self._to_pascal_case(class_name)})",
                        )
                    )

            self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        """Vérifie les constantes globales et membres d'Enum."""
        for target in node.targets:
            if isinstance(target, ast.Name):
                var_name = target.id

                if self.in_enum_class:
                    # On est dans une Enum : vérifier les membres
                    self._check_enum_member(var_name, node.value, node.lineno)
                else:
                    # On est au niveau module : vérifier les constantes globales
                    # Heuristique : si c'est une assignation simple de valeur constante
                    if self._is_constant_assignment(node.value):
                        self._check_global_constant(var_name, node.lineno)

        self.generic_visit(node)

    def _is_enum_class(self, node: ast.ClassDef) -> bool:
        """Vérifie si la classe hérite de Enum."""
        for base in node.bases:
            # Chercher Enum, StrEnum, IntEnum, etc.
            if isinstance(base, ast.Name):
                if base.id in ("Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"):
                    return True
            # Tuple (str, Enum)
            elif isinstance(base, ast.Tuple):
                for elt in base.elts:
                    if isinstance(elt, ast.Name) and elt.id == "Enum":
                        return True
            # Module attribute: enum.Enum, enum.StrEnum
            elif isinstance(base, ast.Attribute):
                if base.attr in ("Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"):
                    return True

        return False

    def _has_str_enum_inheritance(self, node: ast.ClassDef) -> bool:
        """Vérifie si l'Enum hérite de (str, Enum) ou StrEnum."""
        has_str = False
        has_enum = False

        for base in node.bases:
            # StrEnum ou enum.StrEnum (équivalent à str, Enum)
            if isinstance(base, ast.Name):
                if base.id == "StrEnum":
                    return True
                if base.id == "str":
                    has_str = True
                if base.id in ("Enum", "IntEnum", "Flag", "IntFlag"):
                    has_enum = True
            elif isinstance(base, ast.Attribute):
                if base.attr == "StrEnum":
                    return True
                if base.attr in ("Enum", "IntEnum", "Flag", "IntFlag"):
                    has_enum = True
            # Tuple (str, Enum) - syntax rare but valid: class A((str, Enum))
            elif isinstance(base, ast.Tuple):
                # Vérifier qu'on a str et Enum dans le tuple
                tuple_has_str = any(isinstance(elt, ast.Name) and elt.id == "str" for elt in base.elts)
                tuple_has_enum = any(isinstance(elt, ast.Name) and elt.id == "Enum" for elt in base.elts)
                if tuple_has_str and tuple_has_enum:
                    return True

        # Vérifier si on a trouvé à la fois str et Enum parmi les bases
        return has_str and has_enum

    def _is_constants_class(self, node: ast.ClassDef) -> bool:
        """Vérifie si c'est une classe de constantes (pas d'héritage, uniquement des constantes)."""
        # Heuristique : pas d'héritage et contient uniquement des assignations de constantes
        if node.bases:
            return False  # A un héritage, pas une classe de constantes pure

        # Vérifier qu'elle contient au moins une constante
        for item in node.body:
            if isinstance(item, ast.Assign):
                # Au moins une assignation
                for target in item.targets:
                    if isinstance(target, ast.Name):
                        # Vérifier que c'est UPPER_SNAKE_CASE
                        if re.match(r"^[A-Z][A-Z0-9_]*$", target.id):
                            return True

        return False

    def _is_constant_assignment(self, value: ast.expr) -> bool:
        """Vérifie si la valeur est une constante (pas un appel de fonction, etc.)."""
        # Accepter : Constant, List, Dict, Tuple
        return isinstance(value, (ast.Constant, ast.List, ast.Dict, ast.Tuple))

    def _check_enum_member(self, member_name: str, value: ast.expr, lineno: int) -> None:
        """Vérifie les conventions d'un membre d'Enum."""
        # Skip membres spéciaux Python
        if member_name.startswith("_"):
            return

        # 1. Doit être snake_case (pas UPPER_SNAKE_CASE)
        if not re.match(r"^[a-z][a-z0-9_]*$", member_name):
            # Vérifier si c'est UPPER_SNAKE_CASE (erreur courante)
            if re.match(r"^[A-Z][A-Z0-9_]*$", member_name):
                suggestion = member_name.lower()
                self.errors.append(
                    (
                        lineno,
                        f"Enum membre '{member_name}' : doit être snake_case, pas UPPER_SNAKE_CASE (ex: {suggestion})",
                    )
                )
            else:
                self.errors.append(
                    (
                        lineno,
                        f"Enum membre '{member_name}' : doit être snake_case (ex: {self._to_snake_case(member_name)})",
                    )
                )

        # 2. Valeur doit être identique au nom (pattern name == value)
        if isinstance(value, ast.Constant):
            if value.value != member_name:
                self.errors.append(
                    (
                        lineno,
                        f"Enum membre '{member_name}' : valeur doit être identique au nom ('{member_name}' = \"{member_name}\")",
                    )
                )

    def _check_global_constant(self, const_name: str, lineno: int) -> None:
        """Vérifie les conventions d'une constante globale."""
        # Skip constantes spéciales Python
        if const_name.startswith("_"):
            return

        # Doit être UPPER_SNAKE_CASE
        if not re.match(r"^[A-Z][A-Z0-9_]*$", const_name):
            suggestion = self._to_upper_snake_case(const_name)
            self.errors.append(
                (
                    lineno,
                    f"Constante globale '{const_name}' : doit être UPPER_SNAKE_CASE (ex: {suggestion})",
                )
            )

    def _to_pascal_case(self, name: str) -> str:
        """Convertit un nom en PascalCase."""
        # Simplification: met la première lettre en majuscule
        return name[0].upper() + name[1:] if name else name

    def _to_snake_case(self, name: str) -> str:
        """Convertit un nom en snake_case."""
        # Simplification: met tout en minuscule
        return name.lower()

    def _to_upper_snake_case(self, name: str) -> str:
        """Convertit un nom en UPPER_SNAKE_CASE."""
        # Simplification: met tout en majuscule
        return name.upper()


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions Enum d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # Vérifier uniquement les fichiers du dossier enums
    # app/enums/*.py
    if "enums" not in filepath.parts:
        return []  # Skip non-enum files

    # Skip __init__.py
    if filepath.name == "__init__.py":
        return []

    # Parser le fichier
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = EnumConventionsChecker(str(filepath))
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

    # Filtrer: ne garder que les fichiers enums
    files_to_check = [
        f for f in files
        if "enums" in f.parts and f.name != "__init__.py"
    ]

    if not files_to_check:
        print("✅ Aucun fichier Enum à vérifier")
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
            print("⚠️  WARNINGS - Violations des conventions Enums IPPER:\n")
        else:
            print("❌ Violations des conventions Enums IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 6. Enums et Constantes")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions Enums IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
