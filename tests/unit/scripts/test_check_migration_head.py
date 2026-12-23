"""Tests for scripts/hooks/check_migration_head.py (prek hook, make check-migrations, CI).

The hook locates the repository from its own path, so each test copies it into
a temporary project (a git repository for the ``--base`` cases) and runs that
copy, the way the migration_heads workflow runs the copy of the base branch.
"""

from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK = REPO_ROOT / "scripts" / "hooks" / "check_migration_head.py"
HOOK_PATH = "scripts/hooks/check_migration_head.py"
VERSIONS = "app/migrations/versions"

FIRST = "2026_01_01_1000"
SECOND = "2026_01_02_1000"
THIRD = "2026_01_03_1000"
OTHER = "2026_01_03_1100"

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def write_migration(
    root: Path,
    revision: str,
    down_revision: str | tuple[str, ...] | None,
    *,
    slug: str = "change",
    declared: str | None = None,
) -> Path:
    """Write a migration named after ``revision``; ``declared`` overrides the id in the file."""
    path = root / VERSIONS / f"{revision}_{slug}.py"
    path.write_text(
        f"revision: str = {(declared or revision)!r}\n"
        f"down_revision: str | tuple[str, ...] | None = {down_revision!r}\n",
        encoding="utf-8",
    )
    return path


def run_hook(
    root: Path, *args: str, warn_only: str = "0"
) -> subprocess.CompletedProcess[str]:
    """WHEN the copy of the hook held by the project runs."""
    return subprocess.run(
        [sys.executable, str(root / HOOK_PATH), *args],
        cwd=root,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "CUSTOM_HOOKS_WARN_ONLY": warn_only},
        check=False,
    )


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(root),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "test",
            "GIT_AUTHOR_EMAIL": "test@example.org",
            "GIT_COMMITTER_NAME": "test",
            "GIT_COMMITTER_EMAIL": "test@example.org",
        },
    )


