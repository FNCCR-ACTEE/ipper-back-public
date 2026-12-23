#!/usr/bin/env python3
"""
IPPER Migration Heads Checker

Checks the Alembic revision graph of app/migrations/versions without a database
and without importing Alembic: the ``revision`` and ``down_revision`` of every
file are read statically.

Checks:
    1. every file declares a ``revision``, equal to the YYYY_MM_DD_HHMM prefix
       of its file name;
    2. no ``revision`` is declared by two files;
    3. every ``down_revision`` points to an existing revision;
    4. the graph has exactly one head.

With ``--base <ref>``, the graph checked is the one the branch would produce once
merged into ``<ref>`` today: the migrations of ``<ref>`` plus the ones the branch
adds, changes or removes. Two pull requests that are each valid on their own
collide this way as soon as the first one is merged.

Usage:
    python scripts/hooks/check_migration_head.py
    python scripts/hooks/check_migration_head.py --base origin/develop

Exit codes:
    0: the graph is valid (or warn-only mode)
    1: collision detected
    2: the base ref cannot be compared (unknown ref, no common ancestor)

Environment variables:
    CUSTOM_HOOKS_WARN_ONLY=1       Warning only, never blocks the commit
"""

import argparse
import ast
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess  # nosec B404 # Git hook context: subprocess needed for git commands
import sys


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
VERSIONS_DIR = "app/migrations/versions"
REVISION_ID_LENGTH = len("YYYY_MM_DD_HHMM")


class BaseRefError(Exception):
    """The base ref cannot be compared with the working tree."""


@dataclass(frozen=True)
class Migration:
    """Revision identifiers of one migration file."""

    filename: str
    revision: str | None
    down_revisions: tuple[str, ...]
    from_branch: bool = False


