"""Tests of the sample CLI: the command surface, its guard rails and its logs."""

from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner
import pytest

import app.cli.referentiel_sample as referentiel_sample_cli
from app.cli.referentiel_sample import (
    DEFAULT_CAP_MB,
    DEFAULT_OUTPUT,
    referentiel_sample,
    refresh_command,
)
import app.services.referentiel_sample as referentiel_sample_module
from app.services.referentiel_sample import (
    COMMUNE_AREA,
    DATASET_PATH,
    DEFAULT_SPARE_CAP_BYTES,
    RANK_BY_GEOJSON,
    AreaRank,
    RefreshOutcome,
    SampleKeys,
    database_label,
)


GOLDEN = "postgresql+psycopg://user:secret@db:5432/develop"
APP_DATABASE = "postgresql+psycopg://user:secret@this-env:5432/gis"
SOURCE = "postgresql+psycopg://user:secret@db:5432/referentiels"

#: A one-degree GeoJSON square around Saumur, as ``--geojson`` would receive it.
GEOJSON = (
    '{"type": "Feature", "properties": {},'
    ' "geometry": {"type": "Polygon", "coordinates":'
    " [[[-0.1085, 47.2530], [-0.1078, 47.2530], [-0.1078, 47.2535],"
    " [-0.1085, 47.2535], [-0.1085, 47.2530]]]}}"
)


def _keys() -> SampleKeys:
    return SampleKeys(
        parcelle_references=("49328000AA0001",),
        rnb_ids=("RNB49328SAMPLE1",),
        adresse_keys=("49328_0000_00001",),
        areas=(AreaRank(COMMUNE_AREA, "49328 Saumur", ("49328",), None, 2),),
        generated_at="2026-11-10T08:00:00+00:00",
        database="db/develop",
    )


def _outcome(
    *,
    keys_exported: bool = False,
    keys: SampleKeys | None = None,
    keys_path: Path | None = Path(".local/referentiel-sample/keys.json"),
    loaded: dict[str, int] | None = None,
    size_bytes: int = 2048,
) -> RefreshOutcome:
    """What the service hands back after a refresh, without touching a database."""
    return RefreshOutcome(
        keys=keys,
        keys_path=keys_path,
        keys_exported=keys_exported,
        coverage_path=Path(".local/referentiel-sample/coverage.json"),
        coverage={
            "mode": "fixtures",
            "counts": {"rnb": 1, "adresse": 2, "parcelle": 3},
            "artifact": {
                "file": "sample.dump",
                "size_bytes": size_bytes,
                "sha256": "ab",
            },
        },
        loaded=loaded,
    )


class _Service:
    """Stand-in for ``refresh_sample``: records its arguments, returns an outcome.

    Like the service, it reports a load when a target was named: a run asked to
    load always comes back with what landed, and a stub that loaded nothing
    would make the command say the opposite of what was asked.
    """

    #: What a load reports when a test does not say otherwise.
    LOADED = {"rnb": 1, "adresse": 2, "parcelle": 3}

    def __init__(self) -> None:
        self.arguments: dict = {}
        self.outcome: RefreshOutcome | None = None

    def __call__(self, **kwargs) -> RefreshOutcome:
        self.arguments = kwargs
        if self.outcome is not None:
            return self.outcome
        loaded = self.LOADED if kwargs.get("load_into_url") is not None else None
        return _outcome(loaded=loaded)


class _Settings:
    """Stand-in for the ``.env`` settings, counting how often they are read."""

    def __init__(self) -> None:
        self.reads = 0

    def __call__(self) -> SimpleNamespace:
        self.reads += 1
        return SimpleNamespace(database_url=APP_DATABASE)


@pytest.fixture
def service(monkeypatch) -> _Service:
    stub = _Service()
    monkeypatch.setattr(referentiel_sample_cli, "refresh_sample", stub)
    return stub


@pytest.fixture
def settings(monkeypatch) -> _Settings:
    stub = _Settings()
    monkeypatch.setattr(referentiel_sample_cli, "get_postgres_settings", stub)
    return stub


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    """Pin the environment the load guard reads.

    A test process declaring another environment would be refused before its
    prompt, and would then stop testing what it claims: the guard has its own
    tests, which patch the settings themselves.
    """
    monkeypatch.setattr(
        referentiel_sample_module,
        "get_settings",
        lambda: SimpleNamespace(environment="local"),
    )


