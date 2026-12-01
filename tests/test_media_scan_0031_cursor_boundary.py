"""Scripted cursor-event ownership tests, not actual SQLAlchemy/PG coverage.

The registry, Connection, RootTransaction, execution contexts and driver calls
are fakes. ROOT separately qualifies real compiled Core/Alembic event coverage.
"""
import asyncio
from types import SimpleNamespace

import pytest

from messenger_platform_api._media_scan_0031 import cursor_boundary as boundary


SUMMARY_FIELDS = {"started_count", "completed_count", "pending_count", "stopped", "unknown", "attached",
    "detached", "core_select_count", "core_update_count", "driver_count", "core_other_count"}


class Clock:
    def __init__(self):
        self.value = 100.0

    def __call__(self):
        return self.value


class Connection:
    def __init__(self):
        self.closed, self.invalidated, self.active = False, False, True
        self.transaction = SimpleNamespace(is_active=True)
        self.dialect = SimpleNamespace(name="postgresql", driver="asyncpg", paramstyle="numeric_dollar")
        self.engine = object()
        self.forbidden_calls, self.transaction_error = [], None

    def in_transaction(self):
        return self.active

    def get_transaction(self):
        if self.transaction_error is not None:
            raise self.transaction_error
        return self.transaction

    def exec_driver_sql(self, *args):
        self.forbidden_calls.append("sql")
        raise AssertionError("observer must never execute SQL")

    def close(self):
        self.forbidden_calls.append("close")
        raise AssertionError("observer must never close")

    def rollback(self):
        self.forbidden_calls.append("rollback")
        raise AssertionError("observer must never control transactions")

    def commit(self):
        self.forbidden_calls.append("commit")
        raise AssertionError("observer must never control transactions")


class Registry:
    def __init__(self):
        self.listen_calls, self.remove_calls, self.active = [], [], []
        self.listen_error_at = self.remove_error_at = None

    def listen(self, target, name, listener):
        self.listen_calls.append((target, name, listener))
        if self.listen_error_at == len(self.listen_calls):
            raise RuntimeError("synthetic_private_registration_error")
        self.active.append((target, name, listener))

    def remove(self, target, name, listener):
        self.remove_calls.append((target, name, listener))
        if self.remove_error_at == len(self.remove_calls):
            raise RuntimeError("synthetic_private_removal_error")
        matches = [index for index, row in enumerate(self.active)
            if row[0] is target and row[1] == name and row[2] is listener]
        assert len(matches) == 1
        self.active.pop(matches[0])


class Harness:
    def __init__(self):
        self.clock, self.connection, self.registry = Clock(), Connection(), Registry()
        self.observer, self.driver_calls = None, 0

    def make(self, *, deadline=160.0):
        self.observer = boundary.CursorDispatchBoundary(self.connection, deadline=deadline)
        return self.observer

    def attach(self):
        observer = self.make()
        assert observer.attach() is None
        return observer

    def context(self, *, compiled=None):
        return SimpleNamespace(root_connection=self.connection, connection=self.connection, compiled=compiled,
            statement="synthetic_private_context_sql", parameters=("synthetic_private_context_parameter",))

    def before(self, *, statement="SELECT synthetic_private", compiled=None, context=None, cursor=None, connection=None):
        context = self.context(compiled=compiled) if context is None else context
        cursor = object() if cursor is None else cursor
        self.observer._before_listener(self.connection if connection is None else connection,
            cursor, statement, ("synthetic_private_parameter",), context, False)
        return cursor, context

    def after(self, cursor, context, *, connection=None):
        return self.observer._after_listener(self.connection if connection is None else connection,
            cursor, "SELECT synthetic_private", ("synthetic_private_parameter",), context, False)

    def dispatch(self, *, statement="SELECT 1", compiled=None):
        cursor, context = self.before(statement=statement, compiled=compiled)
        self.driver_calls += 1  # The fake driver factory is reached only after before returns.
        self.after(cursor, context)
        return cursor, context

    def error(self, error, context, *, connection=None):
        event = SimpleNamespace(connection=self.connection if connection is None else connection,
            original_exception=error, execution_context=context)
        return self.observer._error_listener(event)


@pytest.fixture
def harness(monkeypatch):
    h = Harness()
    monkeypatch.setattr(boundary, "_now", h.clock)
    monkeypatch.setattr(boundary.event, "listen", h.registry.listen)
    monkeypatch.setattr(boundary.event, "remove", h.registry.remove)
    yield h
    assert h.connection.forbidden_calls == []


def fixed_refusal(operation):
    with pytest.raises(boundary.CursorDispatchBoundaryError) as caught:
        operation()
    assert caught.value.args == ("media_scan_cursor_boundary_invalid",)
    assert caught.value.__cause__ is None
    return caught.value


