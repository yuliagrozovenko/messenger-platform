"""Scripted transaction/ownership boundaries, without PostgreSQL qualification.

The driver, transaction, role creation, savepoint and metadata are fakes. The
previous/local/shared collectors and pure validators are stubbed only here;
successful boundary tests do not approve these incomplete catalogue rows, real
DDL/COMMIT/rollback, global quiescence, a fresh role or actual40 installation.
"""
import asyncio
from copy import deepcopy
from functools import partial
from types import SimpleNamespace

import pytest

from messenger_platform_api._media_scan_0031 import installation_boundary as boundary


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


class Result:
    def __init__(self, connection, rows, behavior):
        self.connection, self.rows, self.behavior = connection, rows, behavior
        self._closed, self.close_calls, self.all_calls = False, 0, 0

    @property
    def closed(self):
        if self.behavior.get("closed_error") is not None:
            raise self.behavior["closed_error"]
        return self._closed

    def mappings(self):
        return self

    def all(self):
        self.all_calls += 1
        if self.behavior.get("all_error") is not None:
            raise self.behavior["all_error"]
        rows = deepcopy(self.rows)
        if self.behavior.get("all_hook") is not None:
            self.behavior["all_hook"]()
        return rows

    def close(self):
        self.close_calls += 1
        if self.behavior.get("close_error") is not None:
            raise self.behavior["close_error"]
        self._closed = self.behavior.get("close_marks_closed", True)
        if self.behavior.get("close_hook") is not None:
            self.behavior["close_hook"]()
        return self.behavior.get("close_return")


class Connection:
    def __init__(self):
        self.dialect = SimpleNamespace(name="postgresql", driver="asyncpg", paramstyle="numeric_dollar")
        self.closed, self.active = False, True
        self.transaction = SimpleNamespace(is_active=True)
        self.scope = {"database_name": "owned_clone", "administrator": "postgres", "login": "postgres",
            "backend_pid": 123, "isolation": "read committed", "read_only": "off",
            "schemas": ["pg_catalog", "public"], "transaction_id": "100", "database_oid": 42,
            "statement_ms": 2000, "lock_ms": 1000, "encoding": "UTF8", "timezone": "UTC"}
        self.heads, self.role_rows = [{"version_num": "0030"}], []
        self.locks = set(boundary._PARENT_LOCKS)
        self.dependencies = [{"role_oid": 77}]  # Deliberately incomplete; validator is stubbed.
        self.calls, self.events, self.results, self.unexpected, self.control_calls = [], [], [], [], []
        self.behaviors, self.execute_error, self.execute_hook = [], None, None

    def in_transaction(self):
        return self.active

    def get_transaction(self):
        return self.transaction

    def raw_restart(self):
        # Simulate raw COMMIT/BEGIN retaining SQLAlchemy's Python transaction
        # object, same backend and re-acquired locks, but a different top XID.
        self.events.append(("external_restart", self.scope["transaction_id"]))
        self.scope["transaction_id"] = str(int(self.scope["transaction_id"]) + 1)

    def savepoint(self):
        self.events.append(("external_savepoint", self.scope["transaction_id"]))

    def begin(self):
        self.control_calls.append("begin")
        raise AssertionError("guard must not control transactions")

    def commit(self):
        self.control_calls.append("commit")
        raise AssertionError("guard must not control transactions")

    def rollback(self):
        self.control_calls.append("rollback")
        raise AssertionError("guard must not control transactions")

    def close(self):
        self.control_calls.append("close")
        raise AssertionError("guard must retain the original connection")

    def exec_driver_sql(self, statement, parameters):
        assert type(parameters) is tuple
        self.calls.append((statement, parameters))
        self.events.append(("sql", statement, self.scope["transaction_id"]))
        if self.execute_error is not None:
            raise self.execute_error
        if statement == boundary._SCOPE_SQL:
            rows = [deepcopy(self.scope)]
        elif statement == boundary._HEAD_SQL:
            rows = deepcopy(self.heads)
        elif statement == boundary._LOCK_SQL:
            assert len(parameters) == 1 and type(parameters[0]) is list
            rows = [{"relname": name} for name in sorted(parameters[0]) if name in self.locks]
        elif statement == boundary._ROLE_SQL:
            rows = deepcopy(self.role_rows)
        elif statement == boundary.supplement._INDEX_SQL:
            assert parameters == (list(boundary.supplement._TABLES),)
            rows = []
        elif statement == boundary.supplement._DEPENDENCY_SQL:
            assert parameters == (77, 42)
            rows = deepcopy(self.dependencies)
        elif statement == boundary.supplement._SETTING_SQL:
            assert parameters == (77, 42)
            rows = []
        else:
            self.unexpected.append(statement)
            raise AssertionError("unexpected scripted query")
        result = Result(self, rows, self.behaviors.pop(0) if self.behaviors else {})
        self.results.append(result)
        if self.execute_hook is not None:
            self.execute_hook(statement)
        return result