def commit_all(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """GIVEN a project whose migrations form one chain of two revisions."""
    (tmp_path / "scripts" / "hooks").mkdir(parents=True)
    shutil.copy(HOOK, tmp_path / HOOK_PATH)
    (tmp_path / VERSIONS).mkdir(parents=True)
    (tmp_path / VERSIONS / "__init__.py").write_text("", encoding="utf-8")
    write_migration(tmp_path, FIRST, None)
    write_migration(tmp_path, SECOND, FIRST)
    return tmp_path


@pytest.fixture
def repository(project: Path) -> Path:
    """GIVEN that project committed on ``base``, with a ``work`` branch checked out."""
    git(project, "init", "-q", "-b", "base")
    commit_all(project, "initial chain")
    git(project, "checkout", "-q", "-b", "work")
    return project


def merge_on_base(repository: Path, revision: str, down_revision: str) -> None:
    """GIVEN another pull request merged into ``base`` after ``work`` was created."""
    git(repository, "checkout", "-q", "base")
    write_migration(repository, revision, down_revision, slug="other_pr")
    commit_all(repository, "other pull request")
    git(repository, "checkout", "-q", "work")


# --- Graph of the working tree -------------------------------------------------


def test_single_chain_passes(project: Path):
    """GIVEN a single chain of migrations
    WHEN the hook runs
    THEN it passes and names the head."""
    result = run_hook(project)

    assert result.returncode == 0, result.stdout
    assert f"head : {SECOND}" in result.stdout


def test_two_heads_fail(project: Path):
    """GIVEN two migrations revising the same revision
    WHEN the hook runs
    THEN it fails and lists both heads."""
    write_migration(project, THIRD, SECOND)
    write_migration(project, OTHER, SECOND)

    result = run_hook(project)

    assert result.returncode == 1
    assert "2 heads au lieu d'une seule" in result.stdout
    assert f"- {THIRD} :" in result.stdout
    assert f"- {OTHER} :" in result.stdout


def test_merge_migration_with_tuple_down_revision_passes(project: Path):
    """GIVEN two branches joined by a migration whose down_revision is a tuple
    WHEN the hook runs
    THEN the graph has one head and passes."""
    write_migration(project, THIRD, SECOND)
    write_migration(project, OTHER, SECOND)
    write_migration(project, "2026_01_04_1000", (THIRD, OTHER))

    result = run_hook(project)

    assert result.returncode == 0, result.stdout
    assert "head : 2026_01_04_1000" in result.stdout


def test_duplicate_revision_fails(project: Path):
    """GIVEN two files declaring the same revision id
    WHEN the hook runs
    THEN it fails and names both files."""
    write_migration(project, THIRD, SECOND, slug="first_pr")
    write_migration(project, THIRD, SECOND, slug="second_pr")

    result = run_hook(project)

    assert result.returncode == 1
    assert f'revision "{THIRD}" déclarée par 2 fichiers' in result.stdout
    assert f"{THIRD}_first_pr.py" in result.stdout
    assert f"{THIRD}_second_pr.py" in result.stdout


def test_revision_different_from_file_prefix_fails(project: Path):
    """GIVEN a file renamed without reporting the new id in ``revision``
    WHEN the hook runs
    THEN it fails on the mismatch."""
    write_migration(project, THIRD, SECOND, declared="2026_01_03_0900")

    result = run_hook(project)

    assert result.returncode == 1
    assert (
        f'revision "2026_01_03_0900" différente du préfixe du nom de fichier "{THIRD}"'
        in result.stdout
    )


def test_dangling_down_revision_fails(project: Path):
    """GIVEN a migration revising a revision that no file declares
    WHEN the hook runs
    THEN it fails and names the unknown revision."""
    write_migration(project, THIRD, "2025_12_31_1000")

    result = run_hook(project)

    assert result.returncode == 1
    assert 'down_revision "2025_12_31_1000" ne correspond à aucune migration' in result.stdout


@pytest.mark.parametrize(
    "source",
    ["down_revision = None\n", "revision = compute()\n", "revision = (\n"],
    ids=["missing", "not_a_literal", "syntax_error"],
)
def test_unreadable_revision_fails(project: Path, source: str):
    """GIVEN a migration whose ``revision`` cannot be read statically
    WHEN the hook runs
    THEN it fails and names the file."""
    (project / VERSIONS / f"{THIRD}_broken.py").write_text(source, encoding="utf-8")

    result = run_hook(project)

    assert result.returncode == 1
    assert f"{THIRD}_broken.py : variable `revision` introuvable ou illisible" in result.stdout


def test_cycle_fails(project: Path):
    """GIVEN migrations revising each other
    WHEN the hook runs
    THEN it fails because no head is left."""
    write_migration(project, FIRST, SECOND)

    result = run_hook(project)

    assert result.returncode == 1
    assert "aucune head" in result.stdout


def test_warn_only_reports_without_failing(project: Path):
    """GIVEN two heads and CUSTOM_HOOKS_WARN_ONLY=1
    WHEN the hook runs
    THEN it reports the collision and exits 0."""
    write_migration(project, THIRD, SECOND)
    write_migration(project, OTHER, SECOND)

    result = run_hook(project, warn_only="1")

    assert result.returncode == 0
    assert "2 heads au lieu d'une seule" in result.stdout
    assert "WARN-ONLY" in result.stdout


# --- Graph once merged into the base (--base) ----------------------------------


@needs_git
def test_base_branch_alone_valid_but_two_heads_once_merged(repository: Path):
    """GIVEN a branch and another pull request that each add a migration on the same head
    WHEN the other one is merged into the base first
    THEN the branch is valid on its own, fails against the base and is told its new down_revision."""
    merge_on_base(repository, THIRD, SECOND)
    write_migration(repository, OTHER, SECOND, slug="mine")
    commit_all(repository, "my migration")

    alone = run_hook(repository)
    merged = run_hook(repository, "--base", "base")

    assert alone.returncode == 0, alone.stdout
    assert merged.returncode == 1
    assert "2 heads au lieu d'une seule" in merged.stdout
    assert f"{OTHER}_mine.py (ajoutée par cette branche)" in merged.stdout
    assert f"Head actuelle de base : {THIRD}" in merged.stdout
    assert f'{OTHER}_mine.py : mettre down_revision = "{THIRD}"' in merged.stdout


@needs_git
def test_base_same_revision_id_once_merged(repository: Path):
    """GIVEN a branch and another pull request that stamped the same minute
    WHEN the other one is merged into the base first
    THEN the check against the base fails and asks to rename the branch migration."""
    merge_on_base(repository, THIRD, SECOND)
    write_migration(repository, THIRD, SECOND, slug="mine")
    commit_all(repository, "my migration")

    result = run_hook(repository, "--base", "base")

    assert result.returncode == 1
    assert f'revision "{THIRD}" déclarée par 2 fichiers' in result.stdout
    assert f"{THIRD}_mine.py : l'id {THIRD} est déjà pris sur base" in result.stdout


@needs_git
def test_base_branch_replaced_behind_base_head_passes(repository: Path):
    """GIVEN a branch whose migration revises the migration merged into the base meanwhile
    WHEN the hook compares with the base
    THEN it passes with the branch migration as head, even before the branch is rebased."""
    merge_on_base(repository, THIRD, SECOND)
    write_migration(repository, OTHER, THIRD, slug="mine")
    commit_all(repository, "my migration")

    result = run_hook(repository, "--base", "base")

    assert result.returncode == 0, result.stdout
    assert f"head : {OTHER}" in result.stdout


@needs_git
def test_base_untracked_migration_is_checked(repository: Path):
    """GIVEN a colliding migration that is not committed nor staged yet
    WHEN the hook compares with the base
    THEN it is part of the graph and the check fails."""
    merge_on_base(repository, THIRD, SECOND)
    write_migration(repository, OTHER, SECOND, slug="mine")

    result = run_hook(repository, "--base", "base")

    assert result.returncode == 1
    assert "2 heads au lieu d'une seule" in result.stdout


@needs_git
def test_base_migration_deleted_by_branch_leaves_dangling_revision(repository: Path):
    """GIVEN a branch deleting the migration another pull request has revised on the base
    WHEN the hook compares with the base
    THEN it fails on the down_revision left without target."""
    merge_on_base(repository, THIRD, SECOND)
    (repository / VERSIONS / f"{SECOND}_change.py").unlink()
    commit_all(repository, "drop the last migration")

    alone = run_hook(repository)
    merged = run_hook(repository, "--base", "base")

    assert alone.returncode == 0, alone.stdout
    assert merged.returncode == 1
    assert f'down_revision "{SECOND}" ne correspond à aucune migration' in merged.stdout


@needs_git
def test_base_branch_without_migration_passes(repository: Path):
    """GIVEN a branch that touches no migration while one lands on the base
    WHEN the hook compares with the base
    THEN it passes with the head of the base."""
    merge_on_base(repository, THIRD, SECOND)

    result = run_hook(repository, "--base", "base")

    assert result.returncode == 0, result.stdout
    assert f"head : {THIRD}" in result.stdout


@needs_git
def test_unknown_base_ref_exits_2(repository: Path):
    """GIVEN a base ref that does not exist
    WHEN the hook runs with --base
    THEN it exits 2 without judging the graph."""
    result = run_hook(repository, "--base", "no-such-ref")

    assert result.returncode == 2
    assert "Comparaison avec no-such-ref impossible" in result.stdout
