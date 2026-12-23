"""SQL write path of the referentiel tables, on a real database.

:class:`~app.services.referentiel_write_repository.ReferentielWriteRepository`
is the only writer of the data-diff applier: read the current state, upsert with
``ON CONFLICT DO UPDATE``, delete with ``RETURNING``. What is pinned here is
the SQL behaviour the applier relies on — not the applier's decisions, which are
tested in ``tests/integration/services/test_data_diff_external_drain.py``.

Every test runs in the ``integration_db_session`` savepoint and leaves no row
behind; the synthetic keys carry a ``ZZTEST`` prefix so a failure that leaks one
is recognisable.
"""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions.referentiel import (
    ReferentielWriteError,
    ReferentielWriteForbiddenError,
)
from app.services.data_diff.external import _to_geometry
from app.services.referentiel_write_repository import ReferentielWriteRepository


POINT_HEX = "0101000020E61000005ebef561bd01124069c878944a324640"
OTHER_POINT_HEX = "0101000020E6100000DB4FC6F830BB0A4057790261A7444740"
MULTIPOLYGON_HEX = (
    "0106000020e6100000010000000103000000010000000600000011f758fad0b51340"
    "a952c46f5c164740e3288aa1e6b5134059268acc6416474078edc15a6bb61340860dcc"
    "fc611647403181b63066b6134096c6ac096016474094f47a4155b61340ef7bd49b5916"
    "474011f758fad0b51340a952c46f5c164740"
)
ADRESSE_KEY = "ZZTEST_01004_0650_00029"
OTHER_KEY = "ZZTEST_01004_0650_00030"


async def seed_adresse(session: AsyncSession, key: str, **columns) -> None:
    values = {
        "numero": 29,
        "rep": None,
        "nom_voie": "Rue de la Paix",
        "code_postal": "01000",
        "code_insee": "01004",
        "nom_commune": "Bourg-en-Bresse",
        "nom_ld": None,
        "position": OTHER_POINT_HEX,
    } | columns
    await session.execute(
        text(
            "INSERT INTO referentiel_adresse (cle_interop_ban, numero, rep,"
            " nom_voie, code_postal, code_insee, nom_commune, nom_ld, position)"
            " VALUES (:key, :numero, :rep, :nom_voie, :code_postal, :code_insee,"
            " :nom_commune, :nom_ld,"
            " ST_GeomFromEWKB(decode(CAST(:position AS text), 'hex')))"
        ),
        {"key": key, **values},
    )


def adresse_row(key: str, **columns) -> dict:
    """A complete write row: the NOT NULL columns included.

    A partial row cannot be inserted — PostgreSQL validates NOT NULL on the
    *proposed* tuple before the conflict, even when the row already exists (see
    ``test_a_partial_upsert_still_needs_the_not_null_columns``).
    """
    return {
        "cle_interop_ban": key,
        "numero": 29,
        "nom_voie": "Rue de la Paix",
        "code_postal": "01000",
        "code_insee": "01004",
        "nom_commune": "Bourg-en-Bresse",
        "position": OTHER_POINT_HEX,
    } | columns


async def stored(session: AsyncSession, key: str) -> dict | None:
    rows = (
        (
            await session.execute(
                text(
                    "SELECT cle_interop_ban, numero, rep, nom_voie, code_postal,"
                    " code_insee, nom_commune, nom_ld"
                    " FROM referentiel_adresse WHERE cle_interop_ban = :key"
                ),
                {"key": key},
            )
        )
        .mappings()
        .all()
    )
    return dict(rows[0]) if rows else None


@pytest.fixture
def repository(integration_db_session: AsyncSession) -> ReferentielWriteRepository:
    return ReferentielWriteRepository(integration_db_session)


class TestThePort:
    async def test_an_unknown_table_is_a_caller_bug(self, repository):
        """GIVEN a table name the specs do not know
        WHEN rows are fetched from it
        THEN it raises ValueError."""
        with pytest.raises(ValueError):
            await repository.fetch_rows("inconnue", ("cle_interop_ban",), [], ())

    async def test_an_undeclared_column_is_refused(self, repository):
        """GIVEN a column the adresse spec does not declare
        WHEN rows are fetched with that column
        THEN it raises ValueError."""
        with pytest.raises(ValueError):
            await repository.fetch_rows(
                "adresse", ("cle_interop_ban",), [(ADRESSE_KEY,)], ("nope",)
            )

    async def test_a_composite_key_is_refused(self, repository):
        """GIVEN a two-column key
        WHEN rows are fetched by that key
        THEN it raises ValueError."""
        with pytest.raises(ValueError):
            await repository.fetch_rows(
                "adresse", ("cle_interop_ban", "numero"), [(ADRESSE_KEY, 1)], ()
            )


