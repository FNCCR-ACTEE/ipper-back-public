"""Tests for deployment/deploy.sh, run on the deployment host by _deploy.yml.

Regression context: the deployment used to be a single inline ``ssh`` command
where every step was chained with ``&&`` under ``set -e``. Bash ignores errexit
for every command of an ``&&`` list except the last one, so a failed
``docker compose run ... migrate`` (e.g. the alembic "column bbox ...
already exists" error) was swallowed: ``docker compose up`` was skipped, the
old containers made the health check pass, "Deployment completed
successfully" was printed and the GitHub job stayed green.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess

import yaml


REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_SCRIPT = REPO_ROOT / "deployment" / "deploy.sh"
DEPLOY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "_deploy.yml"

# Minimal docker stub driving deployment/deploy.sh: each test selects one
# deployment scenario through the FAKE_DOCKER_* environment variables.
FAKE_DOCKER = r"""#!/usr/bin/env bash
set -u

printf '%s\n' "$*" >> "${FAKE_DOCKER_CALLS}"

action="${1:-}"
if [ "${action}" = "compose" ]; then
    action="${2:-}"
fi

if [ "${FAKE_DOCKER_FAIL_ON:-}" = "${action}" ]; then
    printf 'docker stub: simulated %s failure\n' "${action}" >&2
    exit 1
fi

case "${action}" in
    login)
        # Capture what the script feeds to `docker login --password-stdin`.
        cat > "${FAKE_DOCKER_LOGIN_STDIN}"
        ;;
    ps)
        # One "service state" pair per line, state defaulting to "running".
        # A sequence such as "api|api worker front" makes services appear
        # progressively, to exercise the wait loop.
        state_file="${FAKE_DOCKER_RUNNING_STATE:-}"
        if [ -n "${state_file}" ] && [ -f "${state_file}" ]; then
            sequence="$(cat "${state_file}")"
        else
            sequence="${FAKE_DOCKER_RUNNING_SEQUENCE:-${FAKE_DOCKER_RUNNING:-api worker front}}"
        fi
        current="${sequence%%|*}"
        remaining="${sequence#*|}"
        if [ "${remaining}" != "${sequence}" ] && [ -n "${state_file}" ]; then
            printf '%s' "${remaining}" > "${state_file}"
        fi
        for entry in ${current}; do
            service="${entry%%:*}"
            service_state="${entry#*:}"
            if [ "${service_state}" = "${entry}" ]; then
                service_state="running"
            fi
            printf '%s %s\n' "${service}" "${service_state}"
        done
        ;;
