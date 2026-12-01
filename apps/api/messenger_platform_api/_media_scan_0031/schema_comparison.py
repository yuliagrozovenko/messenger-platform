"""Read-only schema comparison on an original caller-owned transaction.

The caller already owns an active PostgreSQL/asyncpg RR/RO transaction with
2s/1s bounded LOCAL settings. This module never connects, changes settings,
begins/finalizes transactions, or closes a connection/pool. Retain the instance
before calling either one-shot method, including on failure/cancellation.
The caller provides exclusive connection use and retains the LOCAL setup ACKs;
scope SELECTs observe effective limits, not the provenance of matching GUCs.

Public compare_metadata does not consult a registered Alembic graph head.
A normal return proves comparison completion, including a nonempty diff list;
difference_count must be checked separately by the caller after run_sync has
returned normally. Raw diffs remain private and may contain schema/SQL details.
The cursor observer covers dispatch returns, not every framework-private result
materialization/close. Only this owner's scope/head results are explicitly closed.
"""
from __future__ import annotations

import math
import re
import time

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
import sqlalchemy as sa

from messenger_platform_api._media_scan_0031.cursor_boundary import CursorDispatchBoundary


__all__ = ["ReadOnlySchemaComparison", "SchemaComparisonError"]
_now = time.monotonic
_VIRTUAL_XID = re.compile(r"(?:0|[1-9][0-9]*)/[1-9][0-9]*\Z", re.ASCII)
_SNAPSHOT = re.compile(r"[0-9]{1,20}:[0-9]{1,20}:(?:[0-9]{1,20}(?:,[0-9]{1,20})*)?\Z", re.ASCII)
_SCOPE_SQL = """SELECT current_database() AS database_name,current_user::text AS administrator,
    session_user::text AS login,pg_backend_pid() AS backend_pid,
    current_setting('transaction_isolation') AS isolation,current_setting('transaction_read_only') AS read_only,
    current_schemas(true) AS schemas,pg_current_snapshot()::text AS snapshot,
    ARRAY(SELECT l.virtualxid::text FROM pg_catalog.pg_locks l WHERE l.pid=pg_backend_pid()
        AND l.locktype='virtualxid' AND l.mode='ExclusiveLock' AND l.granted ORDER BY 1) AS virtual_xids,
    (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=current_database()) AS database_oid,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='statement_timeout') AS statement_ms,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='lock_timeout') AS lock_ms,
    current_setting('server_encoding') AS encoding,current_setting('TimeZone') AS timezone"""
_HEAD_SQL = "SELECT version_num FROM public.alembic_version ORDER BY version_num"
_SCOPE_FIELDS = frozenset(("database_name", "administrator", "login", "backend_pid", "isolation", "read_only",
    "schemas", "snapshot", "virtual_xids", "database_oid", "statement_ms", "lock_ms", "encoding", "timezone"))
_OBSERVER_FLAGS = frozenset(("stopped", "unknown", "attached", "detached"))
_OBSERVER_COUNTS = frozenset(("started_count", "completed_count", "pending_count", "core_select_count",
    "core_update_count", "driver_count", "core_other_count"))


class SchemaComparisonError(RuntimeError):
    """Fixed refusal; raw SQL, diffs and driver exceptions remain private."""

    def __init__(self):
        super().__init__("media_scan_schema_comparison_invalid")


def _pg_name(value):
    return type(value) is str and "\0" not in value and 1 <= len(value.encode("utf-8")) <= 63


def _previous_metadata():
    from messenger_platform_api.schema import metadata

    copied = sa.MetaData()
    for table in metadata.sorted_tables:
        table.to_metadata(copied)
    return copied


def _scanner_metadata():
    from messenger_platform_api.schema import metadata
    from messenger_platform_api._media_scan_0031.models import compose_scanner_metadata

    return compose_scanner_metadata(metadata)


