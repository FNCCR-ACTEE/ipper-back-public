"""Tests for scripts/setup-env.sh, the .env builder used by make setup-env,
make worktree and make worktree-env.

The script is run as a subprocess in a temporary directory holding a copy of
.env.example, always with --no-sops so no age key is needed. CI runs on
Ubuntu, so these tests also cover the Linux side of the bash helpers.
"""

from pathlib import Path
import re
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
SETUP_ENV = REPO_ROOT / "scripts" / "setup-env.sh"
ENV_EXAMPLE = REPO_ROOT / ".env.example"

OIDC_OVERRIDES = [
    "--set",
    "OIDC_PROVIDER_NAME=ProConnect",
    "--set",
    "OIDC_CLIENT_ID=client-id",
    "--set",
    "OIDC_CLIENT_SECRET=client-secret",
]


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    """GIVEN a scratch directory holding only .env.example."""
    shutil.copy(ENV_EXAMPLE, tmp_path / ".env.example")
    return tmp_path


def run_setup_env(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    """WHEN setup-env.sh runs non-interactively with the given options."""
    return subprocess.run(
        [str(SETUP_ENV), "--non-interactive", "--no-sops", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(cwd)},
        check=False,
    )


def read_env(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines, keeping the first occurrence of each key."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, _, value = line.partition("=")
            values.setdefault(key, value)
    return values


def test_builds_env_from_overrides(workdir: Path):
    """GIVEN the OIDC values given with --set
    WHEN the script runs
    THEN .env holds them, a generated SECRET_KEY and a FRONT_DIR."""
    result = run_setup_env(workdir, *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    env = read_env(workdir / ".env")
    assert env["OIDC_PROVIDER_NAME"] == "ProConnect"
    assert env["OIDC_CLIENT_ID"] == "client-id"
    assert env["OIDC_CLIENT_SECRET"] == "client-secret"
    assert re.fullmatch(r"[0-9a-f]{64}", env["SECRET_KEY"])
    assert env["FRONT_DIR"].endswith("/ipper-front")
    assert env["COMPOSE_PROJECT_NAME"] == "ipper"


def test_base_env_enables_the_magic_link(workdir: Path):
    """GIVEN a base (non worktree) stack built from .env.example
    WHEN the script runs
    THEN the magic link login is enabled, as on every local stack."""
    result = run_setup_env(workdir, *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    assert read_env(workdir / ".env")["MAGIC_LINK_ENABLED"] == "true"


def test_port_offset_shifts_published_ports_only(workdir: Path):
    """GIVEN --port-offset 10
    WHEN the script runs
    THEN the host ports and FRONT_URL are shifted while the in-network
    DATABASE_PORT stays 5432."""
    result = run_setup_env(workdir, "--port-offset", "10", *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    env = read_env(workdir / ".env")
    assert env["API_PORT"] == "8010"
    assert env["FRONT_PORT"] == "4210"
    assert env["DATABASE_HOST_PORT"] == "5442"
    assert env["PGADMIN_PORT"] == "5060"
    assert env["IDP_PORT"] == "8190"
    assert env["S3_PORT"] == "9010"
    assert env["S3_CONSOLE_PORT"] == "9011"
    assert env["AV_SCANNER_PORT"] == "9015"
    assert env["FRONT_URL"] == "http://localhost:4210"
    assert env["DATABASE_PORT"] == "5432"


def test_existing_base_gets_the_template_keys_it_lacks(workdir: Path):
    """GIVEN a base .env built before S3_BUCKET was added to .env.example, with
    a customised API_PORT
    WHEN a worktree .env is built from it
    THEN S3_BUCKET is added with the template value and API_PORT is kept."""
    base = workdir / "main.env"
    base.write_text("API_PORT=8123\nCOMPOSE_PROJECT_NAME=ipper\n", encoding="utf-8")

    result = run_setup_env(workdir, "--base", str(base), *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    env = read_env(workdir / ".env")
    assert env["S3_BUCKET"] == "ipper-local"
    assert env["AV_SCANNER_APPLICATION"] == "IPPER"
    assert env["API_PORT"] == "8123"


def test_template_base_adds_nothing(workdir: Path):
    """GIVEN the default base (.env.example itself)
    WHEN the script runs
    THEN no key is reported as added from the template."""
    result = run_setup_env(workdir, *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "Clés ajoutées depuis" not in result.stdout
    assert "Clés ajoutées depuis" not in (workdir / ".env").read_text(encoding="utf-8")


def test_values_with_sed_metacharacters_are_written_verbatim(workdir: Path):
    """GIVEN a secret containing characters sed would interpret
    WHEN the script writes it
    THEN the value is stored unchanged."""
    secret = "a/b&c|d\\e$f"
    result = run_setup_env(
        workdir,
        "--set",
        f"OIDC_CLIENT_SECRET={secret}",
    )

    assert result.returncode == 0, result.stderr + result.stdout
    assert read_env(workdir / ".env")["OIDC_CLIENT_SECRET"] == secret


def test_overrides_are_applied_last(workdir: Path):
    """GIVEN --set COMPOSE_PROJECT_NAME and --set FRONT_DIR
    WHEN the script runs
    THEN both override the defaults, including the resolved FRONT_DIR."""
    result = run_setup_env(
        workdir,
        *OIDC_OVERRIDES,
        "--set",
        "COMPOSE_PROJECT_NAME=ipper-feat-x",
        "--set",
        "FRONT_DIR=/tmp/ipper-front-feat-x",
    )

    assert result.returncode == 0, result.stderr + result.stdout
    env = read_env(workdir / ".env")
    assert env["COMPOSE_PROJECT_NAME"] == "ipper-feat-x"
    assert env["FRONT_DIR"] == "/tmp/ipper-front-feat-x"


def test_without_sops_the_env_logs_in_on_the_compose_keycloak(workdir: Path):
    """GIVEN no SOPS key and no --set
    WHEN the script runs non-interactively
    THEN it succeeds and the .env keeps the Keycloak block of the template."""
    result = run_setup_env(workdir)

    assert result.returncode == 0, result.stderr + result.stdout
    env = read_env(workdir / ".env")
    assert env["OIDC_PROVIDER_NAME"] == "Keycloak"
    assert env["OIDC_DISCOVERY_URL"].startswith("http://keycloak:8080/")


def test_existing_output_is_kept_without_force(workdir: Path):
    """GIVEN an existing .env
    WHEN the script runs non-interactively without --force
    THEN the file is left untouched and the script fails."""
    existing = workdir / ".env"
    existing.write_text("KEEP=me\n", encoding="utf-8")

    result = run_setup_env(workdir, *OIDC_OVERRIDES)

    assert result.returncode != 0
    assert existing.read_text(encoding="utf-8") == "KEEP=me\n"


def test_force_overwrites_existing_output(workdir: Path):
    """GIVEN an existing .env and --force
    WHEN the script runs
    THEN the file is rebuilt from the template."""
    (workdir / ".env").write_text("KEEP=me\n", encoding="utf-8")

    result = run_setup_env(workdir, "--force", *OIDC_OVERRIDES)

    assert result.returncode == 0, result.stderr + result.stdout
    assert "KEEP" not in read_env(workdir / ".env")