def role():
    return {"oid": 77, "rolname": "messenger_media_scanner", "rolcanlogin": False,
        "rolsuper": False, "rolinherit": False, "rolcreatedb": False, "rolcreaterole": False,
        "rolreplication": False, "rolbypassrls": False, "rolconnlimit": -1, "expires": False}


class Harness:
    def __init__(self):
        self.clock, self.connection = Clock(), Connection()
        self.pre_hook = self.post_hook = None
        self.pre_calls, self.post_calls, self.collector_calls = [], [], []
        self.previous = {"test_only": "incomplete_previous_catalogue"}

    def make(self, **options):
        return boundary.ScannerInstallationCheck(self.connection, expected_database=options.get("database", "owned_clone"),
            deadline=options.get("deadline", self.clock.value + 60))

    def ready(self):
        check = self.make()
        assert check.check_previous() is None
        self.connection.role_rows = [role()]  # Caller-side fake CREATE, not a creation ACK.
        assert check.bind_created_scanner(role_oid=77) is None
        self.connection.locks.update(boundary._NEW_LOCKS)
        return check


@pytest.fixture
def harness(monkeypatch):
    h = Harness()
    monkeypatch.setattr(boundary, "_now", h.clock)

    def previous_capture(reader, roles):
        assert reader.owner._connection is h.connection and roles == boundary._ROLES
        h.collector_calls.append("previous")
        return h.previous

    def previous_validator(actual, administrator, roles, **options):
        assert actual is h.previous and administrator == "postgres" and roles == boundary._ROLES
        assert options == {"normalize_check": boundary.canonical_check_definition, "maintenance_login": False}
        h.pre_calls.append(actual)
        if h.pre_hook is not None:
            h.pre_hook()
        return {"schema_head": "0030", "tables": 19, "functions": 59}

    def local_capture(reader, roles):
        assert reader.owner._connection is h.connection and roles == boundary._ROLES
        h.collector_calls.append("local")
        return {"schema_head": h.connection.heads[0]["version_num"], "test_only": "incomplete_local"}

    def shared_capture(reader, roles):
        assert reader.owner._connection is h.connection and roles == boundary._ROLES
        h.collector_calls.append("shared")
        return {"test_only": "incomplete_shared"}

    def post_validator(local, shared, supplement, **options):
        assert local == {"schema_head": "0030", "test_only": "incomplete_local"}
        assert shared == {"test_only": "incomplete_shared"}
        assert set(supplement) == {"index_states", "scanner_dependencies", "setting_safety"}
        assert options == {"database_name": "owned_clone", "database_oid": 42}
        h.post_calls.append(supplement)
        if h.post_hook is not None:
            h.post_hook()

    monkeypatch.setattr(boundary.previous, "_capture_groups", previous_capture)
    monkeypatch.setattr(boundary, "validate_storage_protections", previous_validator)
    monkeypatch.setattr(boundary.catalog_queries, "collect_local", local_capture)
    monkeypatch.setattr(boundary.catalog_queries, "collect_shared", shared_capture)
    monkeypatch.setattr(boundary, "validate_post_ddl_pre_stamp_evidence", post_validator)
    yield h
    assert h.connection.unexpected == [] and h.connection.control_calls == []


def reject(check, operation):
    with pytest.raises(boundary.ScannerInstallationBoundaryError) as caught:
        operation()
    assert caught.value.args == ("media_scan_installation_boundary_invalid",)
    assert caught.value.__cause__ is None and check.phase == "failed"