def _literal_revisions(node: ast.expr | None) -> tuple[str, ...]:
    """Revision ids held by a ``revision`` or ``down_revision`` value."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (node.value,)
    if isinstance(node, ast.Tuple | ast.List):
        return tuple(
            element.value
            for element in node.elts
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        )
    return ()


def parse_migration(filename: str, source: str, *, from_branch: bool = False) -> Migration:
    """Read the module-level ``revision`` and ``down_revision`` of a migration."""
    values: dict[str, tuple[str, ...]] = {}
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return Migration(filename, None, (), from_branch)

    for statement in tree.body:
        if isinstance(statement, ast.AnnAssign):
            targets, value = [statement.target], statement.value
        elif isinstance(statement, ast.Assign):
            targets, value = statement.targets, statement.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in ("revision", "down_revision"):
                values[target.id] = _literal_revisions(value)

    revisions = values.get("revision", ())
    return Migration(
        filename,
        revisions[0] if revisions else None,
        values.get("down_revision", ()),
        from_branch,
    )


def _git(*args: str) -> str:
    result = subprocess.run(  # nosec B603, B607 # Git hook: trusted git command, no shell
        ["git", *args],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        raise BaseRefError(result.stderr.strip() or f"git {' '.join(args)}")
    return result.stdout


def _is_migration_file(path: str) -> bool:
    name = Path(path).name
    return path.endswith(".py") and not name.startswith("_")


def load_working_tree() -> dict[str, Migration]:
    """Migrations of the working tree, by file name."""
    return {
        path.name: parse_migration(path.name, path.read_text(encoding="utf-8"))
        for path in sorted((REPO_ROOT / VERSIONS_DIR).glob("*.py"))
        if _is_migration_file(path.name)
    }


def load_merged_with_base(base_ref: str) -> dict[str, Migration]:
    """Migrations the branch would leave on ``base_ref`` once merged, by file name.

    Starts from the files of ``base_ref`` and replays what the working tree
    changed since the common ancestor (added, modified, deleted and untracked
    files), so a branch late on its base is judged against the current base.
    """
    merge_base = _git("merge-base", base_ref, "HEAD").strip()

    migrations: dict[str, Migration] = {}
    for path in _git("ls-tree", "-r", "--name-only", base_ref, "--", VERSIONS_DIR).splitlines():
        if _is_migration_file(path):
            name = Path(path).name
            migrations[name] = parse_migration(name, _git("show", f"{base_ref}:{path}"))

    changes = _git(
        "diff", "--name-status", "--no-renames", merge_base, "--", VERSIONS_DIR
    ).splitlines()
    untracked = _git(
        "ls-files", "--others", "--exclude-standard", "--", VERSIONS_DIR
    ).splitlines()
    for line in [*changes, *(f"A\t{path}" for path in untracked)]:
        status, path = line.split("\t", 1)
        if not _is_migration_file(path):
            continue
        name = Path(path).name
        if status == "D":
            migrations.pop(name, None)
            continue
        source = (REPO_ROOT / path).read_text(encoding="utf-8")
        migrations[name] = parse_migration(name, source, from_branch=True)
    return migrations


def find_heads(migrations: list[Migration]) -> list[Migration]:
    """Migrations no other migration revises."""
    revised = {down for migration in migrations for down in migration.down_revisions}
    return [
        migration
        for migration in migrations
        if migration.revision is not None and migration.revision not in revised
    ]


def _label(migration: Migration) -> str:
    suffix = " (ajoutée par cette branche)" if migration.from_branch else ""
    return f"{VERSIONS_DIR}/{migration.filename}{suffix}"


def check_graph(migrations: list[Migration]) -> list[str]:
    """Human-readable errors of the revision graph; empty when it is valid."""
    errors: list[str] = []
    by_revision: dict[str, list[Migration]] = {}

    for migration in migrations:
        if migration.revision is None:
            errors.append(f"{_label(migration)} : variable `revision` introuvable ou illisible")
            continue
        by_revision.setdefault(migration.revision, []).append(migration)
        if migration.filename[:REVISION_ID_LENGTH] != migration.revision:
            errors.append(
                f"{_label(migration)} : revision \"{migration.revision}\" différente du "
                f"préfixe du nom de fichier \"{migration.filename[:REVISION_ID_LENGTH]}\""
            )

    for revision, owners in sorted(by_revision.items()):
        if len(owners) > 1:
            errors.append(
                f"revision \"{revision}\" déclarée par {len(owners)} fichiers :\n"
                + "\n".join(f"      - {_label(owner)}" for owner in owners)
            )

    for migration in migrations:
        for down in migration.down_revisions:
            if down not in by_revision:
                errors.append(
                    f"{_label(migration)} : down_revision \"{down}\" ne correspond à aucune migration"
                )

    heads = find_heads(migrations)
    if len(heads) > 1:
        errors.append(
            f"{len(heads)} heads au lieu d'une seule :\n"
            + "\n".join(
                f"      - {head.revision} : {_label(head)}"
                for head in sorted(heads, key=lambda head: head.revision or "")
            )
        )
    elif not heads and migrations:
        errors.append("aucune head : le graphe des migrations contient un cycle")
    return errors


def fix_hints(migrations: list[Migration], base_ref: str | None) -> list[str]:
    """How to repair the graph, as precisely as the context allows."""
    if base_ref is None:
        return [
            "Chaque migration doit réviser la précédente : une seule chaîne, pas de migration de merge.",
            "Pour comparer avec develop : make check-migrations",
        ]

    base_heads = find_heads([m for m in migrations if not m.from_branch])
    branch_migrations = [m for m in migrations if m.from_branch]
    branch_revisions = {m.revision for m in branch_migrations}
    if len(base_heads) != 1 or not branch_migrations:
        return [f"Le graphe de {base_ref} est lui-même invalide : à corriger sur la branche de base."]

    base_head = base_heads[0].revision
    taken = {m.revision for m in migrations if not m.from_branch}
    hints = [f"Head actuelle de {base_ref} : {base_head} ({base_heads[0].filename})"]
    for migration in sorted(branch_migrations, key=lambda m: m.filename):
        if migration.revision in taken:
            hints.append(
                f"{migration.filename} : l'id {migration.revision} est déjà pris sur {base_ref} → "
                "renommer le fichier avec un nouvel horodatage et reporter cet id dans `revision`"
            )
        if not any(down in branch_revisions for down in migration.down_revisions) and (
            migration.down_revisions != (base_head,)
        ):
            hints.append(f"{migration.filename} : mettre down_revision = \"{base_head}\"")
    hints.append(
        "Puis régénérer le dump (make new-backup-after-rebase) et relancer make check-migrations."
    )
    return hints


def main() -> int:
    parser = argparse.ArgumentParser(description="Check the Alembic revision graph.")
    parser.add_argument(
        "--base",
        metavar="REF",
        help="git ref the branch will be merged into (e.g. origin/develop)",
    )
    args = parser.parse_args()
    warn_only = os.getenv("CUSTOM_HOOKS_WARN_ONLY", "").lower() in ("1", "true", "yes")

    if args.base:
        try:
            migrations = list(load_merged_with_base(args.base).values())
        except BaseRefError as error:
            print(f"❌ Comparaison avec {args.base} impossible : {error}")
            print("📖 Récupérer la branche de base avec son historique (git fetch origin develop)")
            return 2
        scope = f"après fusion dans {args.base}"
    else:
        migrations = list(load_working_tree().values())
        scope = "de la branche"

    errors = check_graph(migrations)
    if not errors:
        head = find_heads(migrations)[0].revision if migrations else "aucune migration"
        print(f"✅ Graphe des migrations {scope} valide (head : {head})")
        return 0

    if warn_only:
        print(f"⚠️  WARNINGS - Collision de migrations Alembic {scope} :\n")
    else:
        print(f"❌ Collision de migrations Alembic {scope} :\n")
    for error in errors:
        print(f"  {error}")

    error_count = len(errors)
    print(
        f"\n📊 Total: {error_count} problème{'s' if error_count > 1 else ''} détecté{'s' if error_count > 1 else ''}"
    )
    print("\n💡 Correction :")
    for hint in fix_hints(migrations, args.base):
        print(f"   {hint}")
    print("📖 Voir GUIDELINES.md - Migrations Alembic, Collision de migrations")

    if warn_only:
        print("\n⚠️  Mode WARN-ONLY activé - commit autorisé malgré les collisions")
        print("💡 Pour bloquer les commits: unset CUSTOM_HOOKS_WARN_ONLY")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
