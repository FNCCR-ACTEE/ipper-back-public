#!/usr/bin/env python3
"""
IPPER Schema Conventions Checker

Vérifie les conventions de nommage des schemas Pydantic selon GUIDELINES.md § 5.

Conventions Schemas Pydantic IPPER:
+----------------+--------------------------------+---------------------------------------------+----------------+
| Suffixe        | Usage                          | Champs typiques                             | response_model |
+================+================================+=============================================+================+
| Base           | Champs communs partagés        | Attributs de base réutilisables             | ❌             |
| Create         | Payload création (POST)        | Sans id, sans timestamps                    | ❌             |
| Replace        | Update complet (PUT)           | Tous champs requis sauf id                  | ❌             |
| Update         | Update partiel (PATCH)         | Tous champs optionnels                      | ❌             |
| Request        | Payload action non-CRUD        | Opération métier spécifique                 | ❌             |
| Response       | Réponse API (publique), 1 id   | Avec id, timestamps, sans secrets           | ✅             |
| ListResponse   | Réponse API (publique), n id   | Avec id, timestamps, sans secrets           | ✅             |
| ListParams     | Paramètres de liste/filtrage   | Filtres, pagination, tri                    | ❌             |
+----------------+--------------------------------+---------------------------------------------+----------------+

Usage:
    python scripts/hooks/check_schema_conventions.py [files...]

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


class SchemaConventionsChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions de schemas Pydantic."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []

        # Suffixes valides pour les schemas
        self.valid_suffixes = {
            "Base",
            "Create",
            "Replace",
            "Update",
            "Request",
            "Response",
            "ListResponse",
            "ListParams",
            "Params",  # Alias pour ListParams
            "Schema",  # Suffixe générique accepté
            "Simple",  # Version simplifiée d'un schema
            "Summary",  # Résumé/agrégation
        }

        # Noms complets acceptés (types spéciaux, GeoJSON, etc.)
        self.full_name_exceptions = {
            "Point",  # GeoJSON Point
            "MultiPolygon",  # GeoJSON MultiPolygon
            "LineString",  # GeoJSON LineString
            "Polygon",  # GeoJSON Polygon
            "RoleChoice",  # Choice/option type
            "OrganismePublicWithRole",  # Nom composé acceptable
        }

        # Patterns acceptés (ex: *Batch pour opérations batch)
        self.pattern_exceptions = [
            r".*Batch$",  # Opérations batch
            r".*Choice$",  # Types de choix
        ]

        # Exceptions: classes qui ne sont pas des schemas Pydantic
        self.schema_exceptions = {
            "APIModel",  # Classe de base
            "BaseModel",  # Classe de base Pydantic
            "Meta",  # Classe interne
            "Config",  # Classe config Pydantic v1
        }

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Vérifie les noms de classes Pydantic."""
        class_name = node.name

        # Skip exceptions (Meta, Config, etc.)
        if class_name in self.schema_exceptions:
            self.generic_visit(node)
            return

        # Vérifier si c'est un schema Pydantic (hérite de APIModel, BaseModel, etc.)
        is_pydantic_schema = self._is_pydantic_schema(node)

        if is_pydantic_schema:
            self._check_schema_naming(class_name, node.lineno)
            self._check_no_custom_alias(node)

        self.generic_visit(node)

    def _is_pydantic_schema(self, node: ast.ClassDef) -> bool:
        """Vérifie si la classe est un schema Pydantic."""
        # Heuristique: hérite de APIModel, BaseModel, ou a un nom se terminant par un suffixe connu
        if not node.bases:
            return False

        for base in node.bases:
            # Chercher APIModel ou BaseModel
            if isinstance(base, ast.Name):
                if base.id in ("APIModel", "BaseModel"):
                    return True

        # Si le nom se termine par un suffixe connu, c'est probablement un schema
        for suffix in self.valid_suffixes:
            if node.name.endswith(suffix):
                return True

        return False

    def _check_schema_naming(self, class_name: str, lineno: int) -> None:
        """Vérifie la convention de nommage d'un schema."""
        # 1. Doit être PascalCase
        if not re.match(r"^[A-Z][a-zA-Z0-9]*$", class_name):
            self.errors.append(
                (
                    lineno,
                    f"Schema '{class_name}' : doit être PascalCase (ex: {self._to_pascal_case(class_name)})",
                )
            )

        # 2. Check exceptions complètes (nom exact)
        if class_name in self.full_name_exceptions:
            return  # Nom complet accepté

        # 3. Check pattern exceptions (regex)
        for pattern in self.pattern_exceptions:
            if re.match(pattern, class_name):
                return  # Pattern accepté

        # 4. Doit se terminer par un suffixe valide
        has_valid_suffix = any(class_name.endswith(suffix) for suffix in self.valid_suffixes)

        if not has_valid_suffix:
            # Proposer un suffixe approprié
            suggestion = self._suggest_suffix(class_name)
            self.errors.append(
                (
                    lineno,
                    f"Schema '{class_name}' : doit se terminer par un suffixe valide "
                    f"({', '.join(sorted(self.valid_suffixes))}). Suggestion: {class_name}{suggestion}",
                )
            )

    def _check_no_custom_alias(self, node: ast.ClassDef) -> None:
        """Interdit les alias custom dans les Field() des schemas.

        Les alias custom (alias="opId", alias="site.id") cassent la cohérence
        entre authorize() et les query params FastAPI. On laisse
        alias_generator=to_camel gérer la convention API camelCase.
        """
        for item in ast.walk(node):
            if isinstance(item, ast.Call):
                # Chercher Field(..., alias=...)
                func_name = ""
                if isinstance(item.func, ast.Name):
                    func_name = item.func.id
                elif isinstance(item.func, ast.Attribute):
                    func_name = item.func.attr

                if func_name == "Field":
                    for keyword in item.keywords:
                        if keyword.arg == "alias":
                            self.errors.append(
                                (
                                    item.lineno,
                                    f"Schema '{node.name}' : alias custom interdit dans Field(). "
                                    f"Utiliser alias_generator=to_camel (hérité de APIModel) "
                                    f"pour la convention camelCase",
                                )
                            )

    def _to_pascal_case(self, name: str) -> str:
        """Convertit un nom en PascalCase."""
        # Simplification: met la première lettre en majuscule
        return name[0].upper() + name[1:] if name else name

    def _suggest_suffix(self, class_name: str) -> str:
        """Suggère un suffixe approprié basé sur le nom de la classe."""
        name_lower = class_name.lower()

        # Heuristiques simples
        if "create" in name_lower:
            return "Create"
        elif "update" in name_lower:
            return "Update"
        elif "response" in name_lower or "result" in name_lower:
            return "Response"
        elif "params" in name_lower or "filter" in name_lower:
            return "Params"
        elif "request" in name_lower:
            return "Request"
        else:
            return "Base"


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions schema d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # Vérifier uniquement les fichiers de schemas
    # app/schemas/*.py
    if not ("schemas" in filepath.parts):
        return []  # Skip non-schema files

    # Skip __init__.py et base.py
    if filepath.name in ("__init__.py", "base.py"):
        return []

    # Parser le fichier
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = SchemaConventionsChecker(str(filepath))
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
        print("✅ Aucun fichier de schema à vérifier")
        return 0

    # Filtrer: ne garder que les schemas
    files_to_check = [
        f for f in files
        if "schemas" in f.parts and f.name not in ("__init__.py", "base.py")
    ]

    if not files_to_check:
        print("✅ Aucun fichier de schema Pydantic à vérifier")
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
            print("⚠️  WARNINGS - Violations des conventions Schemas IPPER:\n")
        else:
            print("❌ Violations des conventions Schemas IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 5. Schemas Pydantic")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions Schemas IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