class TestFetchRows:
    async def test_it_returns_the_requested_columns_by_key(
        self, integration_db_session, repository
    ):
        """GIVEN two seeded addresses, one of them with a position
        WHEN three columns are fetched by those keys
        THEN both rows come back keyed by cle_interop_ban, with a hex geometry and no
        column that was not asked for."""
        await seed_adresse(integration_db_session, ADRESSE_KEY, position=POINT_HEX)
        await seed_adresse(integration_db_session, OTHER_KEY)

        rows = await repository.fetch_rows(
            "adresse",
            ("cle_interop_ban",),
            [(ADRESSE_KEY,), (OTHER_KEY,)],
            ("numero", "nom_voie", "position"),
        )

        assert set(rows) == {(ADRESSE_KEY,), (OTHER_KEY,)}
        row = rows[(ADRESSE_KEY,)]
        assert row["numero"] == 29
        assert row["nom_voie"] == "Rue de la Paix"
        # hex EWKB: the payload's own encoding, decodable by the applier's
        # comparison helpers
        assert _to_geometry(row["position"]).geom_type == "Point"
        assert row["position"] == POINT_HEX.lower()
        # no write-only column leaks into the answer
        assert "code_insee" not in row

    async def test_an_absent_key_is_simply_absent(
        self, integration_db_session, repository
    ):
        """GIVEN a key the table does not hold
        WHEN rows are fetched for it
        THEN the answer is empty.

        An update relies on this: "does not exist" is not an error."""
        rows = await repository.fetch_rows(
            "adresse", ("cle_interop_ban",), [("ZZTEST_absent",)], ("numero",)
        )

        assert rows == {}

    async def test_duplicate_keys_are_read_once(
        self, integration_db_session, repository
    ):
        """GIVEN the same key asked twice
        WHEN rows are fetched
        THEN it comes back once."""
        await seed_adresse(integration_db_session, ADRESSE_KEY)

        rows = await repository.fetch_rows(
            "adresse",
            ("cle_interop_ban",),
            [(ADRESSE_KEY,), (ADRESSE_KEY,)],
            ("numero",),
        )

        assert list(rows) == [(ADRESSE_KEY,)]

    async def test_an_empty_key_list_issues_no_query(
        self, integration_db_session, repository
    ):
        """GIVEN no key at all
        WHEN rows are fetched
        THEN the answer is empty."""
        assert (
            await repository.fetch_rows(
                "adresse", ("cle_interop_ban",), [], ("numero",)
            )
            == {}
        )

    async def test_a_missing_table_is_a_configuration_error(
        self, integration_db_session, repository
    ):
        """GIVEN a referentiel table renamed away
        WHEN rows are fetched from it
        THEN it raises the configuration error carrying ``42P01``, and the session is
        still usable afterwards."""
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse RENAME TO referentiel_adresse_off")
        )
        try:
            with pytest.raises(ReferentielWriteForbiddenError) as exc_info:
                await repository.fetch_rows(
                    "adresse", ("cle_interop_ban",), [(ADRESSE_KEY,)], ("numero",)
                )
        finally:
            await integration_db_session.rollback()
            # the session is usable again: the failed select did not wedge it
            assert (
                await repository.fetch_rows(
                    "adresse", ("cle_interop_ban",), [(ADRESSE_KEY,)], ("numero",)
                )
                == {}
            )

        assert exc_info.value.code == "42P01"


