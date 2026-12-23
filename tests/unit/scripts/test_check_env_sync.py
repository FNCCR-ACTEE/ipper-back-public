"""Tests for scripts/hooks/check_env_sync.py (prek hook).

The hook parses the encrypted SOPS files as plain YAML: only the key names
matter, so the fixtures below are plain YAML files with dummy values.
"""

from pathlib import Path
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
HOOK = REPO_ROOT / "scripts" / "hooks" / "check_env_sync.py"


def write_env(env_dir: Path, name: str, keys: list[str]) -> None:
    """Write deployment/env/<name>.env.enc.yaml with the given keys."""
    body = "".join(f"{key}: x\n" for key in keys)
    (env_dir / f"{name}.env.enc.yaml").write_text(body + "sops: {}\n", encoding="utf-8")


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """GIVEN a fake project where develop defines the reference keys."""
    env_dir = tmp_path / "deployment" / "env"
    env_dir.mkdir(parents=True)
    write_env(env_dir, "develop", ["ENVIRONMENT", "PROCONNECT_URL", "CLIENT_ID", "CLIENT_SECRET"])
    return tmp_path


def run_hook(cwd: Path) -> subprocess.CompletedProcess:
    """WHEN the hook runs from the project root."""
    return subprocess.run(
        [sys.executable, str(HOOK)],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "CUSTOM_HOOKS_WARN_ONLY": "0"},
        check=False,
    )


def test_local_subset_of_develop_passes(project: Path):
    """GIVEN local.env.enc.yaml holding only some develop keys
    WHEN the hook runs
    THEN it passes: local is not required to define every develop key."""
    write_env(project / "deployment" / "env", "local", ["PROCONNECT_URL", "CLIENT_ID", "CLIENT_SECRET"])

    result = run_hook(project)

    assert result.returncode == 0, result.stdout


def test_local_with_unknown_key_fails(project: Path):
    """GIVEN local.env.enc.yaml defining a key absent from develop
    WHEN the hook runs
    THEN it fails and names the stray key."""
    write_env(project / "deployment" / "env", "local", ["CLIENT_ID", "ONLY_LOCAL"])

    result = run_hook(project)

    assert result.returncode == 1
    assert "ONLY_LOCAL" in result.stdout


def test_checked_env_missing_key_fails(project: Path):
    """GIVEN staging.env.enc.yaml missing a develop key
    WHEN the hook runs
    THEN it fails: the two-way check still applies to the deployed envs."""
    write_env(project / "deployment" / "env", "staging", ["ENVIRONMENT", "PROCONNECT_URL", "CLIENT_ID"])

    result = run_hook(project)

    assert result.returncode == 1
    assert "CLIENT_SECRET" in result.stdout