def test_constructor_does_no_sql_and_complete_fake_path_keeps_actual_head(harness):
    h, connection = harness, harness.connection
    check = h.make()
    assert connection.calls == [] and check.phase == "new" and check.role_oid is None
    assert check.check_previous() is None
    connection.role_rows = [role()]
    assert check.bind_created_scanner(role_oid=77) is None
    connection.locks.update((*boundary._NEW_LOCKS, "unrelated_normal_lock"))
    result = check.check_post_ddl_pre_stamp()
    assert result == {"phase": "post_ddl_pre_stamp", "schema_head": "0030", "target_schema": "0031",
        "database_oid": 42, "role_oid": 77, "families": 40}
    assert check.phase == "postchecked" and check.role_oid == 77
    assert h.collector_calls == ["previous", "local", "shared"]
    assert len(h.pre_calls) == len(h.post_calls) == 1
    assert all(item.close_calls == 1 and item.closed is True for item in connection.results)
    assert all(statement.lstrip().startswith("SELECT ") for statement, _ in connection.calls)
    assert connection.calls[-1][0] == boundary._SCOPE_SQL


def test_original_xid_replay_with_same_python_transaction_and_locks_refused(harness):
    h = harness
    check = h.ready()
    transaction, locks = h.connection.transaction, set(h.connection.locks)
    h.connection.raw_restart()
    before = len(h.connection.calls)
    reject(check, check.check_post_ddl_pre_stamp)
    assert h.connection.transaction is transaction and h.connection.locks == locks
    assert len(h.connection.calls) == before + 1 and h.post_calls == []


@pytest.mark.parametrize("phase", ["previous", "post"])
@pytest.mark.parametrize("raises", [False, True])
def test_validator_restart_is_detected_in_finally_even_when_validator_raises(harness, phase, raises):
    h = harness
    check = h.make() if phase == "previous" else h.ready()

    def restart():
        h.connection.events.append(("validator_entered", phase))
        h.connection.raw_restart()
        if raises:
            raise RuntimeError("synthetic_private_validator_error")

    if phase == "previous":
        h.pre_hook, operation = restart, check.check_previous
    else:
        h.post_hook, operation = restart, check.check_post_ddl_pre_stamp
    reject(check, operation)
    entered = h.connection.events.index(("validator_entered", phase))
    assert any(event == ("sql", boundary._SCOPE_SQL, "101") for event in h.connection.events[entered + 1:])


def test_legitimate_fake_savepoint_preserves_original_top_xid(harness):
    h = harness
    h.pre_hook = h.connection.savepoint
    check = h.ready()
    original = h.connection.transaction
    h.connection.savepoint()
    h.post_hook = h.connection.savepoint
    assert check.check_post_ddl_pre_stamp()["families"] == 40
    assert h.connection.scope["transaction_id"] == "100" and h.connection.transaction is original


def test_restart_during_final_role_query_requires_trailing_xid_witness(harness):
    h = harness
    check = h.ready()
    fired = []

    def restart_at_final_role(statement):
        if statement == boundary._ROLE_SQL and h.post_calls and not fired:
            fired.append(True)
            h.connection.raw_restart()

    h.connection.execute_hook = restart_at_final_role
    reject(check, check.check_post_ddl_pre_stamp)
    assert fired == [True] and len(h.post_calls) == 1
    assert h.connection.calls[-1][0] == boundary._SCOPE_SQL
    assert h.connection.events[-1] == ("sql", boundary._SCOPE_SQL, "101")


@pytest.mark.parametrize(("field", "value"), [
    ("database_name", "other_clone"), ("administrator", "other_admin"), ("login", "other_login"),
    ("backend_pid", 124), ("database_oid", 43), ("transaction_id", "101"),
    ("read_only", "on"), ("isolation", "repeatable read"), ("schemas", ["public"]),
    ("statement_ms", 1999), ("lock_ms", 999), ("timezone", "Asia/Novosibirsk"), ("encoding", "LATIN1"),
])
def test_scope_drift_across_pre_and_post_is_refused(harness, field, value):
    h = harness
    check = h.ready()
    h.connection.scope[field] = value
    reject(check, check.check_post_ddl_pre_stamp)
    assert h.post_calls == []


@pytest.mark.parametrize(("field", "value"), [
    ("backend_pid", True), ("database_oid", 0), ("transaction_id", "0"), ("transaction_id", "01"),
    ("transaction_id", "18446744073709551616"), ("statement_ms", 2001), ("lock_ms", 1001),
    ("statement_ms", True), ("timezone", ""),
])
def test_invalid_initial_scope_types_and_limits_are_refused(harness, field, value):
    check = harness.make()
    harness.connection.scope[field] = value
    reject(check, check.check_previous)
    assert harness.pre_calls == []


