"""Synthetic read-only comparison controls with terminal dispatch-stop checks.

Real cursor-boundary hooks run against a scripted event registry/connection.
Only public MigrationContext configuration and compare_metadata are stubbed;
these controls do not qualify PostgreSQL reflection or the metadata catalogue.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import importlib.util
import inspect
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa

from messenger_platform_api._media_scan_0031 import cursor_boundary


_ROOT = Path(__file__).resolve().parents[1]
_DRAFT = _ROOT / "apps/api/messenger_platform_api/_media_scan_0031/schema_comparison.py"
_DTO_FIELDS = {"schema_head", "database_oid", "difference_count", "settled", "observer_summary",
    "framework_private_result_close_claimed"}
_SCOPE = {
    "database_name": "owned_fixture", "database_oid": 12345, "administrator": "postgres", "login": "postgres",
    "backend_pid": 250, "isolation": "repeatable read", "read_only": "on", "schemas": ["pg_catalog", "public"],
    "snapshot": "100:110:101,105", "virtual_xids": ["0/7"], "statement_ms": 2000, "lock_ms": 1000,
    "encoding": "UTF8", "timezone": "UTC",
}


def _load():
    spec = importlib.util.spec_from_file_location("_schema_comparison_" + uuid4().hex, _DRAFT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Registry:
    def __init__(self):
        self.active, self.added, self.removed = [], [], []

    def listen(self, target, name, listener):
        self.active.append((target, name, listener))
        self.added.append((target, name, listener))

    def remove(self, target, name, listener):
        matches = [index for index, row in enumerate(self.active)
            if row[0] is target and row[1] == name and row[2] is listener]
        assert len(matches) == 1
        self.active.pop(matches[0])
        self.removed.append((target, name, listener))

    def fire(self, target, name, *arguments):
        for registered, event_name, listener in list(self.active):
            if registered is target and event_name == name:
                listener(*arguments)


class Result:
    def __init__(self, harness, label, rows):
        self.harness, self.label, self.rows, self.closed = harness, label, rows, False

    def mappings(self):
        self.harness.hook("mappings:" + self.label)
        return self

    def all(self):
        self.harness.hook("rows:" + self.label)
        return self.rows

    def close(self):
        self.closed = True
        self.harness.hook("close:" + self.label)
        return None


class Connection:
    def __init__(self, harness):
        self.harness = harness
        self.closed, self.invalidated, self.active = False, False, True
        self.transaction = SimpleNamespace(is_active=True)
        self.dialect = SimpleNamespace(name="postgresql", driver="asyncpg", paramstyle="numeric_dollar",
            default_schema_name="public")
        self.engine = object()
        self.scope, self.head, self.forbidden = deepcopy(_SCOPE), "0030", []

    def get_transaction(self):
        return self.transaction

    def in_transaction(self):
        return self.active

    def exec_driver_sql(self, statement):
        h = self.harness
        assert statement in {h.module._SCOPE_SQL, h.module._HEAD_SQL}
        label = "scope" if statement == h.module._SCOPE_SQL else "head"
        rows = [deepcopy(self.scope)] if label == "scope" else [{"version_num": self.head}]
        return h.dispatch(label, rows)

    def close(self):
        self.forbidden.append("close")
        raise AssertionError("comparison cannot close a connection")

    def commit(self):
        self.forbidden.append("commit")
        raise AssertionError("comparison cannot commit")

    def rollback(self):
        self.forbidden.append("rollback")
        raise AssertionError("comparison cannot roll back")

    def begin(self):
        self.forbidden.append("begin")
        raise AssertionError("comparison cannot begin")


class Harness:
    def __init__(self, module):
        self.module, self.clock, self.registry = module, 100.0, Registry()
        self.connection = Connection(self)
        self.calls, self.results, self.hooks, self.metadata_calls, self.configure_calls = [], [], {}, [], []
        self.diff, self.owner, self.compare_error = [], None, None

    def hook(self, stage):
        callback = self.hooks.get(stage)
        if callback is not None:
            callback()

    def dispatch(self, label, rows, *, compiled=None):
        connection = self.connection
        cursor = object()
        context = SimpleNamespace(root_connection=connection, connection=connection, compiled=compiled)
        statement = "SELECT synthetic_private_catalogue"
        self.calls.append(label)
        try:
            self.registry.fire(connection, "before_cursor_execute", connection, cursor, statement, (), context, False)
            self.hook("dispatch:" + label)
            self.registry.fire(connection, "after_cursor_execute", connection, cursor, statement, (), context, False)
        except BaseException as error:
            self.registry.fire(connection.engine, "handle_error", SimpleNamespace(connection=connection,
                original_exception=error, execution_context=context))
            raise
        result = Result(self, label, rows)
        self.results.append(result)
        self.hook("return:" + label)
        return result

    def metadata(self, kind):
        self.metadata_calls.append(kind)
        self.hook("metadata")
        metadata = sa.MetaData()
        sa.Table("synthetic_private_model", metadata, sa.Column("id", sa.Integer, primary_key=True))
        return metadata

    def configure(self, *, connection, opts):
        self.configure_calls.append((connection, opts))
        self.hook("configure")
        return SimpleNamespace(connection=connection, opts=opts)

    def compare(self, context, metadata):
        assert context.connection is self.connection and type(metadata) is sa.MetaData
        self.hook("before_compare")
        self.dispatch("framework", [], compiled=object())
        if self.compare_error is not None:
            raise self.compare_error
        self.hook("after_compare")
        return self.diff

    def make(self, **overrides):
        arguments = {"expected_database": "owned_fixture", "expected_database_oid": 12345, "deadline": 160.0}
        arguments.update(overrides)
        self.owner = self.module.ReadOnlySchemaComparison(self.connection, **arguments)
        return self.owner


@pytest.fixture
def harness(monkeypatch):
    module = _load()
    h = Harness(module)
    monkeypatch.setattr(module, "_now", lambda: h.clock)
    monkeypatch.setattr(cursor_boundary, "_now", lambda: h.clock)
    monkeypatch.setattr(cursor_boundary.event, "listen", h.registry.listen)
    monkeypatch.setattr(cursor_boundary.event, "remove", h.registry.remove)
    monkeypatch.setattr(module, "_previous_metadata", lambda: h.metadata("previous"))
    monkeypatch.setattr(module, "_scanner_metadata", lambda: h.metadata("scanner"))
    monkeypatch.setattr(module, "MigrationContext", SimpleNamespace(configure=h.configure))
    monkeypatch.setattr(module, "compare_metadata", h.compare)
    yield h
    assert h.connection.forbidden == []


def fixed(h, operation):
    with pytest.raises(h.module.SchemaComparisonError) as caught:
        operation()
    assert caught.value.args == ("media_scan_schema_comparison_invalid",)
    assert caught.value.__cause__ is None
    return caught.value


def test_constructor_zero_sql_and_original_deadline_is_read_only(harness):
    h = harness
    owner = h.make()
    assert h.calls == h.metadata_calls == h.configure_calls == h.registry.added == []
    assert owner.deadline == 160.0 and owner.phase == "new" and owner.settled is owner.unknown is False
    assert owner._connection is h.connection and owner._transaction is h.connection.transaction
    with pytest.raises(AttributeError):
        owner.deadline = 999.0


@pytest.mark.parametrize(("argument", "value"), [
    ("expected_database", "other\0db"), ("expected_database", True), ("expected_database_oid", True),
    ("expected_database_oid", 0), ("expected_database_oid", 2**32), ("deadline", True),
    ("deadline", float("nan")), ("deadline", float("inf")),
])
def test_constructor_refusal_has_zero_hooks_sql_or_metadata(harness, argument, value):
    h = harness
    fixed(h, lambda: h.make(**{argument: value}))
    assert h.calls == h.registry.added == h.metadata_calls == h.configure_calls == []


def test_comparison_binds_explicit_owner_and_login_for_configured_database(harness):
    h = harness
    h.connection.scope.update(database_name="Owner-Database", administrator="schema-owner", login="migration-login")
    owner = h.make(expected_database="Owner-Database", expected_roles=("schema-owner", "migration-login"))
    assert owner.check_previous()["difference_count"] == 0


@pytest.mark.parametrize(("field", "value"), [
    ("name", "sqlite"), ("driver", "psycopg"), ("paramstyle", "named"),
    ("default_schema_name", "pg_catalog"),
])
def test_constructor_rejects_wrong_dialect_or_reflection_default_schema(harness, field, value):
    h = harness
    setattr(h.connection.dialect, field, value)
    fixed(h, h.make)
    assert h.calls == h.registry.added == []


@pytest.mark.parametrize(("head", "method", "kind"), [
    ("0030", "check_previous", "previous"), ("0031", "check_scanner", "scanner"),
])
@pytest.mark.parametrize("nonempty", [False, True])
def test_completed_comparison_and_known_drift_both_return_safe_settled_dto(harness, head, method, kind, nonempty):
    h = harness
    h.connection.head = head
    if nonempty:
        h.diff = [("remove_column", None, "synthetic_private_table", object())]
    before_scope = deepcopy(h.connection.scope)
    owner = h.make()
    summary = getattr(owner, method)()
    assert set(summary) == _DTO_FIELDS
    assert summary["schema_head"] == head and summary["database_oid"] == 12345
    assert summary["difference_count"] == int(nonempty) and summary["settled"] is True
    assert summary["framework_private_result_close_claimed"] is False
    assert owner._diffs is h.diff and owner.phase == "compared" and owner.unknown is False and owner.settled is True
    assert owner._observer_detach_ack is True and h.registry.active == [] and len(h.registry.removed) == 3
    assert len(owner._results) == 6 and all(result.closed is True for result in owner._results)
    assert h.calls == ["scope", "head", "scope", "framework", "scope", "head", "scope"]
    assert h.metadata_calls == [kind] and h.connection.scope == before_scope
    assert h.configure_calls == [(h.connection, {"compare_type": True, "compare_server_default": False,
        "include_schemas": False, "version_table": "alembic_version", "version_table_schema": None})]
    observer = summary["observer_summary"]
    assert observer["started_count"] == observer["completed_count"] == 7
    assert observer["pending_count"] == observer["core_update_count"] == observer["core_other_count"] == 0
    assert observer["core_select_count"] == 1 and observer["driver_count"] == 6
    assert observer["detached"] is True and observer["attached"] is observer["stopped"] is observer["unknown"] is False
    assert "synthetic_private" not in repr(summary)
    observer["core_select_count"] = 999
    assert owner._summary["observer_summary"]["core_select_count"] == 1


@pytest.mark.parametrize(("head", "method"), [("0031", "check_previous"), ("0030", "check_scanner"),
    ("0032", "check_scanner"), ("0031\n", "check_scanner")])
def test_fixed_entrypoints_refuse_wrong_real_head_before_comparator(harness, head, method):
    h = harness
    h.connection.head = head
    owner = h.make()
    fixed(h, lambda: getattr(owner, method)())
    assert h.calls == ["scope", "head"] and h.metadata_calls == h.configure_calls == []
    assert owner.unknown is True and owner.settled is False and h.registry.removed == []


@pytest.mark.parametrize(("field", "value"), [
    ("database_name", "foreign_fixture"), ("database_oid", True), ("database_oid", 12346),
    ("backend_pid", True), ("backend_pid", 0), ("administrator", "runtime"), ("login", "runtime"),
    ("isolation", "read committed"), ("read_only", "off"), ("schemas", ["public", "pg_catalog"]),
    ("schemas", ("pg_catalog", "public")), ("encoding", "LATIN1"), ("timezone", ""),
    ("statement_ms", True), ("statement_ms", 2001), ("lock_ms", 1001), ("lock_ms", 0),
    ("snapshot", "0100:110:"), ("snapshot", "111:110:"), ("snapshot", "100:110:105,101"),
    ("snapshot", "100:110:101,101"), ("snapshot", "100:110:110"),
    ("snapshot", "18446744073709551616:18446744073709551616:"),
    ("virtual_xids", []), ("virtual_xids", ["1/7", "2/8"]), ("virtual_xids", ["01/7"]),
    ("virtual_xids", ["1/0"]), ("virtual_xids", ["4294967296/1"]),
])
def test_scope_codec_is_exact_before_any_framework_introspection(harness, field, value):
    h = harness
    h.connection.scope[field] = value
    owner = h.make()
    fixed(h, owner.check_previous)
    assert h.calls == ["scope"] and h.metadata_calls == h.configure_calls == []
    assert h.registry.removed == [] and owner.unknown is True


@pytest.mark.parametrize(("field", "value"), [
    ("backend_pid", 251), ("snapshot", "100:111:101,105"), ("virtual_xids", ["0/8"]),
    ("timezone", "Europe/London"), ("statement_ms", 1999), ("lock_ms", 999),
])
def test_same_python_root_cannot_hide_changed_physical_scope_after_comparison(harness, field, value):
    h = harness
    root = h.connection.transaction
    h.hooks["after_compare"] = lambda: h.connection.scope.update({field: value})
    owner = h.make()
    fixed(h, owner.check_previous)
    assert h.connection.transaction is root and h.calls == ["scope", "head", "scope", "framework", "scope"]
    assert owner._diffs is h.diff and h.registry.removed == [] and owner.unknown is True


def test_head_change_is_followed_by_no_further_scope_or_detach(harness):
    h = harness
    h.hooks["after_compare"] = lambda: setattr(h.connection, "head", "0031")
    owner = h.make()
    fixed(h, owner.check_previous)
    assert h.calls == ["scope", "head", "scope", "framework", "scope", "head"]
    assert h.registry.removed == [] and owner._diffs is h.diff


def test_final_scope_after_head_query_detects_raw_restart(harness):
    h = harness
    heads = []

    def after_head():
        heads.append(1)
        if len(heads) == 2:
            h.connection.scope["virtual_xids"] = ["0/8"]

    h.hooks["return:head"] = after_head
    owner = h.make()
    fixed(h, owner.check_previous)
    assert h.calls[-2:] == ["head", "scope"] and h.registry.removed == []


def test_diff_normal_return_is_retained_before_late_postcheck_with_no_followup_sql(harness):
    h = harness
    h.diff = [("remove_column", "synthetic_private")]
    h.hooks["after_compare"] = lambda: setattr(h, "clock", 160.0)
    owner = h.make()
    fixed(h, owner.check_previous)
    assert owner._diffs is h.diff and ("compare_metadata", h.diff) in owner._returns
    assert h.calls == ["scope", "head", "scope", "framework"] and h.registry.removed == []
    assert owner.unknown is True and owner.settled is False


@pytest.mark.parametrize("stage", ["return:scope", "rows:scope", "close:scope"])
def test_owned_raw_return_retained_before_late_check_and_no_followup_cleanup(harness, stage):
    h = harness
    h.hooks[stage] = lambda: setattr(h, "clock", 160.0)
    owner = h.make()
    fixed(h, owner.check_previous)
    assert h.calls == ["scope"] and len(owner._results) == 1 and h.registry.removed == []
    assert owner.unknown is True
    expected = {"return:scope": "execute:scope", "rows:scope": "rows:scope", "close:scope": "close:scope"}[stage]
    assert owner._returns[-2][0] == expected
    assert owner._returns[-1] == ("observer_stop", None)
    assert owner._results[0].closed is (stage == "close:scope")


@pytest.mark.parametrize("cancel", [False, True])
def test_unexpected_comparator_error_or_cancellation_retains_original_observer_and_objects(harness, cancel):
    h = harness
    error = asyncio.CancelledError() if cancel else RuntimeError("synthetic_private_driver_failure")
    h.compare_error = error
    owner = h.make()
    if cancel:
        with pytest.raises(asyncio.CancelledError) as caught:
            owner.check_previous()
        assert caught.value is error
    else:
        fixed(h, owner.check_previous)
    assert error in owner._errors and owner._pending == "compare_metadata"
    assert owner._connection is h.connection and owner._transaction is h.connection.transaction
    assert h.calls == ["scope", "head", "scope", "framework"] and h.registry.removed == []
    assert owner.unknown is True and owner.phase == "failed" and owner.settled is False
    assert ("observer_stop", None) in owner._returns
    assert owner._observer.summary()["stopped"] is owner._observer.summary()["unknown"] is True


def test_reentrant_refusal_caught_by_fake_comparator_cannot_resume_original(harness):
    h = harness
    owner = h.make()
    h.hooks["after_compare"] = lambda: fixed(h, owner.check_scanner)
    fixed(h, owner.check_previous)
    assert h.calls == ["scope", "head", "scope", "framework"] and owner._diffs is h.diff
    assert owner.unknown is True and h.registry.removed == []


def test_caught_reentrant_refusal_before_compare_dispatch_stops_original_observer_before_driver(harness):
    h = harness
    owner = h.make()
    driver_actions = []
    h.hooks["dispatch:framework"] = lambda: driver_actions.append("driver_was_called")
    h.hooks["before_compare"] = lambda: fixed(h, owner.check_scanner)
    fixed(h, owner.check_previous)
    assert driver_actions == [] and all(result.label != "framework" for result in h.results)
    assert h.calls == ["scope", "head", "scope", "framework"]  # Last arrival refused before the driver.
    assert len(owner._observer._records) == len(owner._observer._completed) == 3
    assert owner._observer._pending is None and owner._diffs is None
    assert owner._observer.summary()["stopped"] is owner._observer.summary()["unknown"] is True
    assert owner.phase == "failed" and owner.unknown is True and owner.settled is False
    assert ("observer_stop", None) in owner._returns and h.registry.removed == []


def test_replacement_python_root_refuses_before_comparator_dispatch(harness):
    h = harness
    h.hooks["before_compare"] = lambda: setattr(h.connection, "transaction", SimpleNamespace(is_active=True))
    owner = h.make()
    fixed(h, owner.check_previous)
    # The real observer stops the synthetic framework dispatch before its driver.
    assert owner.unknown is True and h.registry.removed == []
    assert owner._transaction is not h.connection.transaction


def test_duplicate_entrypoint_has_zero_additional_io_and_no_head_override(harness):
    h = harness
    owner = h.make()
    owner.check_previous()
    calls, removed = list(h.calls), list(h.registry.removed)
    fixed(h, owner.check_scanner)
    assert h.calls == calls and h.registry.removed == removed
    assert list(inspect.signature(owner.check_previous).parameters) == []
    assert list(inspect.signature(owner.check_scanner).parameters) == []
    assert "expected_head" not in inspect.signature(h.module.ReadOnlySchemaComparison).parameters


def test_expired_original_deadline_refuses_before_hook_registration(harness):
    h = harness
    owner = h.make(deadline=101.0)
    fixed(h, owner.check_previous)
    assert h.calls == h.registry.added == h.metadata_calls == h.configure_calls == []
    assert owner.unknown is True


@pytest.mark.parametrize("stage", ["dispatch:scope", "mappings:scope", "rows:scope", "close:scope"])
def test_owned_driver_materialization_or_close_exception_never_triggers_automatic_teardown(harness, stage):
    h = harness
    error = RuntimeError("synthetic_private_result_failure")

    def fail():
        raise error

    h.hooks[stage] = fail
    owner = h.make()
    fixed(h, owner.check_previous)
    assert error in owner._errors and h.calls == ["scope"] and h.registry.removed == []
    assert owner.unknown is True and owner.settled is False
    assert len(owner._results) == (0 if stage == "dispatch:scope" else 1)


@pytest.mark.parametrize("value", [None, (), "synthetic_private_diff", 0, True])
def test_malformed_normal_diff_is_retained_but_never_qualified_or_detached(harness, value):
    h = harness
    h.diff = value
    owner = h.make()
    fixed(h, owner.check_previous)
    assert owner._diffs is value and owner.unknown is True and owner.settled is False
    assert h.calls == ["scope", "head", "scope", "framework"] and h.registry.removed == []


@pytest.mark.parametrize(("field", "value"), [("started_count", True), ("core_select_count", True),
    ("pending_count", 1), ("core_update_count", 1), ("core_other_count", 1), ("unknown", 0)])
def test_observer_summary_requires_strict_counts_and_readonly_known_settlement(harness, field, value):
    h = harness
    owner = h.make()

    def poison():
        original = owner._observer.summary

        def summary():
            return {**original(), field: value}

        owner._observer.summary = summary

    h.hooks["after_compare"] = poison
    fixed(h, owner.check_previous)
    assert owner._diffs is h.diff and h.calls == ["scope", "head", "scope", "framework"]
    assert h.registry.removed == [] and owner.unknown is True
