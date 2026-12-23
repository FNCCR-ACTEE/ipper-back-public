#!/usr/bin/env python3
"""
IPPER Database Naming Convention Checker

Vérifie les conventions de nommage des modèles SQLAlchemy selon GUIDELINES.md § 3.

Conventions de nommage IPPER (Base de Données):
+-------------------+------------------------------+-----------------------------+------------------------------------------+
| Élément           | Convention                   | Exemple                     | Notes                                    |
+===================+==============================+=============================+==========================================+
| Table             | snake_case, singulier        | batiment, site_inventaire   | Préfixer si réservé (Exception: users)   |
| Colonne           | snake_case                   | first_name, surface_utile   | Descriptif et explicite                  |
| Foreign Key       | {table}_id                   | site_id, batiment_id        | Référence explicite à la table parent    |
| Boolean           | is_, has_, est_, a_          | is_active, has_mandat       | Préfixe obligatoire (franglais OK)       |
|                   |                              | est_verifie, a_mandat       |                                          |
| Datetime          | Suffixe _at                  | created_at, updated_at      | Horodatage (date + heure)                |
| Date              | Suffixe _date ou préfixe date_| birth_date, date_debut     | Date uniquement (sans heure)             |
| Contrainte PK     | {table}_pkey                 | batiment_pkey               | Naming convention Alembic/custom         |
| Contrainte FK     | {table}_{col}_fkey           | batiment_site_id_fkey       | Naming convention Alembic/custom         |
| Contrainte UQ     | {table}_{col}_key            | app_user_email_key          | Naming convention Alembic/custom         |
| Index             | ix_{col}                     | ix_batiment_nom             | Naming convention Alembic/custom         |
| Check             | ck_{table}_{constraint_name} | ck_batiment_surface_positive| Naming convention Alembic/custom         |
| Enum              | String(N) + enum Python      | type_op = Column(String(50))| Jamais de type ENUM PostgreSQL (§ 6)     |
+-------------------+------------------------------+-----------------------------+------------------------------------------+

Usage:
    python scripts/hooks/check_db_naming.py [files...]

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


class DBNamingChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions de nommage des modèles SQLAlchemy."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []
        self.in_model_class = False
        self.current_class = None
        # Noms des classes modèles déjà rencontrées dans le fichier : une classe
        # qui hérite de l'une d'elles est elle aussi un modèle (héritage
        # SQLAlchemy, ex: PDLElectricite(PDLNetwork) où PDLNetwork(PDL) et PDL(Base)).
        self.model_classes: set = {"Base"}
        # Variables de module affectées depuis Enum(...)/ENUM(...) (ex:
        # ``pdl_class_enum = Enum(PDLClassEnum, name="pdl_type_enum")``) : une
        # colonne qui les référence porte un type ENUM PostgreSQL natif.
        self.native_enum_aliases: set = set()

    @staticmethod
    def _base_name(base: ast.expr) -> str:
        """Nom simple d'une classe de base (``Base`` ou ``module.Base``)."""
        if isinstance(base, ast.Name):
            return base.id
        if isinstance(base, ast.Attribute):
            return base.attr
        return ""

    @staticmethod
    def _declares_tablename(node: ast.ClassDef) -> bool:
        """Vrai si la classe déclare ``__tablename__`` dans son corps."""
        return any(
            isinstance(item, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "__tablename__"
                for target in item.targets
            )
            for item in node.body
        )

    @staticmethod
    def _is_native_enum_call(node: ast.expr) -> bool:
        """Vrai pour ``Enum(...)``, ``sa.Enum(...)``, ``ENUM(...)``, ``postgresql.ENUM(...)``."""
        if not isinstance(node, ast.Call):
            return False
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        return name in ("Enum", "ENUM")

    def visit_Module(self, node: ast.Module) -> None:
        """Relève les alias de module ``x = Enum(...)`` avant de visiter les classes."""
        for item in node.body:
            if isinstance(item, ast.Assign) and self._is_native_enum_call(item.value):
                self.native_enum_aliases.update(
                    target.id for target in item.targets if isinstance(target, ast.Name)
                )
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Visite les définitions de classes (modèles SQLAlchemy)."""
        # Un modèle hérite de Base, d'un modèle déjà vu, ou déclare __tablename__
        is_model = any(
            self._base_name(base) in self.model_classes for base in node.bases
        ) or self._declares_tablename(node)

        if is_model:
            self.model_classes.add(node.name)
            self.in_model_class = True
            self.current_class = node.name
            self._check_class_attributes(node)
            self.in_model_class = False
            self.current_class = None

        self.generic_visit(node)

    def _check_class_attributes(self, node: ast.ClassDef) -> None:
        """Vérifie les attributs d'une classe modèle SQLAlchemy."""
        tablename = None
        columns = {}

        for item in node.body:
            # Chercher __tablename__
            if isinstance(item, ast.Assign):
                for target in item.targets:
                    if isinstance(target, ast.Name) and target.id == "__tablename__":
                        if isinstance(item.value, ast.Constant):
                            tablename = item.value.value
                            self._check_table_name(tablename, item.lineno)

            # Chercher les colonnes (Column(...)), annotées ou non
            if isinstance(item, (ast.Assign, ast.AnnAssign)):
                targets = item.targets if isinstance(item, ast.Assign) else [item.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        col_name = target.id
                        # Vérifier si c'est une colonne (appel à Column)
                        if isinstance(item.value, ast.Call):
                            if self._is_column_call(item.value):
                                columns[col_name] = item.value
                                self._check_column_name(col_name, item.value, item.lineno)

    def _is_column_call(self, node: ast.Call) -> bool:
        """Vérifie si un appel est Column(...)."""
        if isinstance(node.func, ast.Name) and node.func.id == "Column":
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr == "Column":
            return True
        return False

    def _check_table_name(self, name: str, lineno: int) -> None:
        """Vérifie le nom de table."""
        # Doit être snake_case
        if not re.match(r"^[a-z][a-z0-9_]*$", name):
            self.errors.append(
                (
                    lineno,
                    f"Table '{name}' : doit être snake_case (minuscules + underscores)",
                )
            )

        # Préférence pour le singulier (exceptions: users, etc.)
        singular_exceptions = {
            "users",                            # Exception connue dans le code
            "organisme_public_parents",         # Association table (pre-existing)
        }
        # Suffixes already singular although they end with an 's'
        singular_suffixes = (
            "_acces",                           # French: "accès" is already singular
        )
        if (
            name not in singular_exceptions
            and not name.endswith(singular_suffixes)
            and name.endswith("s")
            and len(name) > 2
        ):
            # Heuristique simple pour détecter les pluriels
            if not name.endswith("ss") and not name.endswith("us"):  # glass, status sont OK
                self.errors.append(
                    (
                        lineno,
                        f"Table '{name}' : devrait probablement être singulier "
                        f"(ex: {name[:-1]})",
                    )
                )

    def _check_column_name(self, name: str, node: ast.Call, lineno: int) -> None:
        """Vérifie le nom de colonne."""
        # Skip colonnes spéciales
        if name in ("__tablename__", "__table_args__", "metadata"):
            return

        # Doit être snake_case
        if not re.match(r"^[a-z][a-z0-9_]*$", name):
            self.errors.append(
                (
                    lineno,
                    f"Colonne '{name}' : doit être snake_case (minuscules + underscores)",
                )
            )

        # Vérifier les préfixes/suffixes selon le type
        column_type = self._extract_column_type(node)

        # Pas de type ENUM PostgreSQL natif : String(N) + enum Python (§ 6)
        if self._is_native_enum_column(node):
            self.errors.append(
                (
                    lineno,
                    f"Colonne '{name}' : type ENUM PostgreSQL natif interdit (Enum(...)/ENUM(...)) "
                    "- utiliser String(N) et valider via une classe de app/enums/ (GUIDELINES § 6)",
                )
            )

        # Boolean doit avoir is_, has_, est_ ou a_ (franglais accepté)
        if column_type == "Boolean":
            valid_prefixes = ("is_", "has_", "est_", "a_")
            if not any(name.startswith(prefix) for prefix in valid_prefixes):
                self.errors.append(
                    (
                        lineno,
                        f"Colonne Boolean '{name}' : doit être préfixée par 'is_', 'has_', 'est_' ou 'a_' "
                        f"(ex: is_{name} ou est_{name})",
                    )
                )

        # Foreign key doit finir par _id, sauf la clé primaire d'une sous-classe en
        # héritage par jointure (id = Column(ForeignKey("parent.id"), primary_key=True))
        if self._is_foreign_key(node) and not self._is_primary_key(node):
            if not name.endswith("_id"):
                self.errors.append(
                    (
                        lineno,
                        f"Foreign Key '{name}' : doit finir par '_id' (ex: {name}_id)",
                    )
                )

        # DateTime doit finir par _at
        if column_type == "DateTime":
            if not name.endswith("_at"):
                # Exceptions: colonnes historiques, plus les identifiants de
                # batch de l'échange équipe data (batch_id porte un horodatage
                # de génération mais reste le nom du contrat d'écriture).
                datetime_exceptions = {
                    "date_debut_exploitation",
                    "date_fin_exploitation",
                    "batch_id",
                }
                if name not in datetime_exceptions:
                    self.errors.append(
                        (
                            lineno,
                            f"Colonne DateTime '{name}' : devrait finir par '_at' (ex: {name}_at)",
                        )
                    )

        # Date doit finir par _date OU commencer par date_
        if column_type == "Date":
            if not (name.endswith("_date") or name.startswith("date_")):
                self.errors.append(
                    (
                        lineno,
                        f"Colonne Date '{name}' : devrait finir par '_date' ou commencer par 'date_' (ex: {name}_date ou date_{name})",
                    )
                )

    def _is_native_enum_column(self, node: ast.Call) -> bool:
        """Vrai si le type de ``Column(...)`` est un ENUM PostgreSQL natif."""
        if not node.args:
            return False
        first_arg = node.args[0]
        if isinstance(first_arg, ast.Name):
            return first_arg.id in self.native_enum_aliases
        return self._is_native_enum_call(first_arg)

    def _extract_column_type(self, node: ast.Call) -> str:
        """Extrait le type de la colonne depuis Column(Type, ...)."""
        if node.args:
            first_arg = node.args[0]
            if isinstance(first_arg, ast.Name):
                return first_arg.id
            elif isinstance(first_arg, ast.Call):
                if isinstance(first_arg.func, ast.Name):
                    return first_arg.func.id
        return ""

    def _is_primary_key(self, node: ast.Call) -> bool:
        """Vérifie si la colonne est déclarée primary_key=True."""
        return any(
            keyword.arg == "primary_key"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is True
            for keyword in node.keywords
        )

    def _is_foreign_key(self, node: ast.Call) -> bool:
        """Vérifie si la colonne contient un ForeignKey."""
        for arg in node.args:
            if isinstance(arg, ast.Call):
                if isinstance(arg.func, ast.Name) and arg.func.id == "ForeignKey":
                    return True
        for keyword in node.keywords:
            if isinstance(keyword.value, ast.Call):
                if isinstance(keyword.value.func, ast.Name) and keyword.value.func.id == "ForeignKey":
                    return True
        return False


class AlembicMigrationChecker(ast.NodeVisitor):
    """AST visitor pour vérifier les conventions de nommage dans les migrations Alembic."""

    def __init__(self, filename: str):
        self.filename = filename
        self.errors: List[Tuple[int, str]] = []

    def visit_Call(self, node: ast.Call) -> None:
        """Visite les appels de fonction pour détecter les opérations Alembic."""
        # Détecter op.create_index(op.f("ix_..."), ...)
        if isinstance(node.func, ast.Attribute):
            if node.func.attr == "create_index":
                self._check_create_index(node)
            elif node.func.attr in ("ForeignKeyConstraint", "CheckConstraint", "UniqueConstraint"):
                self._check_constraint(node, node.func.attr)

        self.generic_visit(node)

    def _check_create_index(self, node: ast.Call) -> None:
        """Vérifie les noms d'index créés via op.create_index."""
        # L'index name est généralement dans un appel op.f("ix_...")
        if node.args:
            first_arg = node.args[0]
            # Cas: op.f("ix_...")
            if isinstance(first_arg, ast.Call):
                if isinstance(first_arg.func, ast.Attribute) and first_arg.func.attr == "f":
                    if first_arg.args and isinstance(first_arg.args[0], ast.Constant):
                        index_name = first_arg.args[0].value
                        self._check_index_name(index_name, node.lineno)
            # Cas direct: "ix_..."
            elif isinstance(first_arg, ast.Constant):
                index_name = first_arg.value
                self._check_index_name(index_name, node.lineno)

    def _check_index_name(self, name: str, lineno: int) -> None:
        """Vérifie le format d'un nom d'index."""
        # Format: ix_{col} ou ix_{table}_{col}
        if not name.startswith("ix_"):
            self.errors.append(
                (lineno, f"Index '{name}' : doit commencer par 'ix_' (ex: ix_{name})")
            )

        # Vérifier snake_case
        if not re.match(r"^ix_[a-z][a-z0-9_]*$", name):
            self.errors.append(
                (
                    lineno,
                    f"Index '{name}' : doit être snake_case après le préfixe 'ix_'",
                )
            )

    def _check_constraint(self, node: ast.Call, constraint_type: str) -> None:
        """Vérifie les noms de contraintes (FK, Check, Unique)."""
        # Chercher le paramètre name=
        for keyword in node.keywords:
            if keyword.arg == "name":
                if isinstance(keyword.value, ast.Constant):
                    constraint_name = keyword.value.value
                    self._check_constraint_name(constraint_name, constraint_type, node.lineno)

    def _check_constraint_name(self, name: str, constraint_type: str, lineno: int) -> None:
        """Vérifie le format d'un nom de contrainte."""
        # Conventions:
        # - ForeignKeyConstraint: {table}_{col}_fkey
        # - CheckConstraint: ck_{table}_{constraint_name} ou nom descriptif
        # - UniqueConstraint: {table}_{col}_key

        if constraint_type == "ForeignKeyConstraint":
            if not name.endswith("_fkey"):
                self.errors.append(
                    (
                        lineno,
                        f"Contrainte FK '{name}' : devrait finir par '_fkey' (ex: {name}_fkey)",
                    )
                )
        elif constraint_type == "CheckConstraint":
            # Check peut avoir un nom descriptif, mais snake_case requis
            if not re.match(r"^[a-z][a-z0-9_]*$", name):
                self.errors.append(
                    (
                        lineno,
                        f"Contrainte Check '{name}' : doit être snake_case",
                    )
                )
        elif constraint_type == "UniqueConstraint":
            if not name.endswith("_key"):
                self.errors.append(
                    (
                        lineno,
                        f"Contrainte Unique '{name}' : devrait finir par '_key' (ex: {name}_key)",
                    )
                )

        # Tous les noms doivent être snake_case
        if not re.match(r"^[a-z][a-z0-9_]*$", name):
            self.errors.append(
                (lineno, f"Contrainte '{name}' : doit être snake_case")
            )


def check_file(filepath: Path) -> List[str]:
    """
    Vérifie les conventions de nommage d'un fichier de modèle SQLAlchemy ou migration Alembic.

    Returns:
        Liste des erreurs formatées
    """
    all_errors = []

    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(filepath))

        # Détecter si c'est une migration Alembic
        is_migration = "migrations/versions" in str(filepath) or "/versions/" in str(filepath)

        if is_migration:
            # Vérifier les conventions Alembic (index, contraintes)
            migration_checker = AlembicMigrationChecker(str(filepath))
            migration_checker.visit(tree)

            for lineno, msg in migration_checker.errors:
                all_errors.append(f"{filepath}:{lineno}: {msg}")
        else:
            # Vérifier les conventions de modèles SQLAlchemy
            checker = DBNamingChecker(str(filepath))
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

    # Filtres : ne vérifier que les fichiers dans app/models/ ou migrations/versions/
    files_to_check = []
    for f in files:
        path_str = str(f)
        # Modèles SQLAlchemy
        if "app/models/" in path_str or "/models/" in path_str:
            # Exclure les fichiers spéciaux
            if f.name in ("__init__.py", "session.py"):
                continue
            files_to_check.append(f)
        # Migrations Alembic
        elif "migrations/versions" in path_str or "/versions/" in path_str:
            if f.name != "__init__.py":
                files_to_check.append(f)

    if not files_to_check:
        print("✅ Aucun fichier modèle ou migration à vérifier")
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
            print("⚠️  WARNINGS - Violations des conventions de nommage DB IPPER:\n")
        else:
            print("❌ Violations des conventions de nommage DB IPPER:\n")

        for error in all_errors:
            print(f"  {error}")

        # Afficher le total
        error_count = len(all_errors)
        print(
            f"\n📊 Total: {error_count} violation{'s' if error_count > 1 else ''} détectée{'s' if error_count > 1 else ''}"
        )
        print(f"📖 Voir GUIDELINES.md § 3. Base de Données")

        if warn_only:
            print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les violations")
            print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
            return 0
        return 1

    print("✅ Conventions de nommage DB IPPER respectées")
    return 0


if __name__ == "__main__":
    sys.exit(main())
