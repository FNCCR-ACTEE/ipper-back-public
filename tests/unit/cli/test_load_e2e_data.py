"""Tests of the e2e seed command: its steps, their order, and its guard rails.

The three steps are stubbed: what is pinned here is that a seed runs the app
fixtures, then the users, then the referentiel dataset — in that order, on the
database of the environment — and that it refuses an environment that serves the
full dataset before writing anything.
"""

from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner
from pydantic import ValidationError
import pytest

import app.cli.load_e2e_data as load_e2e_data_cli
from app.cli.load_e2e_data import load_e2e_data
import app.services.referentiel_sample as referentiel_sample_module
from app.services.referentiel_sample import DATASET_PATH, ReferentielSampleError


APP_DATABASE = "postgresql+psycopg://user:secret@this-env:5432/gis"


class _Recorder:
    """Record the steps of a seed, in order, without touching a database."""

    def __init__(self) -> None:
        self.steps: list[tuple[str, dict]] = []

    def names(self) -> list[str]:
        return [name for name, _ in self.steps]

    def arguments(self, name: str) -> dict:
        return next(kwargs for called, kwargs in self.steps if called == name)


@pytest.fixture
def seed(monkeypatch) -> _Recorder:
    recorder = _Recorder()

    async def _fixtures(*, e2e: bool) -> None:
        recorder.steps.append(("fixtures", {"e2e": e2e}))

    async def _users(mode: str) -> None:
        recorder.steps.append(("users", {"mode": mode}))

    def _refresh(**kwargs):
        recorder.steps.append(("dataset", kwargs))
        return SimpleNamespace(loaded={"rnb": 9, "adresse": 5, "parcelle": 3})

    monkeypatch.setattr(load_e2e_data_cli, "run_load_dev_data", _fixtures)
    monkeypatch.setattr(load_e2e_data_cli, "load_users", _users)
    monkeypatch.setattr(load_e2e_data_cli, "refresh_sample", _refresh)
    monkeypatch.setattr(
        load_e2e_data_cli,
        "get_postgres_settings",
        lambda: SimpleNamespace(database_url=APP_DATABASE),
    )
    # the environment of a test run: the load guard reads it, and a unit test
    # must not depend on the .env of the machine it runs on
    monkeypatch.setattr(
        referentiel_sample_module,
        "get_settings",
        lambda: SimpleNamespace(environment="e2e"),
    )
    return recorder


def _seed(*arguments: str, answer: str | None = None):
    return CliRunner().invoke(load_e2e_data, list(arguments), input=answer)


class TestSeed:
    def test_the_steps_run_in_the_order_the_stack_needs(self, seed: _Recorder):
        """GIVEN an e2e environment
        WHEN the seed runs with --force
        THEN the app fixtures, the users and the dataset land in that order, on
        the database of the environment."""
        result = _seed("--force")

        assert result.exit_code == 0, result.output
        assert seed.names() == ["fixtures", "users", "dataset"]
        assert seed.arguments("fixtures") == {"e2e": True}
        assert seed.arguments("users") == {"mode": "update"}
        assert seed.arguments("dataset")["load_into_url"] == APP_DATABASE
        assert seed.arguments("dataset")["from_dataset"] == DATASET_PATH
        assert seed.arguments("dataset")["keys_from_url"] == APP_DATABASE

    def test_it_announces_what_the_merged_tables_hold(self, seed: _Recorder):
        result = _seed("--force")

        assert result.exit_code == 0, result.output
        assert "rnb 9, adresse 5, parcelle 3" in result.output

    def test_an_explicit_dataset_and_output_are_kept(
        self, seed: _Recorder, tmp_path: Path
    ):
        other = tmp_path / "other.json"

        result = _seed(
            "--force", "--dataset", str(other), "--output", str(tmp_path / "x.dump")
        )

        assert result.exit_code == 0, result.output
        assert seed.arguments("dataset")["from_dataset"] == other
        assert seed.arguments("dataset")["output"] == tmp_path / "x.dump"


class TestGuardRails:
    def test_without_force_the_target_is_named_and_the_run_aborts(
        self, seed: _Recorder
    ):
        """A hand-run seed names what it replaces, and writes nothing until the
        question is answered."""
        result = _seed(answer="n\n")

        assert result.exit_code == 1
        assert "this-env/gis" in result.output
        assert "replaces public.referentiel_*" in result.output
        assert seed.steps == []

    def test_an_environment_serving_the_full_dataset_is_refused(
        self, seed: _Recorder, monkeypatch
    ):
        monkeypatch.setattr(
            referentiel_sample_module,
            "get_settings",
            lambda: SimpleNamespace(environment="ademe-production"),
        )

        result = _seed("--force")

        assert result.exit_code == 1
        assert "does not run on a sample" in result.output
        assert seed.steps == []

    def test_an_unreadable_environment_is_a_clean_error(
        self, seed: _Recorder, monkeypatch
    ):
        """WHEN .env carries no DATABASE_* at all
        THEN the command says so instead of showing a traceback."""

        def _no_settings():
            raise ValidationError.from_exception_data("PostgresSettings", [])

        monkeypatch.setattr(load_e2e_data_cli, "get_postgres_settings", _no_settings)

        result = _seed("--force")

        assert result.exit_code == 1
        assert "the DATABASE_* of .env are incomplete" in result.output
        assert seed.steps == []

    def test_a_malformed_dataset_stops_the_seed(
        self, seed: _Recorder, monkeypatch, tmp_path: Path
    ):
        """WHEN the dataset cannot be read
        THEN the refusal is the command's, not a traceback."""

        def _refuse(**_kwargs):
            raise ReferentielSampleError("dataset.json: not valid JSON")

        monkeypatch.setattr(load_e2e_data_cli, "refresh_sample", _refuse)

        result = _seed("--force")

        assert result.exit_code == 1
        assert "not valid JSON" in result.output

    def test_a_refresh_that_loads_nothing_stops_the_seed(
        self, seed: _Recorder, monkeypatch
    ):
        """WHEN the refresh stops at the artifact instead of loading it
        THEN the seed reports the load that did not happen, rather than
        announcing a database that serves the tables."""

        def _build_only(**_kwargs):
            return SimpleNamespace(loaded=None)

        monkeypatch.setattr(load_e2e_data_cli, "refresh_sample", _build_only)

        result = _seed("--force")

        assert result.exit_code == 1
        assert "nothing was loaded into this-env/gis" in result.output
        assert "referentiel_* was not replaced" in result.output