class ReadOnlySchemaComparison:
    """One shot: check_previous for genuine0030 OR check_scanner for genuine0031.

    Both methods return the same exact six-key counts/flags DTO after normal
    comparator return, final physical witness and known observer detachment.
    Nonzero difference_count is completed drift evidence, not a clean schema.
    No DTO claims caller COMMIT or framework-private CursorResult.close coverage.
    """

    def __init__(self, connection, *, expected_database, expected_database_oid, deadline,
            expected_roles=("postgres", "postgres")):
        self._connection, self._transaction = connection, None
        self._database, self._database_oid, self._deadline = expected_database, expected_database_oid, deadline
        self._roles = expected_roles
        self._phase, self._stopped, self._unknown, self._settled = "new", False, False, False
        self._pending, self._base_scope, self._head = None, None, None
        self._observer, self._observer_detach_ack = None, False
        self._metadata, self._context, self._diffs, self._summary = None, None, None, None
        self._returns, self._results, self._mappings, self._rows, self._errors = [], [], [], [], []
        self._observer_summaries = []
        try:
            self._require(_pg_name(expected_database))
            self._require(type(expected_database_oid) is int and 0 < expected_database_oid < 2**32)
            self._require(type(expected_roles) is tuple and len(expected_roles) == 2
                and all(_pg_name(value) for value in expected_roles))
            self._require(type(deadline) in (int, float) and math.isfinite(deadline))
            self._require(connection.dialect.name == "postgresql" and connection.dialect.driver == "asyncpg"
                and connection.dialect.paramstyle == "numeric_dollar" and connection.dialect.default_schema_name == "public"
                and connection.closed is False and connection.invalidated is False
                and connection.in_transaction() is True)
            self._transaction = connection.get_transaction()
            self._require(self._transaction is not None and self._transaction.is_active is True)
        except BaseException as error:
            self._failure(error, unknown=False)

    @property
    def deadline(self):
        return self._deadline

    @property
    def phase(self):
        return self._phase

    @property
    def unknown(self):
        return self._unknown

    @property
    def settled(self):
        return self._settled

    def _require(self, value):
        if value is not True:
            raise SchemaComparisonError() from None

    def _failure(self, error, *, unknown=True):
        self._errors.append(error)
        self._stopped = True
        self._settled = False
        self._unknown = self._unknown or unknown or self._pending is not None or self._observer is not None
        self._phase = "failed"
        if self._observer is not None:
            # Share the terminal stop decision with internal framework dispatch.
            # A comparator may catch our reentrant refusal before issuing its
            # next cursor call. Stop the ORIGINAL retained observer now, without
            # SQL/detach/cancel, instead of waiting for compare_metadata to return.
            try:
                value = self._observer.stop()
                self._returns.append(("observer_stop", value))
            except BaseException as stop_error:
                self._errors.append(stop_error)
        if isinstance(error, Exception):
            raise SchemaComparisonError() from None
        raise error

    def _check(self, *, sql=True):
        self._require(not self._stopped and not self._unknown and self._phase == "checking")
        self._require(_now() < self._deadline - (2.0 if sql else 0.001))
        connection = self._connection
        self._require(connection.closed is False and connection.invalidated is False
            and connection.in_transaction() is True and connection.get_transaction() is self._transaction
            and self._transaction.is_active is True
            and connection.dialect.name == "postgresql" and connection.dialect.driver == "asyncpg"
            and connection.dialect.paramstyle == "numeric_dollar" and connection.dialect.default_schema_name == "public")
        self._require(not self._stopped and not self._unknown)

    def _call(self, label, factory, *, sql=False, record=None):
        self._check(sql=sql)
        self._require(self._pending is None)
        self._pending = label
        value = factory()
        # Retain every normal raw return, including diffs/results/close ACK,
        # BEFORE a late deadline or original-transaction postcheck can refuse.
        self._returns.append((label, value))
        if record is not None:
            record(value)
        self._pending = None
        self._check(sql=False)
        return value

    def _fetch(self, label, statement):
        result = self._call("execute:" + label, lambda: self._connection.exec_driver_sql(statement), sql=True,
            record=self._results.append)
        mapping = self._call("mappings:" + label, result.mappings, record=self._mappings.append)
        rows = self._call("rows:" + label, mapping.all, record=self._rows.append)
        normalized = self._call("normalize:" + label, lambda: [dict(row) for row in rows])
        self._require(type(rows) is list)
        value = self._call("close:" + label, result.close)
        self._require(value is None and result.closed is True)
        return normalized

    def _scope(self):
        rows = self._fetch("scope", _SCOPE_SQL)
        self._require(len(rows) == 1 and set(rows[0]) == _SCOPE_FIELDS
            and all(type(key) is str for key in rows[0]))
        scope = rows[0]
        self._require(all(type(scope[key]) is str for key in
            ("database_name", "administrator", "login", "isolation", "read_only", "encoding", "timezone")))
        self._require(scope["database_name"] == self._database and (scope["administrator"], scope["login"]) == self._roles
            and scope["isolation"] == "repeatable read" and scope["read_only"] == "on"
            and type(scope["schemas"]) is list and scope["schemas"] == ["pg_catalog", "public"]
            and scope["encoding"] == "UTF8"
            and 1 <= len(scope["timezone"]) <= 128
            and type(scope["backend_pid"]) is type(scope["database_oid"]) is int
            and 0 < scope["backend_pid"] < 2**32 and scope["database_oid"] == self._database_oid
            and type(scope["statement_ms"]) is type(scope["lock_ms"]) is int
            and 1 <= scope["statement_ms"] <= 2000 and 1 <= scope["lock_ms"] <= min(1000, scope["statement_ms"]))
        snapshot, virtual = scope["snapshot"], scope["virtual_xids"]
        self._require(type(snapshot) is str and len(snapshot) <= 262144 and _SNAPSHOT.fullmatch(snapshot) is not None
            and type(virtual) is list and len(virtual) == 1 and type(virtual[0]) is str
            and len(virtual[0]) <= 128 and _VIRTUAL_XID.fullmatch(virtual[0]) is not None)
        parts = snapshot.split(":")
        numbers = parts[:2] + (parts[2].split(",") if parts[2] else [])
        self._require(all(str(int(item)) == item and int(item) < 2**64 for item in numbers))
        lower, upper = map(int, parts[:2])
        active = [int(item) for item in parts[2].split(",")] if parts[2] else []
        self._require(lower <= upper and active == sorted(set(active))
            and all(lower <= item < upper for item in active)
            and all(int(item) < 2**32 for item in virtual[0].split("/")))
        normalized = tuple((key, tuple(value) if type(value) is list else value) for key, value in sorted(scope.items()))
        if self._base_scope is None:
            self._base_scope = normalized
        else:
            self._require(normalized == self._base_scope)

    def _boundary(self, head):
        self._scope()
        self._require(self._fetch("head", _HEAD_SQL) == [{"version_num": head}])
        self._scope()  # Final snapshot/virtual-XID witness follows the head query.

    def _observer_state(self, *, detached, complete=False):
        value = self._call("observer_summary", self._observer.summary, record=self._observer_summaries.append)
        self._require(type(value) is dict and set(value) == _OBSERVER_FLAGS | _OBSERVER_COUNTS
            and all(type(value[key]) is bool for key in _OBSERVER_FLAGS)
            and all(type(value[key]) is int and value[key] >= 0 for key in _OBSERVER_COUNTS)
            and value["pending_count"] == 0 and value["stopped"] is value["unknown"] is False
            and value["attached"] is (not detached) and value["detached"] is detached
            and value["started_count"] == value["completed_count"]
            and value["started_count"] == sum(value[key] for key in
                ("core_select_count", "core_update_count", "driver_count", "core_other_count"))
            and value["core_update_count"] == value["core_other_count"] == 0)
        if complete:
            self._require(value["core_select_count"] >= 1)
        return dict(value)

    def check_previous(self):
        return self._run("0030", _previous_metadata)

    def check_scanner(self):
        return self._run("0031", _scanner_metadata)

    def _run(self, head, metadata_factory):
        if self._phase != "new":
            self._failure(SchemaComparisonError(), unknown=self._phase == "checking")
        self._phase, self._head = "checking", head
        try:
            self._check()
            observer = CursorDispatchBoundary(self._connection, deadline=self._deadline)
            self._observer = observer  # Retain before attach or any SQL.
            self._require(self._call("observer_attach", observer.attach) is None)
            self._observer_state(detached=False)
            self._boundary(head)
            self._call("metadata", metadata_factory, record=lambda value: setattr(self, "_metadata", value))
            self._require(type(self._metadata) is sa.MetaData)
            self._call("migration_context", lambda: MigrationContext.configure(connection=self._connection, opts={
                "compare_type": True, "compare_server_default": False, "include_schemas": False,
                # Reflection/metadata use the unqualified default-schema key.
                # Alembic excludes its version table using that SAME None key;
                # 'public' here would expose it as a spurious remove_table diff.
                "version_table": "alembic_version", "version_table_schema": None}),
                record=lambda value: setattr(self, "_context", value))
            self._call("compare_metadata", lambda: compare_metadata(self._context, self._metadata), sql=True,
                record=lambda value: setattr(self, "_diffs", value))
            self._require(type(self._diffs) is list)
            self._require(self._call("observer_settled", observer.assert_settled) is None)
            self._observer_state(detached=False, complete=True)
            self._boundary(head)
            self._require(all(result.closed is True for result in self._results))
            self._require(self._call("observer_settled", observer.assert_settled) is None)
            self._observer_state(detached=False, complete=True)
            value = self._call("observer_detach", observer.detach,
                record=lambda raw: setattr(self, "_observer_detach_ack", raw is None))
            self._require(value is None and self._observer_detach_ack is True)
            observer_summary = self._observer_state(detached=True, complete=True)
            self._check(sql=False)
            self._summary = {"schema_head": head, "database_oid": self._database_oid,
                "difference_count": len(self._diffs), "settled": True, "observer_summary": observer_summary,
                "framework_private_result_close_claimed": False}
            self._phase, self._stopped, self._settled = "compared", True, True
            return {**self._summary, "observer_summary": dict(observer_summary)}
        except BaseException as error:
            # No finally teardown: unknown, late and cancellation retain all
            # original objects, pending operation and installed listener refs.
            self._failure(error)
