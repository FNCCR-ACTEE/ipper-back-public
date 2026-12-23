"""Tests for scripts/hooks/check_dead_code.py (prek hook).

The hook analyses the paths declared in ``[tool.vulture]`` of the pyproject.toml
of the current directory, so each test builds a small project in a temporary
directory and runs the hook from there.
"""

from pathlib import Path
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK = REPO_ROOT / "scripts" / "hooks" / "check_dead_code.py"

USED_MODULE = '''
def used_function():
    return 1


class UsedClass:
    field_never_read: int = 1

    def used_method(self):
        return used_function()
'''

MAIN_MODULE = '''
from pkg.used import UsedClass

UsedClass().used_method()
'''


def write_project(
    root: Path,
    extra_sources: dict[str, str] | None = None,
    ignore_names: tuple[str, ...] = (),
    ignore_decorators: tuple[str, ...] = (),
) -> None:
    """Write a project with a used function, a used class and an entry point."""
    pkg = root / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "used.py").write_text(USED_MODULE, encoding="utf-8")
    (pkg / "main.py").write_text(MAIN_MODULE, encoding="utf-8")
    for name, source in (extra_sources or {}).items():
        (pkg / name).write_text(source, encoding="utf-8")

    names = ", ".join(f'"{name}"' for name in ignore_names)
    decorators = ", ".join(f'"{decorator}"' for decorator in ignore_decorators)
    (root / "pyproject.toml").write_text(
        "[tool.vulture]\n"
        'paths = ["pkg"]\n'
        "min_confidence = 60\n"
        f"ignore_names = [{names}]\n"
        f"ignore_decorators = [{decorators}]\n",
        encoding="utf-8",
    )


def run_hook(cwd: Path, warn_only: str = "0") -> subprocess.CompletedProcess:
    """WHEN the hook runs from the project root."""
    return subprocess.run(
        [sys.executable, str(HOOK)],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "CUSTOM_HOOKS_WARN_ONLY": warn_only},
        check=False,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """GIVEN a project where every definition is referenced."""
    write_project(tmp_path)
    return tmp_path


def test_referenced_definitions_pass(project: Path):
    """GIVEN a function, a class and a method that are all referenced
    WHEN the hook runs
    THEN it passes."""
    result = run_hook(project)

    assert result.returncode == 0, result.stdout
    assert "Aucun code mort" in result.stdout


def test_unreferenced_function_fails(tmp_path: Path):
    """GIVEN a module defining a function that nothing calls
    WHEN the hook runs
    THEN it fails and names the function with its location."""
    write_project(tmp_path, {"orphan.py": "def orphan_function():\n    return 2\n"})

    result = run_hook(tmp_path)

    assert result.returncode == 1
    assert "unused function 'orphan_function'" in result.stdout
    assert "pkg/orphan.py:1" in result.stdout


def test_unreferenced_class_fails(tmp_path: Path):
    """GIVEN a class that nothing instantiates nor subclasses
    WHEN the hook runs
    THEN it fails and names the class."""
    write_project(tmp_path, {"orphan.py": "class OrphanError(Exception):\n    pass\n"})

    result = run_hook(tmp_path)

    assert result.returncode == 1
    assert "unused class 'OrphanError'" in result.stdout


def test_unread_class_field_is_not_reported(project: Path):
    """GIVEN a class field that is never read through an attribute access
    WHEN the hook runs
    THEN it passes: the variable and attribute kinds are filtered out."""
    result = run_hook(project)

    assert result.returncode == 0, result.stdout
    assert "field_never_read" not in result.stdout


def test_whitelisted_name_is_ignored(tmp_path: Path):
    """GIVEN an unreferenced function listed in [tool.vulture].ignore_names
    WHEN the hook runs
    THEN it passes."""
    write_project(
        tmp_path,
        {"orphan.py": "def dynamic_callback():\n    return 2\n"},
        ignore_names=("dynamic_callback",),
    )

    result = run_hook(tmp_path)

    assert result.returncode == 0, result.stdout


def test_ignored_decorator_is_skipped(tmp_path: Path):
    """GIVEN an unreferenced function registered by a decorator of ignore_decorators
    WHEN the hook runs
    THEN it passes: framework callbacks are never called by name."""
    source = (
        "class _Router:\n"
        "    def get(self, path):\n"
        "        return lambda f: f\n\n\n"
        "router = _Router()\n\n\n"
        '@router.get("/items")\n'
        "def list_items():\n"
        "    return []\n"
    )
    write_project(tmp_path, {"routes.py": source}, ignore_decorators=("@*.get",))

    result = run_hook(tmp_path)

    assert result.returncode == 0, result.stdout


def test_warn_only_mode_reports_without_failing(tmp_path: Path):
    """GIVEN dead code and CUSTOM_HOOKS_WARN_ONLY enabled
    WHEN the hook runs
    THEN it reports the finding but exits 0."""
    write_project(tmp_path, {"orphan.py": "def orphan_function():\n    return 2\n"})

    result = run_hook(tmp_path, warn_only="1")

    assert result.returncode == 0
    assert "unused function 'orphan_function'" in result.stdout
    assert "WARN-ONLY" in result.stdout
