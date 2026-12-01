"""Pure capture orchestration tests; no PostgreSQL, native process or config."""

import asyncio
from copy import deepcopy

import pytest

from messenger_platform_api._media_scan_0031 import capture_supplement as capture


@pytest.fixture
def scope():
    return {"database_name": "owned_clone", "administrator": "postgres", "login": "postgres",
        "backend_pid": 100, "isolation": "repeatable read", "read_only": "on",
        "schemas": ["pg_catalog", "public"], "snapshot": "10:12:", "virtual_xids": ["2/3"],
        "database_oid": 42, "role_oid": 77, "statement_ms": 2000, "lock_ms": 1000,
        "encoding": "UTF8", "timezone": "UTC"}


class Connection:
    def __init__(self, scope, *, mutate=None, fail=None, clock=None):
        self.scope = deepcopy(scope)
        self.mutate, self.fail, self.clock = mutate, fail, clock
        self.calls, self.scopes = [], 0

    def is_in_transaction(self):
        return True

    async def fetch(self, statement, *arguments):
        self.calls.append((statement, arguments))
        if statement == self.fail:
            raise RuntimeError("private driver detail")
        if self.clock is not None and statement == capture._INDEX_SQL:
            self.clock[0] = 109.0
        if statement == capture._SCOPE_SQL:
            self.scopes += 1
            result = deepcopy(self.scope)
            if self.scopes == 2 and self.mutate:
                result[self.mutate] = {"role_oid": 78, "snapshot": "10:13:", "lock_ms": 999}[self.mutate]
            return [result]
        if statement == capture._HEAD_SQL:
            return [{"version_num": "0031"}]
        if statement == capture._INDEX_SQL:
            return [{"table_name": "media_scan_claims", "index_name": "scan_claims_pkey",
                "indisvalid": True, "indisready": True, "indislive": True, "indisunique": True,
                "indimmediate": True, "indisprimary": True, "indisexclusion": False, "indcheckxmin": False}]
        if statement == capture._DEPENDENCY_SQL:
            return [{"database_oid": 42, "class_identity": "pg_catalog.pg_namespace", "objid": 2200,
                "objsubid": 0, "deptype": "a", "role_oid": 77, "local_object_name": "public",
                "local_identity_arguments": None, "local_owner": "pg_database_owner"}]
        if statement == capture._SETTING_SQL:
            return [{"database_oid": 42, "role_oid": 0, "entry_count": 2, "only_allowed": True}]
        raise AssertionError("unexpected query")


def run(connection, *, deadline=110.0):
    return asyncio.run(capture.capture_scanner_installation_supplement(connection,
        administrator="postgres", expected_database="owned_clone", deadline=deadline))


def test_success_keeps_original_scope_and_only_three_safe_families(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    connection = Connection(scope)
    result = run(connection)
    assert set(result) == {"index_states", "scanner_dependencies", "setting_safety"}
    assert [query for query, _ in connection.calls] == [capture._SCOPE_SQL, capture._HEAD_SQL,
        capture._INDEX_SQL, capture._DEPENDENCY_SQL, capture._SETTING_SQL, capture._HEAD_SQL, capture._SCOPE_SQL]
    assert connection.calls[2][1] == (list(capture._TABLES),)
    assert connection.calls[3][1] == connection.calls[4][1] == (77, 42)
    assert result["scanner_dependencies"][0]["role_oid"] == 77
    assert set(result["setting_safety"][0]) == {"database_oid", "role_oid", "entry_count", "only_allowed"}


@pytest.mark.parametrize("field", ["role_oid", "snapshot", "lock_ms"])
def test_scope_change_refuses_the_capture(scope, monkeypatch, field):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    connection = Connection(scope, mutate=field)
    with pytest.raises(capture.ScannerSupplementCaptureError, match="^media_scan_supplement_capture_invalid$"):
        run(connection)
    assert len(connection.calls) == 7


@pytest.mark.parametrize("field,value", [("read_only", "off"), ("statement_ms", 2001),
    ("lock_ms", 1001), ("role_oid", None), ("schemas", ["public", "pg_catalog"])])
def test_wrong_caller_scope_refuses_before_business_families(scope, monkeypatch, field, value):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    scope[field] = value
    connection = Connection(scope)
    with pytest.raises(capture.ScannerSupplementCaptureError):
        run(connection)
    assert [query for query, _ in connection.calls] == [capture._SCOPE_SQL]


def test_expired_budget_sends_no_query(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 109.0)
    connection = Connection(scope)
    with pytest.raises(capture.ScannerSupplementCaptureError):
        run(connection)
    assert connection.calls == []


def test_late_return_does_not_send_following_queries(scope, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(capture, "_now", lambda: clock[0])
    connection = Connection(scope, clock=clock)
    with pytest.raises(capture.ScannerSupplementCaptureError):
        run(connection)
    assert [query for query, _ in connection.calls] == [capture._SCOPE_SQL, capture._HEAD_SQL, capture._INDEX_SQL]


def test_driver_error_is_fixed_and_never_retried(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    connection = Connection(scope, fail=capture._DEPENDENCY_SQL)
    with pytest.raises(capture.ScannerSupplementCaptureError) as raised:
        run(connection)
    assert str(raised.value) == "media_scan_supplement_capture_invalid"
    assert [query for query, _ in connection.calls] == [capture._SCOPE_SQL, capture._HEAD_SQL,
        capture._INDEX_SQL, capture._DEPENDENCY_SQL]


def test_caller_cancellation_propagates_without_next_sql(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    connection = Connection(scope)

    async def cancelled(statement, *arguments):
        connection.calls.append((statement, arguments))
        raise asyncio.CancelledError()

    connection.fetch = cancelled
    with pytest.raises(asyncio.CancelledError):
        run(connection)
    assert len(connection.calls) == 1

def test_setting_values_cannot_be_smuggled_in_boolean_field(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    connection = Connection(scope)
    original = connection.fetch

    async def malformed(statement, *arguments):
        rows = await original(statement, *arguments)
        if statement == capture._SETTING_SQL:
            rows[0]["only_allowed"] = "private setting value"
        return rows

    connection.fetch = malformed
    with pytest.raises(capture.ScannerSupplementCaptureError) as raised:
        run(connection)
    assert str(raised.value) == "media_scan_supplement_capture_invalid"
    assert [query for query, _ in connection.calls][-1] == capture._SETTING_SQL

def test_unknown_dependency_class_is_not_hidden_and_refuses_capture(scope, monkeypatch):
    monkeypatch.setattr(capture, "_now", lambda: 100.0)
    assert "LEFT JOIN pg_catalog.pg_class c" in capture._DEPENDENCY_SQL
    assert "LEFT JOIN pg_catalog.pg_namespace n" in capture._DEPENDENCY_SQL
    connection = Connection(scope)
    original = connection.fetch

    async def unknown_class(statement, *arguments):
        rows = await original(statement, *arguments)
        if statement == capture._DEPENDENCY_SQL:
            rows[0]["class_identity"] = None
            rows[0]["local_object_name"] = None
            rows[0]["local_owner"] = None
        return rows

    connection.fetch = unknown_class
    with pytest.raises(capture.ScannerSupplementCaptureError, match="^media_scan_supplement_capture_invalid$"):
        run(connection)
    assert [query for query, _ in connection.calls][-1] == capture._DEPENDENCY_SQL