def _refresh(*arguments: str):
    return CliRunner().invoke(refresh_command, list(arguments))


class TestRefreshCommand:
    def test_the_group_exposes_the_single_refresh_command(self):
        result = CliRunner().invoke(referentiel_sample, ["--help"])

        assert result.exit_code == 0
        assert "refresh" in result.output

    def test_refresh_documents_every_step_of_the_shape(self):
        result = CliRunner().invoke(refresh_command, ["--help"])

        assert result.exit_code == 0
        for option in (
            "--keys-from",
            "--source-url",
            "--output",
            "--coverage",
            "--load-into",
            "--load-into-app",
            "--keys",
            "--from-fixtures",
            "--from-dataset",
            "--cap-mb",
            "--rank-by",
            "--op",
            "--op-emprise",
            "--geojson",
            "--geojson-file",
            "--schema",
            "--pg-dump",
            "--pg-restore",
        ):
            assert option in result.output
        assert str(DEFAULT_OUTPUT) in result.output
        assert RANK_BY_GEOJSON in result.output

    def test_a_source_is_required_without_the_fixtures_mode(self):
        """WHEN no --source-url and no --from-fixtures
        THEN the command refuses, and names both ways out."""
        result = _refresh("--keys-from", GOLDEN, "--output", "sample.dump")

        assert result.exit_code == 1
        assert "--source-url" in result.output
        assert "--from-fixtures" in result.output

    def test_the_fixtures_mode_reads_no_key_set(self):
        """``--from-fixtures`` derives its rows from the application database:
        a saved key set would have nothing to say about it."""
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--keys",
            "keys.json",
            "--output",
            "sample.dump",
        )

        assert result.exit_code == 1
        assert "reads no key set" in result.output

    def test_a_missing_keys_file_is_named_before_anything_is_built(self, tmp_path):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--keys",
            str(tmp_path / "absent.json"),
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "absent.json" in result.output
        assert "refresh" in result.output

    @pytest.mark.parametrize("schema", ["public", "referentiel", "pg_catalog"])
    def test_a_schema_we_do_not_own_is_refused_before_any_work(self, schema: str):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--schema",
            schema,
            "--output",
            "sample.dump",
        )

        assert result.exit_code == 1
        assert "refusing to work in schema" in result.output

    def test_a_negative_cap_is_refused(self):
        result = _refresh(
            "--from-fixtures", "--keys-from", GOLDEN, "--cap-mb", "-5", "sample.dump"
        )

        assert result.exit_code == 2
        assert "is not in the range" in result.output


