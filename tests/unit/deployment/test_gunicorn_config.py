"""Tests for the gunicorn worker count configuration.

Regression context: the image CMD hardcoded ``gunicorn -w 4``, so the worker
count — and with it the number of SQLAlchemy pools and Procrastinate pools
pointing at Postgres — could not be tuned per environment without rebuilding the
image. It is now read from ``WEB_CONCURRENCY``, which the environment files set
per environment (2 for develop/staging).
"""

import importlib.util
import json
from pathlib import Path
import re

import pytest


REPO_ROOT = Path(__file__).resolve().parents[3]
GUNICORN_CONFIG = REPO_ROOT / "deployment" / "gunicorn_conf.py"
DOCKERFILES = (REPO_ROOT / "Dockerfile", REPO_ROOT / "deployment" / "Dockerfile.deploy")


def _load_config(monkeypatch, **environment: str):
    """Import deployment/gunicorn_conf.py with the given environment."""
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)

    spec = importlib.util.spec_from_file_location(
        "ipper_gunicorn_conf", GUNICORN_CONFIG
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_worker_count(monkeypatch, **environment: str) -> int:
    """Import deployment/gunicorn_conf.py and return its worker count."""
    return _load_config(monkeypatch, **environment).workers


def _cmd_from_dockerfile(dockerfile: Path) -> list[str]:
    """Extract the exec-form CMD of a Dockerfile."""
    match = re.search(r"^CMD (\[.*\])$", dockerfile.read_text(), re.MULTILINE)
    assert match is not None, f"no exec-form CMD found in {dockerfile}"
    return json.loads(match.group(1))


class TestGunicornWorkers:
    """Tests for the worker count resolution."""

    def test_defaults_to_four_workers(self, monkeypatch):
        """GIVEN WEB_CONCURRENCY is not set
        WHEN gunicorn loads its configuration
        THEN it starts the 4 workers the image used before
        """
        # GIVEN / WHEN / THEN
        assert _load_worker_count(monkeypatch) == 4

    def test_web_concurrency_wins(self, monkeypatch):
        """GIVEN WEB_CONCURRENCY is set (per environment in the env files)
        WHEN gunicorn loads its configuration
        THEN the explicit value is used
        """
        # GIVEN / WHEN
        workers = _load_worker_count(monkeypatch, WEB_CONCURRENCY="2")

        # THEN
        assert workers == 2

    @pytest.mark.parametrize("value", ["0", "-2"])
    def test_non_positive_worker_count_is_rejected(self, monkeypatch, value):
        """GIVEN WEB_CONCURRENCY=0 (or negative)
        WHEN gunicorn loads its configuration
        THEN it fails instead of starting a master with no worker
        """
        # GIVEN / WHEN / THEN
        with pytest.raises(ValueError, match="WEB_CONCURRENCY must be >= 1"):
            _load_worker_count(monkeypatch, WEB_CONCURRENCY=value)

    def test_non_numeric_worker_count_is_rejected(self, monkeypatch):
        """GIVEN WEB_CONCURRENCY is not an integer
        WHEN gunicorn loads its configuration
        THEN it fails with an explicit message
        """
        # GIVEN / WHEN / THEN
        with pytest.raises(ValueError, match="must be an integer"):
            _load_worker_count(monkeypatch, WEB_CONCURRENCY="two")

    def test_bind_and_worker_class_are_configured(self, monkeypatch):
        """GIVEN the configuration file
        WHEN it is loaded
        THEN the API binding and ASGI worker class are set
        """
        # GIVEN / WHEN
        module = _load_config(monkeypatch)

        # THEN
        assert module.bind == "0.0.0.0:80"
        # uvicorn_worker, not the deprecated uvicorn.workers module
        assert module.worker_class == "uvicorn_worker.UvicornWorker"


class TestDockerfileCmd:
    """The images must use the configuration file instead of a hardcoded -w."""

    @pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda path: path.name)
    def test_cmd_loads_the_gunicorn_config(self, dockerfile):
        """GIVEN an API image Dockerfile
        WHEN reading its CMD
        THEN gunicorn loads deployment/gunicorn_conf.py
        """
        # GIVEN / WHEN
        cmd = _cmd_from_dockerfile(dockerfile)

        # THEN
        assert cmd[0] == "gunicorn"
        assert "-c" in cmd
        assert cmd[cmd.index("-c") + 1] == "gunicorn_conf.py"
        assert "app.main:ipper" in cmd

    @pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda path: path.name)
    def test_cmd_does_not_hardcode_the_worker_count(self, dockerfile):
        """GIVEN an API image Dockerfile
        WHEN reading its CMD
        THEN no worker count and no bind/worker-class flag is hardcoded
        """
        # GIVEN / WHEN
        cmd = _cmd_from_dockerfile(dockerfile)

        # THEN
        assert "-w" not in cmd
        assert "--workers" not in cmd
        assert "-k" not in cmd
        assert "-b" not in cmd

    @pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda path: path.name)
    def test_gunicorn_config_is_copied_into_the_image(self, dockerfile):
        """GIVEN an API image Dockerfile
        WHEN reading its COPY instructions
        THEN the gunicorn configuration is present in the image
        """
        # GIVEN / WHEN
        content = dockerfile.read_text()

        # THEN
        assert "COPY deployment/gunicorn_conf.py gunicorn_conf.py" in content