class TestUpsertRows:
    async def test_a_new_row_is_inserted(self, integration_db_session, repository):
        """GIVEN a key the table does not hold
        WHEN a complete row is upserted
        THEN the row is inserted with its values."""
        await repository.upsert_rows(
            "adresse",
            [
                {
                    "cle_interop_ban": ADRESSE_KEY,
                    "numero": 1,
                    "nom_voie": "Chemin de Fromenteau",
                    "code_postal": "03400",
                    "code_insee": "03286",
                    "nom_commune": "Toulon-sur-Allier",
                    "position": POINT_HEX,
                }
            ],
        )

        row = await stored(integration_db_session, ADRESSE_KEY)
        assert row["numero"] == 1
        assert row["nom_commune"] == "Toulon-sur-Allier"

    async def test_an_existing_row_is_updated_and_the_other_columns_kept(
        self, integration_db_session, repository
    ):
        """GIVEN an existing address row
        WHEN a row carrying two of its columns is upserted
        THEN those two change and the columns absent from the row are kept.

        ``ON CONFLICT DO UPDATE`` only writes the columns it was given."""
        await seed_adresse(integration_db_session, ADRESSE_KEY, nom_ld="Ancien nom")

        await repository.upsert_rows(
            "adresse",
            [adresse_row(ADRESSE_KEY, numero=30, position=POINT_HEX)],
        )

        row = await stored(integration_db_session, ADRESSE_KEY)
        assert row["numero"] == 30
        assert row["nom_voie"] == "Rue de la Paix"  # untouched
        assert row["nom_ld"] == "Ancien nom"  # absent from the row: untouched

    async def test_a_partial_upsert_still_needs_the_not_null_columns(
        self, integration_db_session, repository
    ):
        """GIVEN an existing address row and a row carrying only the key and the numero
        WHEN that partial row is upserted
        THEN ``23502`` is raised and the stored row is unchanged.

        The NOT NULL fill is still required. PostgreSQL
        evaluates the NOT NULL constraints on the proposed tuple *before* the
        conflict resolution, so even an update of an existing row fails
        (``23502``) when the row does not carry them. The applier fills them
        from the current row — that is what
        ``tests/integration/services/test_data_diff_external_drain.py``
        covers end to end."""
        await seed_adresse(integration_db_session, ADRESSE_KEY)

        with pytest.raises(ReferentielWriteError) as exc_info:
            await repository.upsert_rows(
                "adresse", [{"cle_interop_ban": ADRESSE_KEY, "numero": 30}]
            )

        assert exc_info.value.code == "23502"
        assert (await stored(integration_db_session, ADRESSE_KEY))["numero"] == 29

    async def test_several_rows_travel_in_one_statement(
        self, integration_db_session, repository
    ):
        """GIVEN two existing address rows
        WHEN both are upserted in one call
        THEN both are updated."""
        await seed_adresse(integration_db_session, ADRESSE_KEY)
        await seed_adresse(integration_db_session, OTHER_KEY)

        await repository.upsert_rows(
            "adresse",
            [adresse_row(ADRESSE_KEY, numero=30), adresse_row(OTHER_KEY, numero=31)],
        )

        assert (await stored(integration_db_session, ADRESSE_KEY))["numero"] == 30
        assert (await stored(integration_db_session, OTHER_KEY))["numero"] == 31

    async def test_a_group_above_the_bind_parameter_ceiling_is_split(
        self, integration_db_session, repository, monkeypatch
    ):
        """GIVEN a bind-parameter ceiling of ten and three rows that need more
        WHEN the rows are upserted
        THEN the group is split into several statements and all three rows land.

        The split must not change the outcome of the upsert."""
        from app.services import referentiel_write_repository as write_module

        # nine ``adresse`` columns: ten parameters allow a single row each
        monkeypatch.setattr(write_module, "MAX_BIND_PARAMETERS", 10)
        keys = [f"{ADRESSE_KEY}_{index}" for index in range(3)]

        await repository.upsert_rows(
            "adresse", [adresse_row(key, numero=30) for key in keys]
        )

        for key in keys:
            assert (await stored(integration_db_session, key))["numero"] == 30

    async def test_an_explicit_null_clears_the_column(
        self, integration_db_session, repository
    ):
        """GIVEN an existing row holding a nom_ld
        WHEN a row with an explicit null nom_ld is upserted
        THEN the column is cleared."""
        await seed_adresse(
            integration_db_session, ADRESSE_KEY, nom_ld="Ancien lieu-dit"
        )

        await repository.upsert_rows("adresse", [adresse_row(ADRESSE_KEY, nom_ld=None)])

        assert (await stored(integration_db_session, ADRESSE_KEY))["nom_ld"] is None

    async def test_a_null_geometry_is_written_as_null(
        self, integration_db_session, repository
    ):
        """GIVEN an rnb row with a position, an address list and no emprise
        WHEN it is upserted
        THEN the emprise is stored as NULL and the address list round-trips."""
        await repository.upsert_rows(
            "rnb",
            [
                {
                    "rnb_id": "ZZTESTRNB",
                    "position": POINT_HEX,
                    "cle_interop_ban": ["75115_8669_00001"],
                    "emprise": None,
                }
            ],
        )

        rows = (
            await repository.fetch_rows(
                "rnb",
                ("rnb_id",),
                [("ZZTESTRNB",)],
                ("cle_interop_ban", "hauteur", "emprise", "position"),
            )
        ).popitem()[1]
        assert rows["emprise"] is None
        assert rows["cle_interop_ban"] == ["75115_8669_00001"]

    async def test_the_array_column_round_trips(
        self, integration_db_session, repository
    ):
        """GIVEN an rnb row written with two addresses, a height and an outline
        WHEN a second row replaces the address list with an empty one
        THEN the list is empty, and the height and the outline are kept."""
        await repository.upsert_rows(
            "rnb",
            [
                {
                    "rnb_id": "ZZTESTRNB",
                    "position": POINT_HEX,
                    "cle_interop_ban": ["a", "b"],
                    "emprise": MULTIPOLYGON_HEX,
                    "hauteur": 1200,
                }
            ],
        )
        await repository.upsert_rows(
            "rnb",
            [
                {
                    "rnb_id": "ZZTESTRNB",
                    "position": POINT_HEX,
                    "cle_interop_ban": [],
                }
            ],
        )

        row = (
            await repository.fetch_rows(
                "rnb",
                ("rnb_id",),
                [("ZZTESTRNB",)],
                ("cle_interop_ban", "hauteur", "emprise"),
            )
        ).popitem()[1]
        assert row["cle_interop_ban"] == []
        assert row["hauteur"] == 1200
        assert _to_geometry(row["emprise"]).geom_type == "MultiPolygon"

    async def test_heterogeneous_rows_are_a_caller_bug(self, repository):
        """GIVEN two rows with different column sets in one call
        WHEN they are upserted
        THEN it raises ValueError.

        A heterogeneous ``VALUES`` list would silently write NULLs."""
        with pytest.raises(ValueError):
            await repository.upsert_rows(
                "adresse",
                [
                    {"cle_interop_ban": ADRESSE_KEY, "numero": 1},
                    {"cle_interop_ban": OTHER_KEY, "nom_voie": "Rue B"},
                ],
            )

    async def test_an_empty_row_list_does_nothing(self, repository):
        """GIVEN no row at all
        WHEN the upsert runs
        THEN nothing is written and nothing is raised."""
        await repository.upsert_rows("adresse", [])

    async def test_a_refused_row_does_not_abort_the_transaction(
        self, integration_db_session, repository
    ):
        """GIVEN a NOT NULL column and a partial row refused with ``23502``
        WHEN the next row is upserted on the same repository
        THEN that row is written, because the transaction survived.

        The savepoint is what lets the applier isolate the offender."""
        await seed_adresse(integration_db_session, ADRESSE_KEY, rep="A")
        await seed_adresse(integration_db_session, OTHER_KEY, rep="B")
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_adresse ALTER COLUMN rep SET NOT NULL")
        )

        with pytest.raises(ReferentielWriteError) as exc_info:
            # a partial row: the NOT NULL column is not carried
            await repository.upsert_rows(
                "adresse", [{"cle_interop_ban": ADRESSE_KEY, "numero": 30}]
            )

        assert exc_info.value.code == "23502"
        # the transaction survived, so the isolation pass can replay the others
        await repository.upsert_rows(
            "adresse", [adresse_row(OTHER_KEY, numero=30, rep="A")]
        )
        assert (await stored(integration_db_session, OTHER_KEY))["numero"] == 30


