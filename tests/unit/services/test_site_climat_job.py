"""Unit tests of the lock keys of the climatic refresh jobs and of the
pending-job lookup."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from app.services.site_climat_job import (
    site_climat_lock,
    site_climat_queueing_lock,
    sites_en_recalcul,
)


def test_locks_separate_the_two_kinds_but_share_the_execution():
    """GIVEN a site
    WHEN the lock keys are derived
    THEN each kind has its own queueing key and both share the execution lock."""
    site_id = uuid4()
    assert site_climat_queueing_lock(site_id, relocate=True) != (
        site_climat_queueing_lock(site_id, relocate=False)
    )
    assert site_climat_lock(site_id) == f"site-climat-{site_id}"


async def test_no_site_means_no_query():
    """GIVEN no site id
    WHEN the pending jobs are looked up
    THEN nothing is asked to the database and the result is empty."""
    db = AsyncMock()
    assert await sites_en_recalcul(db, []) == set()
    db.execute.assert_not_awaited()


async def test_lookup_asks_for_both_kinds_of_every_site_once():
    """GIVEN two sites, one of them given twice
    WHEN the pending jobs are looked up
    THEN one query binds the execution lock of each site and the queueing
    locks of both kinds, and the sites found are returned."""
    a, b = uuid4(), uuid4()
    result = MagicMock()
    result.all.return_value = [(a,)]
    db = AsyncMock()
    db.execute.return_value = result

    found = await sites_en_recalcul(db, [a, b, a])

    assert found == {a}
    db.execute.assert_awaited_once()
    params = db.execute.await_args.args[1]
    assert params["locks"] == [site_climat_lock(a), site_climat_lock(b)]
    assert params["queueing_locks"] == [
        site_climat_queueing_lock(a, relocate=True),
        site_climat_queueing_lock(a, relocate=False),
        site_climat_queueing_lock(b, relocate=True),
        site_climat_queueing_lock(b, relocate=False),
    ]
