"""No-I/O fake coverage for the caller-owned observation boundary."""

import asyncio
from copy import deepcopy
import hashlib

import pytest

import media_scan_catalogue_capture as capture


class FakeConnection:
    def __init__(self, events, *, bad_head=False, nonempty=False):
        self.events = events
        self.bad_head = bad_head
        self.nonempty = nonempty

    def is_in_transaction(self):
        return True

    async def fetch(self, query):
        self.events.append(("fetch", query))
        if query == capture._HEAD_SQL:
            return [{"version_num": "0030" if self.bad_head else "0031"}]
        if query == capture._TABLES_SQL:
            return [{"relname": name} for name in sorted(
                ["table_" + str(index) for index in range(97)] + list(capture._SCANNER_TABLES))]
        if query.startswith("SELECT to_jsonb(t)::text AS body"):
            return []
        raise AssertionError("unexpected fake query")

    async def fetchval(self, query):
        self.events.append(("fetchval", query))
        return 1 if self.nonempty else 0

    async def close(self):
        raise AssertionError("caller-owned connection must not be closed")

    async def execute(self, query):
        raise AssertionError("transaction control and DDL are forbidden")


class FakeCollector:
    def __init__(self, events, *, read_only="on", changed=False):
        self.events = events
        self.changed = changed
        self.scopes = 0
        self.scope = {"database_name": "owned_clone", "administrator": "postgres", "backend_pid": 50,
            "isolation": "repeatable read", "read_only": read_only, "schemas": ["pg_catalog", "public"],
            "snapshot": "10:11:", "virtual_xids": ["5/10"], "database_oid": 100,
            "statement_ms": 2000, "lock_ms": 1000, "encoding": "UTF8", "timezone": "UTC"}

    async def _scope(self, connection, administrator, expected_database):
        self.events.append(("scope", None))
        self.scopes += 1
        if self.changed and self.scopes == 2:
            # Deliberately mutate the same object to check that the first scope
            # was retained independently, rather than compared by alias.
            self.scope["virtual_xids"][0] = "5/11"
        return self.scope

    async def storage_protections(self, connection, roles, **kwargs):
        self.events.append(("local", None))
        return {"schema_head": "0031", "source": "fake"}

    async def shared_scope(self, connection, roles, **kwargs):
        self.events.append(("shared", None))
        return {"source": "fake"}


def baseline():
    empty_digest = hashlib.sha256(b"").hexdigest()
    return {"table_" + str(index): (0, empty_digest) for index in range(97)}


def install_fake_policy(monkeypatch, events):
    async def supplement(connection, **kwargs):
        events.append(("supplement", None))
        return {"source": "fake"}

    def validate(local, shared, extra, **kwargs):
        events.append(("validate", None))
        assert kwargs["database_oid"] == 100

    monkeypatch.setattr(capture, "capture_scanner_installation_supplement", supplement)
    monkeypatch.setattr(capture, "validate_scanner_installation_evidence", validate)


def test_fake_success_is_unqualified_and_does_not_control_connection(monkeypatch):
    async def exercise():
        events = []
        install_fake_policy(monkeypatch, events)
        connection, collector = FakeConnection(events), FakeCollector(events)
        result = await capture.capture_validated_catalogue(connection, collector, administrator="postgres",
            expected_database="owned_clone", deadline=asyncio.get_running_loop().time() + 20,
            old_fingerprints=baseline())
        assert result["proof"]["qualified"] is False
        assert result["proof"]["transaction_commit_ack"] is result["proof"]["normal_close_ack"] is False
        assert len(result["proof"]["old_fingerprints"]) == 97
        assert list(result["proof"]["new_table_counts"].values()) == [0] * 5
        assert [event[0] for event in events[:5]] == ["scope", "local", "shared", "supplement", "validate"]
        assert events[-1] == ("scope", None) and collector.scopes == 2

    asyncio.run(exercise())


def test_deadline_refuses_before_any_connection_or_collector_call():
    async def exercise():
        events = []
        with pytest.raises(capture.CatalogueObservationError):
            await capture.capture_validated_catalogue(FakeConnection(events), FakeCollector(events), administrator="postgres",
                expected_database="owned_clone", deadline=asyncio.get_running_loop().time() - 1,
                old_fingerprints=baseline())
        assert events == []

    asyncio.run(exercise())


