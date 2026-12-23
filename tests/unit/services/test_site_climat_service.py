"""Unit tests for the queueing of the per-site climatic refresh."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from procrastinate.exceptions import AlreadyEnqueued

from app.services.site_climat import (
    queue_pdl_sites_climat_refresh,
    queue_site_climat_refresh,
)


_MODULE = "app.services.site_climat"


def _task(defer: AsyncMock):
    task = MagicMock()
    task.configure.return_value.defer_async = defer
    return task


async def test_queue_defers_a_relocation_by_default():
    """GIVEN the task connector
    WHEN a site refresh is queued
    THEN the job relocates, under the relocation queueing key and the site lock."""
    site_id = uuid4()
    defer = AsyncMock()
    with patch(f"{_MODULE}.refresh_site_climat", _task(defer)) as task:
        assert await queue_site_climat_refresh(site_id) is True
    configure = task.configure.call_args.kwargs
    assert configure["lock"] == f"site-climat-{site_id}"
    assert configure["queueing_lock"] == f"site-climat-{site_id}"
    defer.assert_awaited_once_with(site_id=str(site_id), relocate=True)


async def test_queue_defers_a_factors_only_refresh_under_its_own_key():
    """GIVEN the task connector
    WHEN a factors-only refresh is queued
    THEN the job does not relocate and has its own queueing key."""
    site_id = uuid4()
    defer = AsyncMock()
    with patch(f"{_MODULE}.refresh_site_climat", _task(defer)) as task:
        assert await queue_site_climat_refresh(site_id, relocate=False) is True
    configure = task.configure.call_args.kwargs
    assert configure["lock"] == f"site-climat-{site_id}"
    assert configure["queueing_lock"] == f"site-climat-facteurs-{site_id}"
    defer.assert_awaited_once_with(site_id=str(site_id), relocate=False)


async def test_queue_reports_an_already_queued_refresh():
    """GIVEN a refresh of the same kind already waiting
    WHEN another one is queued
    THEN it is skipped and reported as not queued."""
    with patch(
        f"{_MODULE}.refresh_site_climat", _task(AsyncMock(side_effect=AlreadyEnqueued))
    ):
        assert await queue_site_climat_refresh(uuid4()) is False


async def test_consumption_write_queues_factors_only_for_every_site_of_the_pdl():
    """GIVEN a PDL distributed on two sites
    WHEN its consumption refresh is queued
    THEN each site gets a factors-only refresh."""
    sites = [uuid4(), uuid4()]
    session = AsyncMock()
    session.execute.return_value = MagicMock(scalars=MagicMock(return_value=sites))
    with patch(
        f"{_MODULE}.queue_site_climat_refresh", AsyncMock(return_value=True)
    ) as queue:
        assert await queue_pdl_sites_climat_refresh(session, uuid4()) == 2
    assert sorted(call.args[0] for call in queue.await_args_list) == sorted(sites)
    assert all(call.kwargs == {"relocate": False} for call in queue.await_args_list)