class TestDeleteRows:
    async def test_it_removes_the_keys_and_proves_it(
        self, integration_db_session, repository
    ):
        """GIVEN two existing address rows
        WHEN both keys are deleted
        THEN both rows are gone from the table."""
        await seed_adresse(integration_db_session, ADRESSE_KEY)
        await seed_adresse(integration_db_session, OTHER_KEY)

        await repository.delete_rows(
            "adresse", "cle_interop_ban", [ADRESSE_KEY, OTHER_KEY]
        )

        assert await stored(integration_db_session, ADRESSE_KEY) is None
        assert await stored(integration_db_session, OTHER_KEY) is None

    async def test_a_key_that_vanished_is_already_done(
        self, integration_db_session, repository
    ):
        """GIVEN one existing key and one that vanished
        WHEN both are deleted
        THEN the delete succeeds and the existing row is gone.

        The target state holds: the row is absent either way. A key that vanished
        between the state read and the delete (a concurrent reload, an operator's
        cleanup) must not fail the batch: failing there would roll the whole batch
        back, stop the run and fail the job for a delete that did what the event
        asked for."""
        await seed_adresse(integration_db_session, ADRESSE_KEY)

        await repository.delete_rows(
            "adresse", "cle_interop_ban", [ADRESSE_KEY, "ZZTEST_absent"]
        )

        assert await stored(integration_db_session, ADRESSE_KEY) is None

    async def test_a_key_nobody_asked_for_is_still_an_error(
        self, integration_db_session, repository, monkeypatch
    ):
        """GIVEN a delete statement whose RETURNING yields a key nobody asked for
        WHEN the delete runs
        THEN a write error without a SQLSTATE is raised.

        This is the replacement of PostgREST's ``max-affected`` guard: the
        ``RETURNING`` list is compared with the requested keys, and a row removed
        beyond the request means the filter matched more than asked — a
        key-encoding bug — which must stop the table."""
        from app.services import referentiel_write_repository as write_module

        await seed_adresse(integration_db_session, ADRESSE_KEY)
        await seed_adresse(integration_db_session, OTHER_KEY)
        monkeypatch.setattr(
            write_module,
            "_delete_statement",
            lambda table, key_column: text(
                "DELETE FROM referentiel_adresse WHERE TRUE RETURNING cle_interop_ban"
            ),
        )

        with pytest.raises(ReferentielWriteError) as exc_info:
            await repository.delete_rows("adresse", "cle_interop_ban", [ADRESSE_KEY])

        assert "unexpected" in str(exc_info.value)
        assert exc_info.value.code is None  # not a SQLSTATE: our own check

    async def test_an_empty_key_list_does_nothing(self, repository):
        """GIVEN no key at all
        WHEN the delete runs
        THEN nothing is removed and nothing is raised."""
        await repository.delete_rows("adresse", "cle_interop_ban", [])


