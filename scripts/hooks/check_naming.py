#!/usr/bin/env python3
"""
IPPER Naming Convention Checker

Vérifie les conventions de nommage Python selon GUIDELINES.md
Complète Ruff N8xx pour les cas non couverts.

Conventions de nommage IPPER:
+----------------------+------------------+---------------------------+-------------------------+
| Élément              | Convention       | Exemple                   | Notes                   |
+======================+==================+===========================+=========================+
| Module/Package       | snake_case       | user_service.py, auth/    | Singulier, pas tirets   |
| Classe               | PascalCase       | UserService, SiteResponse | Nom descriptif          |
| Fonction/Méthode     | snake_case       | get_user_by_id()          | Verbe à l'impératif     |
| Variable             | snake_case       | user_count, is_active     | Nom descriptif          |
| Constante            | UPPER_SNAKE_CASE | MAX_RETRIES, API_VERSION  | Valeur immuable         |
| Variable privée      | _snake_case      | _internal_cache           | Usage interne           |
| Variable très privée | __snake_case     | __secret_key              | Name mangling Python    |
+----------------------+------------------+---------------------------+-------------------------+

Usage:
    python scripts/hooks/check-naming.py [files...]

Exit codes:
    0: Tous les checks passent (ou mode warn-only activé)
    1: Violations détectées

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1    Mode warning seulement (ne bloque pas les commits)
                                Utile pendant le nettoyage du projet
                                S'applique à tous les hooks personnalisés IPPER
"""

import ast
import os
import re
import sys
from pathlib import Path
from typing import List, Tuple


class NamingChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions de nommage."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []

    def visit_Module(self, node: ast.Module) -> None:
        """Vérifie les constantes et variables au niveau module."""
        for item in node.body:
            # Variables/constantes module-level
            if isinstance(item, ast.Assign):
                for target in item.targets:
                    if isinstance(target, ast.Name):
                        self._check_module_variable(target.id, target.lineno)

            # Constantes via ast.AnnAssign (x: int = 5)
            elif isinstance(item, ast.AnnAssign):
                if isinstance(item.target, ast.Name):
                    self._check_module_variable(item.target.id, item.lineno)

        self.generic_visit(node)

    def _check_module_variable(self, name: str, lineno: int) -> None:
        """Vérifie qu'une variable module est soit snake_case soit UPPER_SNAKE_CASE."""
        # Skip imports, dunders, private starting with _
        if name.startswith("_"):
            return

        # Constantes doivent être UPPER_SNAKE_CASE
        # Heuristique : si valeur immutable (str, int, bool, tuple) et pas de minuscule
        # Sinon, snake_case

        # Check si c'est UPPER_SNAKE_CASE (constante)
        if re.match(r"^[A-Z][A-Z0-9_]*$", name):
            return  # OK, c'est une constante

        # Check si c'est snake_case (variable module)
        if re.match(r"^[a-z][a-z0-9_]*$", name):
            return  # OK, variable module

        # Check si c'est PascalCase (type alias - convention PEP 484)
        if re.match(r"^[A-Z][a-zA-Z0-9]*$", name):
            return  # OK, probablement un type alias

        # Sinon, violation
        if re.search(r"[A-Z]", name):
            self.errors.append(
                (
                    lineno,
                    f"Variable module '{name}' contient des majuscules "
                    f"(devrait être snake_case, UPPER_SNAKE_CASE ou PascalCase pour types)",
                )
            )

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Vérifie les noms de fonctions et variables locales."""
        # Ruff N802 vérifie déjà les noms de fonction
        # On ne vérifie que les variables privées ici

        for item in ast.walk(node):
            if isinstance(item, ast.Assign):
                for target in item.targets:
                    if isinstance(target, ast.Name):
                        self._check_local_variable(target.id, target.lineno)

        self.generic_visit(node)

    def _check_local_variable(self, name: str, lineno: int) -> None:
        """Vérifie les variables locales (privées ou non)."""
        # Variables privées : _variable (OK)
        # Variables très privées : __variable (OK)
        # Variables normales : variable (OK si snake_case)

        # Exception : _ seul est OK (convention Python pour ignorer une valeur)
        if name == "_":
            return

        if name.startswith("__") and not name.endswith("__"):
            # Très privé : doit être __snake_case
            if not re.match(r"^__[a-z][a-z0-9_]*$", name):
                self.errors.append(
                    (
                        lineno,
                        f"Variable très privée '{name}' doit être __snake_case",
                    )
                )
        elif name.startswith("_") and not name.startswith("__"):
            # Privé : doit être _snake_case
            if not re.match(r"^_[a-z][a-z0-9_]*$", name):
                self.errors.append(
                    (lineno, f"Variable privée '{name}' doit être _snake_case")
                )


def check_file_naming(filepath: Path) -> List[str]:
    """
    Vérifie que le nom du fichier suit snake_case.

    Returns:
        Liste des erreurs de nommage de fichier
    """
    errors = []

    # Ignorer __init__.py et fichiers spéciaux
    if filepath.name.startswith("__"):
        return errors

    # Ignorer tests (test_*.py est OK)
    if filepath.name.startswith("test_"):
        return errors

    filename = filepath.stem  # Sans extension

    # Doit être snake_case (lowercase avec underscores)
    if not re.match(r"^[a-z][a-z0-9_]*$", filename):
        errors.append(
            f"Fichier '{filepath.name}' : nom doit être snake_case "
            f"(trouvé des majuscules ou caractères invalides)"
        )

    # Vérifier singulier (heuristique simple)
    # Exceptions : SEULEMENT les noms standards Python/projet
    exceptions = {
        "settings",    # Configuration (toujours pluriel)
        "constants",   # Constantes (toujours pluriel)
        "utils",       # Utilities (toujours pluriel)
        "migrations",  # Migrations Alembic (toujours pluriel)
        "fixtures",    # Test fixtures (toujours pluriel)
        "tests",       # Tests (toujours pluriel)
        "conftest",    # pytest configuration
    }

    # Exceptions pour fichiers se terminant par certains suffixes
    # SEULEMENT les patterns vraiment standard
    suffix_exceptions = [
        # Plus d'exceptions ici - les suffixes redondants sont gérés par la règle ci-dessous
    ]

    # Check si le fichier se termine par un suffixe exceptionnel
    has_suffix_exception = any(filename.endswith(suffix) for suffix in suffix_exceptions)

    # Vérifier d'abord les suffixes redondants selon le répertoire
    # Le path doit suffire à identifier la nature du fichier
    redundant_suffixes = {
        "services": ["_service", "_services"],
        "models": ["_model", "_models"],
        "schemas": ["_schema", "_schemas"],
        "utils": ["_util", "_utils"],
    }

    has_redundant_suffix = False
    for directory, suffixes in redundant_suffixes.items():
        if directory in filepath.parts:
            for suffix in suffixes:
                if filename.endswith(suffix):
                    errors.append(
                        f"Fichier '{filepath.name}' : ne doit PAS être suffixé par '{suffix}' "
                        f"dans le répertoire {directory} (ex: {filename[:-len(suffix)]}.py)"
                    )
                    has_redundant_suffix = True
                    break

    # Vérifier le pluriel SEULEMENT si pas de suffixe redondant détecté
    # (pour éviter la double détection)
    # Suffixes déjà au singulier bien qu'ils se terminent par un 's'
    singular_suffixes = (
        "_acces",   # French: "accès" is already singular
        "_enedis",  # "Enedis" is a proper noun (ENEDIS = fournisseur)
    )

    if not has_redundant_suffix and filename not in exceptions and not has_suffix_exception and not filename.endswith(singular_suffixes) and filename.endswith("s") and len(filename) > 2:
        # Possible pluriel (user_services.py → devrait être user_service.py)
        # Exceptions : SEULEMENT les faux positifs présents dans le code
        plural_exceptions = {
            "pdl_class", # Le 's' vient de 'class', pas d'un pluriel
            "hpe_status",
            "demande_acces_status",             # "status" is Latin singular ending in 's'
            "mandate_status",                   # "status" is Latin singular ending in 's'
            "enedis",                           # "Enedis" is a proper noun (ENEDIS = fournisseur)
            "admin_task_run_status",
            "declaration_op_enfant_status",     # "status" is Latin singular ending in 's'
            "worker_job_status",                # "status" is Latin singular ending in 's'
            "demande_creation_op_status",       # "status" is Latin singular ending in 's'
            "declaration_op_enfant_verification_status",  # "status" is Latin singular ending in 's'
            "mcp_key_status",                   # "status" is Latin singular ending in 's'
            "mcp_call_status",                  # "status" is Latin singular ending in 's'
            "mcp_authorization_status",         # "status" is Latin singular ending in 's'
        }

        # Permettre les pluriels dans les noms composés (ex: load_users, import_sites)
        # où seul le dernier mot est au pluriel (verbe_nom_pluriel)
        # Pattern: commence par un verbe d'action + underscore + reste
        action_verbs = {
            "load", "import", "export", "create", "update", "delete", "get", "set",
            "fetch", "save", "init", "seed", "migrate", "sync", "build", "generate"
        }

        # Si le fichier est dans fixtures/ ou scripts/, permettre les pluriels dans les noms composés
        is_in_fixtures_or_scripts = any(part in ("fixtures", "scripts") for part in filepath.parts)

        # Vérifier si c'est un nom composé avec verbe d'action
        parts = filename.split("_")
        is_compound_with_action = len(parts) >= 2 and parts[0] in action_verbs

        if filename not in plural_exceptions and not (is_in_fixtures_or_scripts and is_compound_with_action):
            errors.append(
                f"Fichier '{filepath.name}' : devrait probablement être singulier "
                f"(ex: {filename[:-1]}.py)"
            )

    return errors


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions de nommage d'un fichier Python.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    # 1. Vérifier le nom du fichier
    file_errors = check_file_naming(filepath)
    all_errors.extend([f"{filepath}: {err}" for err in file_errors])

    # 2. Vérifier le contenu AST
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        checker = NamingChecker(str(filepath))
        checker.visit(tree)

        for lineno, msg in checker.errors:
            all_errors.append(f"{filepath}:{lineno}: {msg}")

    except SyntaxError as e:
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
        # Collecter les fichiers depuis les arguments (fichiers ou répertoires)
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

    # Filtres : ignorer certains répertoires et fichiers
    excluded_patterns = [
        ".venv",
        "alembic",
        "tests/data",
    ]

    # Ignorer les migrations Alembic (format: migrations/versions/*.py)
    excluded_patterns.append("migrations/versions")
    excluded_patterns.append("db/migrations/versions")

    files_to_check = []
    for f in files:
        # Check si le chemin contient un pattern exclu
        path_str = str(f)
        if any(pattern in path_str for pattern in excluded_patterns):
            continue
        files_to_check.append(f)

    if not files_to_check:
        print("✅ Tous les fichiers sont exclus")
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
            print("⚠️  WARNINGS - Violations des conventions de nommage IPPER:\n")
        else:
            print("❌ Violations des conventions de nommage IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}")
        print(f"📖 Voir GUIDELINES.md § 2. Conventions de Nommage Python")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions de nommage IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