@pytest.mark.parametrize("heads", [[], [{"version_num": "0031"}], [{"version_num": "0030"}] * 2])
def test_real_pre_stamp_head_must_be_exact_single_0030(harness, heads):
    check = harness.ready()
    harness.connection.heads = heads
    reject(check, check.check_post_ddl_pre_stamp)
    assert harness.post_calls == []


@pytest.mark.parametrize("missing", ["alembic_version", "messenger_accounts", "media_scan_claims"])
def test_required_parent_head_and_new_table_locks_are_checked(harness, missing):
    check = harness.ready()
    harness.connection.locks.remove(missing)
    reject(check, check.check_post_ddl_pre_stamp)
    assert harness.post_calls == []


@pytest.mark.parametrize(("field", "value"), [("oid", 78), ("rolcanlogin", True), ("rolsuper", True),
    ("rolinherit", True), ("rolcreatedb", True), ("rolcreaterole", True), ("rolreplication", True),
    ("rolbypassrls", True), ("rolconnlimit", 0), ("expires", True)])
def test_bound_role_oid_and_nologin_flags_cannot_drift(harness, field, value):
    check = harness.ready()
    harness.connection.role_rows[0][field] = value
    reject(check, check.check_post_ddl_pre_stamp)
    assert harness.post_calls == []


@pytest.mark.parametrize("dependencies", [[], [{"role_oid": 78}], [{"role_oid": True}], [{"other": 77}]])
def test_supplement_dependency_role_identity_is_crosslinked_before_policy(harness, dependencies):
    check = harness.ready()
    harness.connection.dependencies = dependencies
    reject(check, check.check_post_ddl_pre_stamp)
    assert harness.post_calls == []


def test_previous_phase_requires_role_absent_and_binding_requires_observed_role(harness):
    check = harness.make()
    harness.connection.role_rows = [role()]
    reject(check, check.check_previous)
    assert harness.pre_calls == []


def test_supplied_role_oid_does_not_substitute_for_actual_created_role(harness):
    check = harness.make()
    check.check_previous()
    reject(check, lambda: check.bind_created_scanner(role_oid=77))
    assert check.role_oid is None


@pytest.mark.parametrize("action", ["previous_twice", "bind_before_pre", "post_before_pre", "bind_twice", "post_twice"])
def test_wrong_phase_or_duplicate_is_terminal_without_new_io(harness, action):
    h = harness
    check = h.make()
    if action == "previous_twice":
        check.check_previous()
        operation = check.check_previous
    elif action == "bind_before_pre":
        operation = partial(check.bind_created_scanner, role_oid=77)
    elif action == "post_before_pre":
        operation = check.check_post_ddl_pre_stamp
    else:
        check = h.ready()
        if action == "bind_twice":
            operation = partial(check.bind_created_scanner, role_oid=77)
        else:
            check.check_post_ddl_pre_stamp()
            operation = check.check_post_ddl_pre_stamp
    before = len(h.connection.calls)
    reject(check, operation)
    reject(check, check.check_previous)
    assert len(h.connection.calls) == before


@pytest.mark.parametrize("oid", [True, 0, -1, 2**32, "77"])
def test_invalid_role_bind_refuses_before_io_and_is_terminal(harness, oid):
    check = harness.make()
    check.check_previous()
    before = len(harness.connection.calls)
    reject(check, lambda: check.bind_created_scanner(role_oid=oid))
    assert len(harness.connection.calls) == before


def test_replaced_python_transaction_is_refused_before_sql(harness):
    check = harness.ready()
    harness.connection.transaction = SimpleNamespace(is_active=True)
    before = len(harness.connection.calls)
    reject(check, check.check_post_ddl_pre_stamp)
    assert len(harness.connection.calls) == before and check._reader.stopped is True


def test_expired_budget_refuses_without_first_sql(harness):
    check = harness.make(deadline=harness.clock.value)
    reject(check, check.check_previous)
    assert harness.connection.calls == [] and check._reader.stopped is True


def test_late_execute_retains_raw_result_without_close_or_next_sql(harness):
    h = harness
    check = h.make()

    def arrive_late(_statement):
        h.clock.value = check.deadline - 1

    h.connection.execute_hook = arrive_late
    reject(check, check.check_previous)
    assert len(h.connection.calls) == 1 and len(check._reader.results) == 1
    result = h.connection.results[0]
    assert check._reader.results[0] is result and result.close_calls == result.all_calls == 0
    assert result.closed is False and check._reader.stopped is True and check._reader.returns == []
    reject(check, check.check_previous)
    assert len(h.connection.calls) == 1