def test_zero_io_construction_and_counts_only_summary(harness):
    h = harness
    observer = h.make()
    assert h.registry.listen_calls == h.registry.remove_calls == [] and h.driver_calls == 0
    assert observer._transaction is h.connection.transaction
    summary = observer.summary()
    assert set(summary) == SUMMARY_FIELDS and all(type(value) in (int, bool) for value in summary.values())
    assert summary["started_count"] == summary["completed_count"] == summary["pending_count"] == 0
    assert summary["attached"] is summary["detached"] is summary["stopped"] is summary["unknown"] is False


@pytest.mark.parametrize(("field", "value"), [("name", "sqlite"), ("driver", "psycopg"), ("paramstyle", "named")])
def test_unsupported_dialect_refuses_without_event_registration(harness, field, value):
    setattr(harness.connection.dialect, field, value)
    fixed_refusal(harness.make)
    assert harness.registry.listen_calls == []


def test_exact_connection_hooks_engine_error_hook_and_stable_removal_refs(harness):
    h = harness
    observer = h.attach()
    installed = list(h.registry.listen_calls)
    assert [(target is h.connection, name) for target, name, _ in installed[:2]] == [
        (True, "before_cursor_execute"), (True, "after_cursor_execute")]
    assert installed[2][0] is h.connection.engine and installed[2][1] == "handle_error"
    assert installed[0][2] is observer._before_listener and installed[1][2] is observer._after_listener
    assert installed[2][2] is observer._error_listener
    h.dispatch()
    assert observer.assert_settled() is None and observer.detach() is None
    assert h.registry.active == [] and len(h.registry.remove_calls) == 3
    for removed, original in zip(h.registry.remove_calls, reversed(installed), strict=True):
        assert removed[0] is original[0] and removed[1] == original[1] and removed[2] is original[2]
    assert observer.summary()["detached"] is True and observer.summary()["attached"] is False
    fixed_refusal(observer.attach)
    assert len(h.registry.listen_calls) == 3 and observer.summary()["detached"] is True


def test_compiled_select_update_other_and_driver_paths_all_counted(harness):
    h = harness
    observer = h.attach()
    for statement, compiled in ((" SELECT synthetic_private_select", object()),
            ("UPDATE synthetic_private_update SET value=$1", object()),
            ("CREATE TABLE synthetic_private_ddl(id int)", object()), ("SELECT synthetic_private_driver", None)):
        h.dispatch(statement=statement, compiled=compiled)
    summary = observer.summary()
    assert summary["started_count"] == summary["completed_count"] == h.driver_calls == 4
    assert summary["pending_count"] == 0
    assert [summary[key] for key in ("core_select_count", "core_update_count", "core_other_count", "driver_count")] == [1, 1, 1, 1]
    assert "synthetic_private" not in str(summary)
    assert observer.assert_settled() is None


def test_raw_cursor_context_retained_before_driver_factory(harness):
    observer = harness.attach()
    cursor, context = harness.before()
    assert harness.driver_calls == 0
    assert observer._pending.cursor is cursor and observer._pending.context is context
    assert observer._records[-1] is observer._pending and observer._pending.normal_return is False
    harness.driver_calls += 1
    harness.after(cursor, context)
    assert observer._completed[-1].cursor is cursor and observer._completed[-1].normal_return is True


def test_explicit_stop_before_attach_is_zero_io_and_cannot_rearm(harness):
    h = harness
    observer = h.make()
    assert observer.stop() is observer.stop() is None
    assert h.registry.listen_calls == h.registry.remove_calls == [] and h.driver_calls == 0
    assert observer.summary()["stopped"] is observer.summary()["unknown"] is True
    fixed_refusal(observer.attach)
    assert h.registry.listen_calls == [] and observer.summary()["started_count"] == 0


def test_explicit_stop_blocks_next_driver_preserves_listeners_and_repeated_stop_never_resets(harness):
    h = harness
    observer = h.attach()
    h.dispatch()
    records, completed = list(observer._records), list(observer._completed)
    installed = list(h.registry.active)
    assert observer.stop() is observer.stop() is None
    fixed_refusal(h.dispatch)
    assert h.driver_calls == 1 and observer._records == records and observer._completed == completed
    assert h.registry.active == installed and h.registry.remove_calls == []
    assert observer.summary()["stopped"] is observer.summary()["unknown"] is True
    fixed_refusal(observer.assert_settled)
    fixed_refusal(observer.detach)
    assert h.registry.remove_calls == []


