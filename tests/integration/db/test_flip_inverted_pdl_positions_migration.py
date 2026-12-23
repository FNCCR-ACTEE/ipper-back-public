"""Integration tests for the migration that swaps back inverted PDL positions.

The update runs on a scratch table created inside the test transaction, so the
PDL rows of the test database stay untouched.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa


MIGRATION_PATH = next(
    Path("app/migrations/versions").glob("*_flip_inverted_pdl_positions.py")
)
SCRATCH_TABLE = "tmp_pdl_position_scratch"

# (label, longitude, latitude) as stored in the scratch table
PARIS_INVERTED = ("paris_inverted", 48.8566, 2.3522)
PARIS = ("paris", 2.3522, 48.8566)
MAYOTTE = ("mayotte", 45.1662, -12.8275)
REUNION = ("reunion", 55.4504, -20.8789)


def _load_migration():
    spec = importlib.util.spec_from_file_location("flip_migration", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _create_scratch_table(connection: sa.Connection) -> None:
    connection.execute(
        sa.text(
            f"CREATE TABLE {SCRATCH_TABLE} "
            "(label text PRIMARY KEY, position geometry(POINT, 4326))"
        )
    )
    for label, longitude, latitude in (PARIS_INVERTED, PARIS, MAYOTTE, REUNION):
        connection.execute(
            sa.text(
                f"INSERT INTO {SCRATCH_TABLE} (label, position) "
                "VALUES (:label, ST_SetSRID(ST_MakePoint(:lon, :lat), 4326))"
            ),
            {"label": label, "lon": longitude, "lat": latitude},
        )
    connection.execute(
        sa.text(f"INSERT INTO {SCRATCH_TABLE} (label, position) VALUES ('none', NULL)")
    )


def _positions(connection: sa.Connection) -> dict[str, tuple[float, float] | None]:
    rows = connection.execute(
        sa.text(f"SELECT label, ST_X(position), ST_Y(position) FROM {SCRATCH_TABLE}")
    )
    return {
        label: None if longitude is None else (longitude, latitude)
        for label, longitude, latitude in rows
    }


@pytest.fixture
async def scratch_connection(integration_engine):
    async with integration_engine.connect() as conn:
        transaction = await conn.begin()
        await conn.run_sync(_create_scratch_table)
        try:
            yield conn
        finally:
            await transaction.rollback()


class TestFlipInvertedPositions:
    async def test_swaps_only_positions_stored_as_lat_lon(self, scratch_connection):
        # GIVEN an inverted Paris point, correct points in Paris, Mayotte and
        # La Réunion, and a PDL without position
        migration = _load_migration()

        # WHEN the inverted positions are swapped back
        await scratch_connection.run_sync(
            migration.flip_inverted_positions, SCRATCH_TABLE
        )

        # THEN only the inverted point changes, the others are untouched
        assert await scratch_connection.run_sync(_positions) == {
            "paris_inverted": (2.3522, 48.8566),
            "paris": (2.3522, 48.8566),
            "mayotte": (45.1662, -12.8275),
            "reunion": (55.4504, -20.8789),
            "none": None,
        }

    async def test_second_run_changes_nothing(self, scratch_connection):
        # GIVEN positions already swapped back once
        migration = _load_migration()
        await scratch_connection.run_sync(
            migration.flip_inverted_positions, SCRATCH_TABLE
        )
        after_first_run = await scratch_connection.run_sync(_positions)

        # WHEN the migration runs again
        await scratch_connection.run_sync(
            migration.flip_inverted_positions, SCRATCH_TABLE
        )

        # THEN no position moves
        assert await scratch_connection.run_sync(_positions) == after_first_run
