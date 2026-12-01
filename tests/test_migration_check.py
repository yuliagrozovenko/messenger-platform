"""Lifecycle controls with an inert connection and a controlled worker task."""

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from messenger_platform_api import migration_check


URL = "postgresql+asyncpg://synthetic_owner@127.0.0.1/check_only"


@pytest.mark.asyncio
@pytest.mark.parametrize("worker_fails", [False, True], ids=["normal_return", "operation_error"])
async def test_repeated_caller_cancellation_waits_for_the_original_worker(monkeypatch, worker_fails):
    started, release = asyncio.Event(), asyncio.Event()
    workers = []

    async def run_check(url):
        assert url == URL
        workers.append(asyncio.current_task())
        started.set()
        await release.wait()
        if worker_fails:
            raise RuntimeError("synthetic comparison failure")
        return 0

    monkeypatch.setattr(migration_check, "_run_check", run_check)
    caller = asyncio.create_task(migration_check.check_schema(URL))
    try:
        await asyncio.wait_for(started.wait(), 5)
        for reason in ("first cancellation", "second cancellation"):
            assert caller.cancel(reason)
            await asyncio.sleep(0)
            assert not caller.done()
            assert len(workers) == 1 and not workers[0].done()

        release.set()
        with pytest.raises(asyncio.CancelledError) as caught:
            await caller

        assert caught.value.args == ("first cancellation",)
        assert len(workers) == 1 and workers[0].done() and not workers[0].cancelled()
    finally:
        release.set()
        await asyncio.gather(caller, *workers, return_exceptions=True)


class CheckConnection:
    def __init__(self, events):
        self.events = events
        self.invalidated = False
        self.sync_connection = object()

    async def begin(self):
        return None

    async def exec_driver_sql(self, statement):
        return SimpleNamespace(close=lambda: None)

    async def run_sync(self, compare, *args):
        return compare(self.sync_connection, *args)

    async def rollback(self):
        self.events.append("rollback")

    async def invalidate(self):
        self.invalidated = True
        self.events.append("invalidate")

    async def close(self):
        self.events.append(("close", self.invalidated))


@pytest.fixture
def transport(monkeypatch):
    events = []
    connection = CheckConnection(events)

    async def connect():
        events.append("connect")
        return connection

    async def dispose():
        events.append("dispose")

    engine = SimpleNamespace(url=SimpleNamespace(database="check_only", username="synthetic_owner"),
        connect=connect, dispose=dispose)
    factory = Mock(return_value=engine)
    monkeypatch.setattr(migration_check, "sa_asyncio", SimpleNamespace(create_async_engine=factory))
    return SimpleNamespace(connection=connection, events=events, factory=factory)


@pytest.mark.asyncio
async def test_comparison_failure_discards_connection_before_close_without_rollback(monkeypatch, transport):
    failure = RuntimeError("synthetic comparison failure")

    def fail(connection, _url, _deadline):
        assert connection is transport.connection.sync_connection
        transport.events.append("comparison failed")
        raise failure

    monkeypatch.setattr(migration_check, "_compare", fail)
    with pytest.raises(RuntimeError) as caught:
        await migration_check.check_schema(URL)

    assert caught.value is failure
    assert transport.events == ["connect", "comparison failed", "invalidate", ("close", True), "dispose"]
    transport.factory.assert_called_once()


class CheckResult:
    def __init__(self, events, label, rows):
        self.events, self.label, self.rows = events, label, rows

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.close()

    def close(self):
        self.events.append(self.label)

    def one(self):
        return self.rows[0]

    def scalars(self):
        return self

    def all(self):
        return self.rows


@pytest.mark.asyncio
async def test_unsupported_head_finalizes_known_read_only_connection_before_return(monkeypatch, transport):
    identity = CheckResult(transport.events, "identity closed",
        [("check_only", "synthetic_owner", "synthetic_owner", 42, True)])
    versions = CheckResult(transport.events, "heads closed", ["0029"])
    transport.connection.sync_connection = SimpleNamespace(
        exec_driver_sql=Mock(side_effect=[identity, versions]))
    comparator = Mock(side_effect=AssertionError("unsupported head reached comparison"))
    monkeypatch.setattr(migration_check, "ReadOnlySchemaComparison", comparator)

    assert await migration_check.check_schema(URL) is None

    comparator.assert_not_called()
    assert transport.events == ["connect", "identity closed", "heads closed", "rollback", ("close", False), "dispose"]