esac
exit 0
"""


@dataclass
class Deployment:
    """Outcome of one deploy.sh run: exit code, output and docker calls."""

    result: subprocess.CompletedProcess
    calls: list[str]
    login_stdin: Path

    @property
    def output(self) -> str:
        return f"{self.result.stdout}{self.result.stderr}"

    @property
    def compose_calls(self) -> list[str]:
        """`docker compose` sub-commands, in execution order."""
        return [call.split()[1] for call in self.calls if call.startswith("compose ")]

    def auth_token(self) -> str:
        return self.login_stdin.read_text(encoding="utf-8")


def _run_deploy(
    tmp_path: Path,
    *,
    account_token: str | None = "ghs_test_token",
    fail_on: str | None = None,
    running_services: str = "api worker front",
    running_sequence: str | None = None,
    db_reset_on_mismatch: bool = False,
    extra_env: dict[str, str] | None = None,
) -> Deployment:
    """Run deployment/deploy.sh against a stub docker in a throwaway dir.

    ``account_token`` is written to the script's stdin (as the workflow does);
    ``None`` means no token is provided at all.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_docker = bin_dir / "docker"
    fake_docker.write_text(FAKE_DOCKER, encoding="utf-8")
    fake_docker.chmod(0o755)

    calls_log = tmp_path / "docker-calls.log"
    login_stdin = tmp_path / "login-stdin"
    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir()

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["FAKE_DOCKER_CALLS"] = str(calls_log)
    env["FAKE_DOCKER_LOGIN_STDIN"] = str(login_stdin)
    env["FAKE_DOCKER_RUNNING"] = running_services
    env["HEALTHCHECK_TIMEOUT"] = "1"
    env["HEALTHCHECK_INTERVAL"] = "0.05"
    env["GHCR_ACTOR"] = "octocat"
    env["DB_RESET_ON_MISMATCH"] = "true" if db_reset_on_mismatch else "false"
    env.pop("GHCR_TOKEN", None)
    if fail_on:
        env["FAKE_DOCKER_FAIL_ON"] = fail_on
    if running_sequence:
        env["FAKE_DOCKER_RUNNING_SEQUENCE"] = running_sequence
        env["FAKE_DOCKER_RUNNING_STATE"] = str(tmp_path / "running.state")
    env.update(extra_env or {})

    result = subprocess.run(
        ["bash", str(DEPLOY_SCRIPT)],
        cwd=deploy_dir,
        env=env,
        input=f"{account_token}\n" if account_token else "",
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    calls = (
        calls_log.read_text(encoding="utf-8").splitlines() if calls_log.exists() else []
    )
    return Deployment(result=result, calls=calls, login_stdin=login_stdin)


def test_deploy_pulls_migrates_starts_and_waits_for_all_services(tmp_path):
    deployment = _run_deploy(tmp_path)

    assert deployment.result.returncode == 0, deployment.output
    assert deployment.compose_calls == ["pull", "run", "up", "ps", "ps"]
    assert "Deployment completed successfully" in deployment.output


def test_migration_failure_fails_the_deployment_and_skips_start(tmp_path):
    """The production log scenario: alembic fails, nothing is deployed."""
    deployment = _run_deploy(tmp_path, fail_on="run")

    assert deployment.result.returncode != 0
    assert "up" not in deployment.compose_calls
    assert "Deployment completed successfully" not in deployment.output


def test_login_failure_aborts_before_pulling(tmp_path):
    deployment = _run_deploy(tmp_path, fail_on="login")

    assert deployment.result.returncode != 0
    assert deployment.compose_calls == []


def test_pull_failure_aborts_before_migrating(tmp_path):
    deployment = _run_deploy(tmp_path, fail_on="pull")

    assert deployment.result.returncode != 0
    assert deployment.compose_calls == ["pull"]


def test_start_failure_aborts_before_health_check(tmp_path):
    deployment = _run_deploy(tmp_path, fail_on="up")

    assert deployment.result.returncode != 0
    assert "ps" not in deployment.compose_calls
    assert "Deployment completed successfully" not in deployment.output


def test_health_check_requires_every_service_to_run(tmp_path):
    """A leftover/stale front container must not hide a failing rollout."""
    deployment = _run_deploy(tmp_path, running_services="api worker")

    assert deployment.result.returncode != 0
    assert "services not running" in deployment.output
    assert "front" in deployment.output
    assert "Deployment completed successfully" not in deployment.output


def test_health_check_rejects_a_restarting_service(tmp_path):
    deployment = _run_deploy(tmp_path, running_services="api:restarting worker front")

    assert deployment.result.returncode != 0
    assert "services not running" in deployment.output
    assert "api" in deployment.output
    assert "Deployment completed successfully" not in deployment.output


def test_health_check_retries_until_all_services_run(tmp_path):
    deployment = _run_deploy(tmp_path, running_sequence="api|api worker front")

    assert deployment.result.returncode == 0, deployment.output
    assert "Waiting for services..." in deployment.output
    assert "Deployment completed successfully" in deployment.output


def test_db_reset_stops_containers_before_migrating(tmp_path):
    deployment = _run_deploy(tmp_path, db_reset_on_mismatch=True)

    assert deployment.result.returncode == 0, deployment.output
    assert deployment.compose_calls == ["pull", "down", "run", "up", "ps", "ps"]
    migrate_call = next(
        call for call in deployment.calls if call.startswith("compose run")
    )
    assert "-e DB_RESET_ON_MISMATCH=true" in migrate_call


def test_db_reset_disabled_keeps_containers_running(tmp_path):
    deployment = _run_deploy(tmp_path)

    assert "down" not in deployment.compose_calls
    migrate_call = next(
        call for call in deployment.calls if call.startswith("compose run")
    )
    assert "-e DB_RESET_ON_MISMATCH=false" in migrate_call


def test_token_is_piped_to_docker_login_without_leaking_in_argv(tmp_path):
    deployment = _run_deploy(tmp_path, account_token="ghs_secret_token")

    assert deployment.result.returncode == 0, deployment.output
    login_call = next(call for call in deployment.calls if call.startswith("login "))
    assert login_call.startswith("login ghcr.io -u octocat --password-stdin")
    assert "ghs_secret_token" not in login_call
    assert deployment.auth_token() == "ghs_secret_token"


def test_token_can_be_read_from_the_environment(tmp_path):
    deployment = _run_deploy(
        tmp_path, account_token=None, extra_env={"GHCR_TOKEN": "ghs_env_token"}
    )

    assert deployment.result.returncode == 0, deployment.output
    assert deployment.auth_token() == "ghs_env_token"


def test_missing_token_fails_before_any_docker_call(tmp_path):
    deployment = _run_deploy(tmp_path, account_token=None)

    assert deployment.result.returncode != 0
    assert "no GitHub token" in deployment.output
    assert deployment.calls == []


def _deploy_step() -> dict:
    workflow = yaml.safe_load(DEPLOY_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["deploy"]["steps"]
    return next(step for step in steps if step.get("name") == "Deploy")


def test_deploy_workflow_runs_the_versioned_script():
    """The workflow must not inline the deployment sequence again: keeping the
    logic in deployment/deploy.sh is what makes it testable."""
    run = _deploy_step()["run"]

    assert "deployment/deploy.sh" in run  # shipped to the host
    assert "bash deploy.sh" in run  # executed remotely
    assert "docker compose run" not in run


def test_deploy_workflow_streams_the_token_on_stdin():
    step = _deploy_step()

    assert "GH_TOKEN" in step["env"]
    assert "printf" in step["run"]
    assert "| ssh" in step["run"]