class TestErrorMapping:
    """The SQLSTATE → exception table, against the real server."""

    async def test_a_missing_table_is_a_configuration_error(
        self, integration_db_session, repository
    ):
        """GIVEN a referentiel table renamed away
        WHEN a row is upserted into it
        THEN it raises the configuration error instead of the retryable one."""
        await integration_db_session.execute(
            text("ALTER TABLE referentiel_parcelle RENAME TO referentiel_parcelle_off")
        )
        try:
            with pytest.raises(ReferentielWriteForbiddenError):
                await repository.upsert_rows(
                    "parcelle",
                    [{"reference_cadastrale": "ZZTEST1", "emprise": None}],
                )
        finally:
            await integration_db_session.rollback()

    async def test_a_check_violation_is_a_permanent_error(
        self, integration_db_session, repository
    ):
        """GIVEN a CHECK constraint the row violates
        WHEN that row is upserted
        THEN the error carries ``23514``.

        ``23514`` is permanent *and* not row-level: isolate nothing, stop."""
        await integration_db_session.execute(
            text(
                "ALTER TABLE referentiel_adresse ADD CONSTRAINT"
                " zztest_numero CHECK (numero < 1000)"
            )
        )
        try:
            with pytest.raises(ReferentielWriteError) as exc_info:
                await repository.upsert_rows(
                    "adresse",
                    [
                        {
                            "cle_interop_ban": ADRESSE_KEY,
                            "numero": 5000,
                            "code_postal": "01000",
                            "code_insee": "01004",
                            "nom_commune": "Bourg-en-Bresse",
                        }
                    ],
                )
        finally:
            await integration_db_session.rollback()

        assert exc_info.value.code == "23514"