class TestDatasetMode:
    """``--from-dataset``: the committed dataset as a third kind of source."""

    def test_the_option_alone_reads_the_committed_dataset(
        self, service, settings, tmp_path: Path
    ):
        result = _refresh(
            "--from-dataset",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["from_dataset"] == DATASET_PATH
        assert service.arguments["from_fixtures"] is False

    def test_an_explicit_path_is_kept_as_it_is(self, service, settings, tmp_path: Path):
        other = tmp_path / "other.json"

        result = _refresh(
            "--from-dataset",
            str(other),
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["from_dataset"] == other

    @pytest.mark.parametrize(
        "options,message",
        [
            (("--from-fixtures",), "two sources"),
            (("--source-url", SOURCE), "its own source"),
            (("--op", "219400801"), "no geography to rank"),
            (("--no-op-emprise",), "no geography to rank"),
            # an explicit --rank-by ops asks for the default, which the mode
            # cannot get wrong; geojson asks for a drawn area
            (("--rank-by", RANK_BY_GEOJSON), "no geography to rank"),
            (("--geojson", GEOJSON), "committed as it stands"),
        ],
    )
    def test_the_dataset_refuses_what_it_cannot_use(
        self,
        service,
        settings,
        tmp_path: Path,
        options: tuple[str, ...],
        message: str,
    ):
        """WHEN the command is given a second source or a geography to rank
        THEN it refuses before anything is built, with the words of
        check_source_options — the one place those rules live."""
        result = _refresh(
            "--from-dataset",
            *options,
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert message in result.output
        assert service.arguments == {}

    @pytest.mark.parametrize("cap", ["10", str(DEFAULT_CAP_MB)])
    def test_a_cap_given_with_the_dataset_is_refused_by_the_command(
        self, service, settings, tmp_path: Path, cap: str
    ):
        """``--cap-mb`` typed at its default value is still an option the user
        gave: only the command can see that, the service receives bytes."""
        result = _refresh(
            "--from-dataset",
            "--cap-mb",
            cap,
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "no geography to cap" in result.output
        assert service.arguments == {}

    def test_a_cap_given_with_the_fixtures_is_refused_by_the_command(
        self, service, settings, tmp_path: Path
    ):
        result = _refresh(
            "--from-fixtures",
            "--cap-mb",
            "10",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "no geography to cap" in result.output
        assert service.arguments == {}


class TestLoadTarget:
    """Where the artifact goes: named on the command line, this environment, or nowhere."""

    def test_no_target_stops_at_the_artifact(self, service, settings, tmp_path: Path):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["load_into_url"] is None

    def test_the_app_flag_loads_into_this_environments_database(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN --load-into-app
        WHEN the keys are read from another (golden) database
        THEN the artifact still goes to the database of .env, not to the golden
        one."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--keys",
            str(tmp_path / "keys.json"),
            "--load-into-app",
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["load_into_url"] == APP_DATABASE
        assert settings.reads == 1

    def test_an_explicit_url_is_kept_as_it_is(self, service, settings, tmp_path: Path):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["load_into_url"] == SOURCE

    def test_the_two_targets_are_exclusive(self, service, settings, tmp_path: Path):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--load-into-app",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "exclusive" in result.output
        assert service.arguments == {}


class TestLoadGuardRails:
    """What stands between a load and the tables it replaces."""

    @staticmethod
    def _load(*arguments: str):
        return CliRunner().invoke(refresh_command, list(arguments))

    def test_a_load_names_its_target_and_asks_first(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN --load-into without --force
        WHEN the developer answers yes
        THEN the target database is named and the refresh runs."""
        result = CliRunner().invoke(
            refresh_command,
            [
                "--from-fixtures",
                "--keys-from",
                GOLDEN,
                "--load-into",
                SOURCE,
                "--output",
                str(tmp_path / "sample.dump"),
            ],
            input="y\n",
        )

        assert result.exit_code == 0, result.output
        assert "This replaces public.referentiel_* of db/referentiels" in result.output
        assert service.arguments["load_into_url"] == SOURCE

    def test_a_refused_confirmation_runs_no_step(
        self, service, settings, tmp_path: Path
    ):
        result = CliRunner().invoke(
            refresh_command,
            [
                "--from-fixtures",
                "--keys-from",
                GOLDEN,
                "--load-into",
                SOURCE,
                "--output",
                str(tmp_path / "sample.dump"),
            ],
            input="n\n",
        )

        assert result.exit_code == 1
        assert service.arguments == {}

    def test_force_skips_the_question(self, service, settings, tmp_path: Path):
        result = self._load(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "Continue?" not in result.output
        assert service.arguments["load_into_url"] == SOURCE

    def test_force_without_a_target_is_refused(self, service, settings, tmp_path: Path):
        """``--force`` answers the question of a load: with nothing to load it
        would answer nothing, and would be passed out of habit."""
        result = self._load(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--force" in result.output
        assert service.arguments == {}

    def test_stopping_at_the_artifact_asks_nothing(
        self, service, settings, tmp_path: Path
    ):
        result = self._load(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "Continue?" not in result.output

    def test_an_environment_serving_the_full_dataset_is_refused(
        self, service, settings, monkeypatch, tmp_path: Path
    ):
        """GIVEN ENVIRONMENT names an environment that serves the full dataset
        WHEN a refresh names a load target
        THEN nothing is built nor loaded, and the refusal names the target."""
        monkeypatch.setattr(
            referentiel_sample_module,
            "get_settings",
            lambda: SimpleNamespace(environment="ademe-production"),
        )

        result = self._load(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "db/referentiels" in result.output
        assert "does not run on a sample" in result.output
        assert service.arguments == {}

    @pytest.mark.parametrize(
        "options,message",
        [
            (("--from-fixtures", "--from-dataset"), "two sources"),
            (("--from-fixtures", "--op", "219400801"), "no geography to rank"),
            (("--from-fixtures", "--geojson", GEOJSON), "does not apply"),
            (("--from-fixtures", "--keys", "keys.json"), "reads no key set"),
            (("--from-dataset", "--keys", "keys.json"), "reads no key set"),
        ],
    )
    def test_an_impossible_source_is_refused_before_the_question(
        self,
        service,
        settings,
        tmp_path: Path,
        options: tuple[str, ...],
        message: str,
    ):
        """GIVEN a load target and options its source cannot use
        WHEN the refresh runs without --force
        THEN the refusal comes first: nobody is asked to approve replacing a
        database for a run that cannot happen."""
        result = CliRunner().invoke(
            refresh_command,
            [
                *options,
                "--keys-from",
                GOLDEN,
                "--load-into",
                SOURCE,
                "--output",
                str(tmp_path / "sample.dump"),
            ],
            input="y\n",
        )

        assert result.exit_code == 1
        assert message in result.output
        assert "Continue?" not in result.output
        assert service.arguments == {}

    def test_a_load_that_loaded_nothing_is_an_error(
        self, service, settings, tmp_path: Path
    ):
        """WHEN the service stops at the artifact although a target was named
        THEN the command reports the load that did not happen, instead of
        announcing a database that serves the tables."""
        service.outcome = _outcome(loaded=None)

        result = self._load(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "nothing was loaded into db/referentiels" in result.output
        assert "serves public.referentiel_*" not in result.output


class TestEnvironmentDefaults:
    """The ``DATABASE_*`` of .env are read only when the command needs them."""

    def test_both_urls_named_never_reads_the_database_settings(
        self, service, settings, tmp_path: Path
    ):
        """A release job that names every database runs from any machine."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--keys",
            str(tmp_path / "keys.json"),
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert settings.reads == 0

    def test_the_keys_default_to_the_database_of_env(
        self, service, settings, tmp_path: Path
    ):
        result = _refresh(
            "--from-fixtures",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["keys_from_url"] == APP_DATABASE

    def test_an_unreadable_environment_is_a_clean_error(
        self, service, monkeypatch, tmp_path: Path
    ):
        """WHEN .env carries no DATABASE_* at all
        THEN the command asks for the URLs instead of showing a traceback."""

        def _no_settings():
            from pydantic import ValidationError

            raise ValidationError.from_exception_data("PostgresSettings", [])

        monkeypatch.setattr(
            referentiel_sample_cli, "get_postgres_settings", _no_settings
        )

        result = _refresh("--from-fixtures", "--output", str(tmp_path / "sample.dump"))

        assert result.exit_code == 1
        assert "pass --keys-from and --load-into instead" in result.output


class TestSummary:
    """What the command announces once the refresh is over."""

    def test_an_exported_key_set_is_announced_with_its_counts(
        self, service, settings, tmp_path: Path
    ):
        service.outcome = _outcome(keys_exported=True, keys=_keys())

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "keys.json: 1 parcel references" in result.output
        assert "1 areas ranked by ops" in result.output
        assert "2.0 KiB" in result.output
        assert "rnb 1, adresse 2, parcelle 3" in result.output

    def test_a_reused_key_set_is_not_announced_as_written(
        self, service, settings, tmp_path: Path
    ):
        """WHEN the keys were read from --keys, THEN the summary does not claim
        to have written them."""
        service.outcome = _outcome(keys_exported=False, keys=_keys())

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "keys.json: " not in result.output

    def test_an_artifact_built_without_a_target_is_ready_to_travel(
        self, service, settings, tmp_path: Path
    ):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "the artifact is ready to be carried away" in result.output

    def test_a_loaded_artifact_names_the_database_that_serves_it(
        self, service, settings, tmp_path: Path
    ):
        service.outcome = _outcome(loaded={"rnb": 1, "adresse": 2, "parcelle": 3})

        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--load-into",
            SOURCE,
            "--force",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert "db/referentiels serves public.referentiel_*" in result.output


class TestGeographyRanking:
    """How the spare geography is chosen is passed through to the service."""

    def test_the_default_ranks_the_areas_by_ops(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN no --rank-by
        WHEN a refresh runs
        THEN the ranking is left to the service, which resolves the ops one: a
        reused key set has to be able to tell an option nobody gave from an
        explicit --rank-by ops, or every --keys run would warn about it."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["rank_by"] is None
        assert service.arguments["ops"] == ()
        assert service.arguments["op_emprise"] is True

    def test_a_list_of_ops_replaces_the_ranking(
        self, service, settings, tmp_path: Path
    ):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--op",
            "219400801",
            "--op",
            "219200466",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["ops"] == ("219400801", "219200466")

    def test_the_emprise_can_be_turned_off(self, service, settings, tmp_path: Path):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--no-op-emprise",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["op_emprise"] is False

    @pytest.mark.parametrize(
        "arguments",
        [
            ("--op", "219400801"),
            ("--no-op-emprise",),
        ],
    )
    def test_the_ranking_switches_are_refused_in_the_fixtures_mode(
        self, service, settings, tmp_path: Path, arguments: tuple[str, ...]
    ):
        """The fixtures dataset has no golden database to rank: a switch that
        cannot apply is an error, not something silently dropped."""
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--output",
            str(tmp_path / "sample.dump"),
            *arguments,
        )

        assert result.exit_code == 1
        assert "do not apply to --from-fixtures" in result.output
        assert service.arguments == {}

    def test_the_ops_ranking_is_accepted_in_the_fixtures_mode(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN --from-fixtures and an explicit --rank-by ops
        WHEN the refresh runs
        THEN it is accepted: that is the default ranking, and asking for it is
        not asking for something the fixtures mode cannot do."""
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--rank-by",
            "ops",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["from_fixtures"] is True

    def test_an_unknown_ranking_is_refused_by_click(self, settings):
        result = _refresh("--rank-by", "departements", "--from-fixtures")

        assert result.exit_code == 2
        assert "departements" in result.output


class TestGeoJSONGeography:
    """The third approach: a drawn area, taken whole and without a cap."""

    def test_an_inline_filter_sets_the_geography(self, service, settings, tmp_path):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["rank_by"] == RANK_BY_GEOJSON
        assert service.arguments["geojson"].label == "inline --geojson"
        assert service.arguments["geojson"].geometry["type"] == "Polygon"

    def test_a_filter_file_is_read_and_labelled_with_its_name(
        self, service, settings, tmp_path
    ):
        path = tmp_path / "region-ile-de-france.geojson"
        path.write_text(GEOJSON, encoding="utf-8")

        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson-file",
            str(path),
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["geojson"].label == path.name
        assert service.arguments["rank_by"] == RANK_BY_GEOJSON

    def test_the_filter_ignores_the_cap(self, service, settings, tmp_path):
        """GIVEN a filter and no --cap-mb
        WHEN the refresh runs
        THEN the service is told there is no cap at all: the approach takes
        everything it covers."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["cap_bytes"] is None

    def test_an_explicit_cap_is_refused_rather_than_dropped(
        self, service, settings, tmp_path
    ):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            "--cap-mb",
            "10",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--cap-mb does not apply" in result.output
        assert service.arguments == {}

    def test_an_explicit_cap_equal_to_the_default_is_refused_too(
        self, service, settings, tmp_path
    ):
        """GIVEN --cap-mb 1024, the default, spelled out
        WHEN a filter is given
        THEN it is refused: the user typed it, so dropping it in silence is
        exactly what "--cap-mb does not apply" exists to prevent."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            "--cap-mb",
            str(DEFAULT_CAP_MB),
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--cap-mb does not apply" in result.output
        assert service.arguments == {}

    def test_a_filter_on_top_of_a_key_set_is_refused(self, service, settings, tmp_path):
        """GIVEN --keys and a filter
        WHEN the refresh runs
        THEN it refuses: a key set carries its own geography, and building the
        capped one while the user asked for a region is the silent-wrong-
        geography case."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--keys",
            str(tmp_path / "keys.json"),
            "--geojson",
            GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "reuses the geography of the key set" in result.output
        assert service.arguments == {}

    def test_the_two_spellings_are_exclusive(self, service, settings, tmp_path):
        path = tmp_path / "region.geojson"
        path.write_text(GEOJSON, encoding="utf-8")

        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            "--geojson-file",
            str(path),
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "exclusive" in result.output
        assert service.arguments == {}

    def test_a_missing_filter_file_fails_before_any_database(
        self, service, settings, tmp_path
    ):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson-file",
            str(tmp_path / "absent.geojson"),
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "absent.geojson" in result.output
        assert service.arguments == {}

    def test_an_inline_payload_that_is_not_json_is_a_clean_error(
        self, service, settings, tmp_path
    ):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            "{not json",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "not valid JSON" in result.output
        assert service.arguments == {}

    def test_the_geojson_ranking_with_a_key_set_names_the_way_out(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN --keys and --rank-by geojson
        WHEN the refresh runs
        THEN the message says the key set carries the geography: pointing at
        --geojson would be a dead end, since a filter is refused with --keys."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--keys",
            str(tmp_path / "keys.json"),
            "--rank-by",
            RANK_BY_GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--keys takes the geography of the key set" in result.output
        assert service.arguments == {}

    def test_the_geojson_ranking_needs_a_filter(self, service, settings, tmp_path):
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--rank-by",
            RANK_BY_GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--geojson" in result.output
        assert service.arguments == {}

    @pytest.mark.parametrize(
        "arguments",
        [
            ("--op", "219400801"),
            ("--no-op-emprise",),
        ],
    )
    def test_the_ranking_switches_are_refused_with_a_filter(
        self, service, settings, tmp_path, arguments: tuple[str, ...]
    ):
        """GIVEN a filter and a switch that picks organismes publics
        WHEN the refresh runs
        THEN it refuses: the filter is the whole geography, and a switch that
        cannot apply must not be dropped in silence."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--geojson",
            GEOJSON,
            *arguments,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "geojson filter replaces the geography" in result.output
        assert service.arguments == {}

    def test_the_fixtures_mode_refuses_a_filter(self, service, settings, tmp_path):
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--geojson",
            GEOJSON,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "does not apply to --from-fixtures" in result.output
        assert service.arguments == {}


class TestCapOption:
    def test_the_cap_of_the_geography_is_given_to_the_service_in_bytes(
        self, service, settings, tmp_path: Path
    ):
        """``--cap-mb`` is a MiB count: the service works in bytes."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--cap-mb",
            "2",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["cap_bytes"] == 2 * 1024**2

    def test_the_absent_cap_is_the_default_one_and_not_no_cap(
        self, service, settings, tmp_path: Path
    ):
        """GIVEN no --cap-mb
        WHEN a refresh ranks its geography by ops
        THEN the 1 GiB default is passed: ``None`` means *uncapped* all the way
        down (the geojson geography), so an absent option must not be mistaken
        for it — that would silently uncap every other build."""
        result = _refresh(
            "--keys-from",
            GOLDEN,
            "--source-url",
            SOURCE,
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 0, result.output
        assert service.arguments["cap_bytes"] == DEFAULT_SPARE_CAP_BYTES

    def test_the_cap_is_refused_in_the_fixtures_mode(
        self, service, settings, tmp_path: Path
    ):
        """The fixtures dataset is the closure of the app rows: a cap has
        nothing to bite on there, and a switch that cannot apply is an error."""
        result = _refresh(
            "--from-fixtures",
            "--keys-from",
            GOLDEN,
            "--cap-mb",
            "2",
            "--output",
            str(tmp_path / "sample.dump"),
        )

        assert result.exit_code == 1
        assert "--cap-mb does not apply to --from-fixtures" in result.output
        assert service.arguments == {}


class TestDatabaseLabel:
    @pytest.mark.parametrize(
        "url",
        [
            "postgresql+psycopg://user:secret@db:5432/gis",
            "postgresql://user:secret@db:5432/gis",
        ],
    )
    def test_labels_never_show_the_credentials(self, url: str):
        label = database_label(url)

        assert label == "db/gis"
        assert "secret" not in label