def test_explicit_stop_during_pending_keeps_original_late_normal_ack(harness):
    h = harness
    observer = h.attach()
    cursor, context = h.before()
    pending = observer._pending
    assert observer.stop() is None and observer._pending is pending
    assert pending.cursor is cursor and pending.context is context and pending.normal_return is False
    h.driver_calls += 1
    fixed_refusal(lambda: h.after(cursor, context))
    assert pending.normal_return is True and observer._completed[-1] is pending and observer._pending is None
    assert observer.summary()["started_count"] == observer.summary()["completed_count"] == 1
    assert observer.stop() is None
    fixed_refusal(h.dispatch)
    assert h.driver_calls == 1 and observer.summary()["started_count"] == 1 and h.registry.remove_calls == []


def test_expired_attach_refuses_before_listen_and_cannot_rearm(harness):
    observer = harness.make(deadline=harness.clock.value)
    fixed_refusal(observer.attach)
    assert harness.registry.listen_calls == [] and observer.summary()["stopped"] is True
    harness.clock.value -= 100
    fixed_refusal(observer.attach)
    assert harness.registry.listen_calls == []


def test_expired_before_prevents_driver_and_own_error_echo_is_known(harness):
    h = harness
    observer = h.attach()
    h.clock.value = 159.0
    context, cursor = h.context(), object()
    error = fixed_refusal(lambda: h.before(cursor=cursor, context=context))
    assert h.driver_calls == 0 and observer.summary()["started_count"] == 0
    assert observer._arrivals[-1] == (cursor, context)
    assert h.error(error, context) is None
    assert observer.summary()["stopped"] is True and observer.summary()["unknown"] is False
    assert observer.detach() is None  # Known pre-dispatch refusal; still permanently stopped.
    assert observer.summary()["stopped"] is observer.summary()["detached"] is True


def test_late_after_preserves_normal_ack_before_failed_postcheck(harness):
    h = harness
    observer = h.attach()
    cursor, context = h.before()
    h.driver_calls += 1
    h.clock.value = 159.0
    fixed_refusal(lambda: h.after(cursor, context))
    summary = observer.summary()
    assert summary["started_count"] == summary["completed_count"] == 1 and summary["pending_count"] == 0
    assert summary["stopped"] is summary["unknown"] is True
    assert observer._completed[-1].cursor is cursor and observer._completed[-1].context is context
    assert observer._completed[-1].normal_return is True
    fixed_refusal(observer.detach)
    assert h.registry.remove_calls == []


@pytest.mark.parametrize("drift", ["connection", "context_root", "context_connection"])
def test_wrong_connection_or_context_refuses_before_driver(harness, drift):
    h = harness
    observer = h.attach()
    context = h.context()
    connection = h.connection
    if drift == "connection":
        connection = Connection()
    elif drift == "context_root":
        context.root_connection = Connection()
    else:
        context.connection = Connection()
    fixed_refusal(lambda: h.before(connection=connection, context=context))
    assert h.driver_calls == observer.summary()["started_count"] == 0


@pytest.mark.parametrize("drift", ["transaction", "inactive_transaction", "closed", "invalidated", "no_transaction"])
def test_root_and_connection_drift_refuses_dispatch(harness, drift):
    h = harness
    observer = h.attach()
    if drift == "transaction":
        h.connection.transaction = SimpleNamespace(is_active=True)
    elif drift == "inactive_transaction":
        h.connection.transaction.is_active = False
    elif drift == "no_transaction":
        h.connection.active = False
    else:
        setattr(h.connection, drift, True)
    fixed_refusal(h.before)
    assert h.driver_calls == observer.summary()["started_count"] == 0


@pytest.mark.parametrize("mismatch", ["cursor", "context", "connection"])
def test_after_mismatch_keeps_original_pending_unknown(harness, mismatch):
    h = harness
    observer = h.attach()
    cursor, context = h.before()
    supplied_cursor, supplied_context, connection = cursor, context, h.connection
    if mismatch == "cursor":
        supplied_cursor = object()
    elif mismatch == "context":
        supplied_context = h.context()
    else:
        connection = Connection()
    fixed_refusal(lambda: h.after(supplied_cursor, supplied_context, connection=connection))
    assert observer._pending.cursor is cursor and observer._pending.context is context
    assert observer.summary()["unknown"] is True and observer.summary()["completed_count"] == 0


def test_reentrant_cursor_refusal_is_sticky_and_late_first_ack_retained(harness):
    h = harness
    observer = h.attach()
    cursor, context = h.before()
    fixed_refusal(h.before)
    assert observer.summary()["started_count"] == 1 and observer.summary()["pending_count"] == 1
    assert observer.summary()["unknown"] is True
    fixed_refusal(lambda: h.after(cursor, context))
    assert observer.summary()["completed_count"] == 1 and observer.summary()["pending_count"] == 0
    fixed_refusal(h.before)
    assert observer.summary()["started_count"] == 1