def test_read_write_scope_fails_before_catalogue_or_row_reads(monkeypatch):
    async def exercise():
        events = []
        install_fake_policy(monkeypatch, events)
        with pytest.raises(capture.CatalogueObservationError):
            await capture.capture_validated_catalogue(FakeConnection(events), FakeCollector(events, read_only="off"),
                administrator="postgres", expected_database="owned_clone", deadline=asyncio.get_running_loop().time() + 20,
                old_fingerprints=baseline())
        assert events == [("scope", None)]

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["scope", "head", "changed_old_rows", "nonempty"])
def test_unknown_or_changed_state_refuses_without_transaction_cleanup(monkeypatch, failure):
    async def exercise():
        events = []
        install_fake_policy(monkeypatch, events)
        collector = FakeCollector(events, changed=failure == "scope")
        connection = FakeConnection(events, bad_head=failure == "head", nonempty=failure == "nonempty")
        old = deepcopy(baseline())
        if failure == "changed_old_rows":
            old["table_0"] = (0, "0" * 64)
        with pytest.raises(capture.CatalogueObservationError):
            await capture.capture_validated_catalogue(connection, collector, administrator="postgres",
                expected_database="owned_clone", deadline=asyncio.get_running_loop().time() + 20,
                old_fingerprints=old)
        assert all(event[0] in {"scope", "local", "shared", "supplement", "validate", "fetch", "fetchval"}
            for event in events)

    asyncio.run(exercise())


def test_cancelled_observation_propagates_without_cleanup(monkeypatch):
    async def exercise():
        events = []

        async def cancel_at_supplement(connection, **kwargs):
            events.append(("cancel", None))
            raise asyncio.CancelledError()

        monkeypatch.setattr(capture, "capture_scanner_installation_supplement", cancel_at_supplement)
        with pytest.raises(asyncio.CancelledError):
            await capture.capture_validated_catalogue(FakeConnection(events), FakeCollector(events),
                administrator="postgres", expected_database="owned_clone", deadline=asyncio.get_running_loop().time() + 20,
                old_fingerprints=baseline())
        assert [event[0] for event in events] == ["scope", "local", "shared", "cancel"]

    asyncio.run(exercise())


@pytest.mark.parametrize("expected_count,expected_hash,accepted", [
    (1, "cabb50323f25c0dea219ffb10c7444e6a988b72e0236db96ff3b9d0c36622c7c", True),
    (0, "cabb50323f25c0dea219ffb10c7444e6a988b72e0236db96ff3b9d0c36622c7c", False),
    (1, "550c82c3c60577487e5ce699995af75dcd8a35031b3379348743b3fcaf744bd6", False),
])
def test_nonempty_utf8_fingerprint_uses_byte_length_and_does_not_return_row(
        monkeypatch, expected_count, expected_hash, accepted):
    # Independent fixed vector: UTF-8 body length 18 (not 14 characters),
    # prefix 0000000000000012. The second digest uses the wrong character count.
    class NonemptyConnection(FakeConnection):
        async def fetch(self, query):
            if query == 'SELECT to_jsonb(t)::text AS body FROM public."table_0" t ORDER BY 1':
                self.events.append(("fetch", query))
                return [{"body": '{"note": "私用"}'}]
            return await super().fetch(query)

    async def exercise():
        events = []
        install_fake_policy(monkeypatch, events)
        old = baseline()
        old["table_0"] = (expected_count, expected_hash)
        arguments = {"administrator": "postgres", "expected_database": "owned_clone",
            "deadline": asyncio.get_running_loop().time() + 20, "old_fingerprints": old}
        if not accepted:
            with pytest.raises(capture.CatalogueObservationError):
                await capture.capture_validated_catalogue(NonemptyConnection(events), FakeCollector(events), **arguments)
            return
        result = await capture.capture_validated_catalogue(NonemptyConnection(events), FakeCollector(events), **arguments)
        assert result["proof"]["old_fingerprints"]["table_0"] == [1, expected_hash]
        assert "私用" not in repr(result)
        assert result["proof"]["qualified"] is False

    asyncio.run(exercise())