@pytest.mark.parametrize("phase", ["previous", "post"])
def test_caught_reentrant_wrong_phase_refusal_cannot_restore_original_operation(harness, phase):
    h = harness
    check = h.make() if phase == "previous" else h.ready()
    operation = check.check_previous if phase == "previous" else check.check_post_ddl_pre_stamp
    nested_refusals = []

    def illegal_reentry(statement):
        assert statement == boundary._SCOPE_SQL
        try:
            if phase == "previous":
                check.check_post_ddl_pre_stamp()
            else:
                check.check_previous()
        except boundary.ScannerInstallationBoundaryError:
            nested_refusals.append(True)

    before = len(h.connection.calls)
    retained_before = len(check._reader.results)
    h.connection.execute_hook = illegal_reentry
    reject(check, operation)
    assert nested_refusals == [True] and check._reader.stopped is True
    assert len(h.connection.calls) == before + 1 and len(check._reader.results) == retained_before + 1
    result = h.connection.results[-1]
    assert check._reader.results[-1] is result and result.close_calls == result.all_calls == 0
    reject(check, check.check_previous)
    assert len(h.connection.calls) == before + 1


def test_late_materialization_retains_rows_without_closing(harness):
    h = harness
    check = h.make()
    h.connection.behaviors = [{"all_hook": lambda: setattr(h.clock, "value", check.deadline - 1)}]
    reject(check, check.check_previous)
    assert len(h.connection.calls) == 1 and check._reader.returns == [[h.connection.scope]]
    assert h.connection.results[0].close_calls == 0 and check._reader.stopped is True


def test_driver_exception_stops_original_reader_and_no_replacement_io(harness):
    check = harness.make()
    harness.connection.execute_error = RuntimeError("synthetic_private_driver_error")
    reject(check, check.check_previous)
    assert check._reader.stopped is True and check._reader.results == []
    before = len(harness.connection.calls)
    with pytest.raises(boundary.ScannerInstallationBoundaryError):
        check._reader.fetch(boundary._SCOPE_SQL)
    assert len(harness.connection.calls) == before and harness.connection.closed is False


@pytest.mark.parametrize("behavior", [
    {"close_error": RuntimeError("synthetic_private_close_error")},
    {"close_return": True}, {"close_marks_closed": False},
    {"closed_error": AttributeError("closed")}, {"closed_error": RuntimeError("synthetic_private_closed_error")},
])
def test_result_close_failure_or_invalid_ack_is_sticky(harness, behavior):
    check = harness.make()
    harness.connection.behaviors = [behavior]
    reject(check, check.check_previous)
    assert check._reader.stopped is True and len(check._reader.results) == 1
    assert harness.connection.results[0].close_calls == 1
    before = len(harness.connection.calls)
    with pytest.raises(boundary.ScannerInstallationBoundaryError):
        check._reader.fetch(boundary._SCOPE_SQL)
    assert len(harness.connection.calls) == before


def test_late_result_close_return_is_retained_without_next_sql(harness):
    h = harness
    check = h.make()
    h.connection.behaviors = [{"close_hook": lambda: setattr(h.clock, "value", check.deadline - 0.0005)}]
    reject(check, check.check_previous)
    assert h.connection.results[0].closed is True and h.connection.results[0].close_calls == 1
    assert check._reader.returns[-1] is None and len(h.connection.calls) == 1 and check._reader.stopped is True


@pytest.mark.parametrize("at", ["driver", "previous_validator", "post_validator"])
def test_cancellation_propagates_without_followup_sql_or_close(harness, at):
    h = harness
    check = h.ready() if at == "post_validator" else h.make()
    failure = asyncio.CancelledError()
    calls_at_cancel = []

    def cancel():
        calls_at_cancel.append(len(h.connection.calls))
        raise failure

    if at == "driver":
        h.connection.execute_error = failure
    elif at == "previous_validator":
        h.pre_hook = cancel
    else:
        h.post_hook = cancel
    operation = check.check_post_ddl_pre_stamp if at == "post_validator" else check.check_previous
    before = len(h.connection.calls)
    with pytest.raises(asyncio.CancelledError) as raised:
        operation()
    assert raised.value is failure and check.phase == "failed" and check._reader.stopped is True
    assert len(h.connection.calls) == (before + 1 if at == "driver" else calls_at_cancel[0])
    reject(check, check.check_previous)
    assert h.connection.closed is False and h.connection.control_calls == []