def test_caught_detach_inside_before_cannot_allow_original_dispatch(harness):
    h = harness
    observer = h.attach()
    rejected = []

    class Context:
        root_connection = h.connection
        connection = h.connection

        @property
        def compiled(self):
            rejected.append(fixed_refusal(observer.detach))
            return None

    fixed_refusal(lambda: h.before(context=Context()))
    assert len(rejected) == 1 and observer.summary()["started_count"] == h.driver_calls == 0
    assert h.registry.remove_calls == []


def test_driver_error_retains_pending_raw_refs_and_never_replaces_exception(harness):
    h = harness
    observer = h.attach()
    cursor, context = h.before()
    original = RuntimeError("synthetic_private_driver_sql_and_parameters")
    assert h.error(original, context) is None
    assert observer._errors[-1][0] is original and observer._errors[-1][1] is context
    assert observer._pending.cursor is cursor and observer._pending.context is context
    summary = observer.summary()
    assert summary["started_count"] == summary["pending_count"] == 1 and summary["completed_count"] == 0
    assert summary["stopped"] is summary["unknown"] is True and "synthetic_private" not in str(summary)
    fixed_refusal(h.before)
    fixed_refusal(observer.detach)
    assert h.registry.remove_calls == [] and observer.summary()["started_count"] == 1


@pytest.mark.parametrize("error", [RuntimeError("synthetic_private_post_exec"), asyncio.CancelledError()])
@pytest.mark.parametrize("connectionless_context", [False, True])
def test_trailing_error_or_cancel_after_ack_is_unknown_even_without_execution_context(harness, error, connectionless_context):
    h = harness
    observer = h.attach()
    _, context = h.dispatch()
    assert h.error(error, None if connectionless_context else context) is None
    summary = observer.summary()
    assert summary["completed_count"] == 1 and summary["pending_count"] == 0
    assert summary["stopped"] is summary["unknown"] is True
    fixed_refusal(observer.assert_settled)
    fixed_refusal(observer.detach)


def test_foreign_engine_error_is_ignored_including_missing_execution_context(harness):
    h = harness
    observer = h.attach()
    before = observer.summary()
    foreign = Connection()
    foreign.engine = h.connection.engine
    assert h.error(RuntimeError("synthetic_private_foreign"), None, connection=foreign) is None
    assert observer._error_listener(SimpleNamespace(connection=None,
        original_exception=RuntimeError("synthetic_private_checkout"), execution_context=None)) is None
    assert observer.summary() == before and observer._errors == []
    assert observer.assert_settled() is None


def test_owned_error_without_any_cursor_context_is_not_ignored(harness):
    observer = harness.attach()
    assert harness.error(RuntimeError("synthetic_private_native_control_error"), None) is None
    assert observer.summary()["unknown"] is observer.summary()["stopped"] is True
    assert observer.summary()["pending_count"] == observer.summary()["started_count"] == 0
    fixed_refusal(observer.detach)


def test_detach_and_settled_refuse_pending_without_removing_listeners(harness):
    observer = harness.attach()
    harness.before()
    fixed_refusal(observer.assert_settled)
    fixed_refusal(observer.detach)
    assert harness.registry.remove_calls == [] and observer.summary()["pending_count"] == 1


def test_detach_is_refused_from_engine_error_callback(harness):
    h = harness
    observer = h.attach()
    h.clock.value = 159
    context = h.context()
    original = fixed_refusal(h.before)
    rejected = []

    class ErrorContext:
        connection = h.connection
        execution_context = context

        @property
        def original_exception(self):
            rejected.append(fixed_refusal(observer.detach))
            return original

    assert observer._error_listener(ErrorContext()) is None
    assert len(rejected) == 1 and h.registry.remove_calls == []
    assert observer.summary()["unknown"] is False
    assert observer.detach() is None


@pytest.mark.parametrize("failure", ["listen", "remove"])
def test_partial_listener_failure_is_unknown_and_not_retried(harness, failure):
    h = harness
    observer = h.make()
    if failure == "listen":
        h.registry.listen_error_at = 2
        fixed_refusal(observer.attach)
        count = len(h.registry.listen_calls)
        fixed_refusal(observer.attach)
        assert len(h.registry.listen_calls) == count
    else:
        observer.attach()
        h.registry.remove_error_at = 1
        fixed_refusal(observer.detach)
        count = len(h.registry.remove_calls)
        fixed_refusal(observer.detach)
        assert len(h.registry.remove_calls) == count
    assert observer.summary()["unknown"] is observer.summary()["stopped"] is True


def test_metadata_property_error_is_fixed_without_exposing_underlying_text(harness):
    h = harness
    observer = h.attach()
    h.connection.transaction_error = RuntimeError("synthetic_private_root_error")
    error = fixed_refusal(h.before)
    assert "synthetic_private" not in str(error) and "synthetic_private" not in str(observer.summary())
    assert h.driver_calls == observer.summary()["started_count"] == 0
