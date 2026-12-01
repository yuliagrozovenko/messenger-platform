"""Scripted boundaries for independent0031 CODE capture; no PG evidence.

Root alone imports/runs this file. The exact project Python source is the only
file input. No ignored DATA/capture/dump/artifact fixture, app SQL, model or pin
is read. Both collector transports below return deliberately invalid empty
catalogues: no source test approves them or claims role/catalogue correctness.
Transactions, snapshots, restarts and savepoints are scripted state changes.
These cases do not qualify PostgreSQL SQL, a real exported snapshot or native AV.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest


ADMIN = "synthetic_capture_admin"
DATABASE = "synthetic_owned_scan31"
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
TARGET_SHA256 = "b8b0ad767e7366e8bc1424f960030f71620e8e699c4bb28e295b49f29e5bdf3e"
CATALOGUE = frozenset("""schema_head tables functions triggers policies constraints indexes columns
privileges column_privileges function_privileges role_state function_acls table_acls column_acls
default_acls schema_acls nonpublic_owner_acls principal_table_privileges principal_column_privileges
principal_function_privileges principal_schema_privileges principal_default_acls principal_object_acls
principal_ownership revision_protections table_storage parameter_acls ownership_boundary
principal_sequence_privileges principal_extra_acls""".split())
SHARED = frozenset(("role_flags", "membership_edges", "role_setting_counts", "database_scope",
    "global_ownership", "system_functions"))
CODES = frozenset("""media_scan_catalog_arguments_invalid media_scan_catalog_group_shape
media_scan_catalog_roles_invalid media_scan_catalog_schema_head media_scan_catalog_schema_incomplete
media_scan_catalog_scope_changed media_scan_catalog_scope media_scan_catalog_shape
media_scan_catalog_shared_shape media_scan_catalog_snapshot_required media_scan_catalog_sql""".split())
_UNSET = object()


class ReadFault(Exception):
    """Synthetic driver failure with text that must never become a diagnostic."""


class Connection:
    """Only scripted metadata responses; never creates or owns a real connection."""

    def __init__(self):
        self.active = True
        self.scope = {"database_name": DATABASE, "administrator": ADMIN, "backend_pid": 123,
            "isolation": "repeatable read", "read_only": "on", "schemas": ["pg_catalog", "public"],
            "encoding": "UTF8", "timezone": "Asia/Novosibirsk", "virtual_xids": ["7/42"],
            "snapshot": "4294967301:4294967305:4294967302,4294967304", "database_oid": 999,
            "statement_ms": 5000, "lock_ms": 1000}
        self.heads = [{"version_num": "0031"}]
        self.scope_rows = _UNSET
        self.head_replies = {}
        self.calls = []
        self.scope_reads = self.head_reads = 0
        self.failures = {}
        self.events = []
        self.nested_savepoints = 0
        self.present_tables = 0
        self.raw_metadata = False
        self.database_rows = [{"database_name": DATABASE, "database_oid": 999, "owner": ADMIN,
            "datallowconn": True, "datconnlimit": -1}]

    def is_in_transaction(self):
        return self.active

    def restart_same_backend_and_snapshot(self):
        # Deliberately keep every projected field except the virtual transaction.
        self.events.extend(("COMMIT", "BEGIN"))
        self.scope["virtual_xids"] = ["7/43"]

    def nested_savepoint(self):
        self.events.extend(("SAVEPOINT", "ROLLBACK TO SAVEPOINT", "RELEASE SAVEPOINT"))
        self.nested_savepoints += 1

    def record(self, method, statement, parameters):
        assert type(statement) is str and type(parameters) is tuple
        self.calls.append((method, statement, parameters))
        error = self.failures.get(len(self.calls))
        if error is not None:
            raise error

    async def fetch(self, statement, *parameters):
        self.record("fetch", statement, parameters)
        if "pg_current_snapshot()::text AS snapshot" in statement:
            self.scope_reads += 1
            assert parameters == () and "l.pid=pg_backend_pid()" in statement
            assert "pg_current_xact_id(" not in statement and "pg_export_snapshot(" not in statement
            return deepcopy([self.scope] if self.scope_rows is _UNSET else self.scope_rows)
        if statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num":
            self.head_reads += 1
            return deepcopy(self.head_replies.get(self.head_reads, self.heads))
        if self.raw_metadata:
            if statement.startswith("SELECT d.datname AS database_name,d.oid::bigint AS database_oid,"):
                return deepcopy(self.database_rows)
            return []  # Invalid real metadata, not an approved empty baseline.
        raise AssertionError("unexpected scripted metadata command")

    async def fetchval(self, statement, *parameters):
        self.record("fetchval", statement, parameters)
        if statement == "SHOW transaction_isolation":
            return self.scope["isolation"]
        if statement == "SHOW transaction_read_only":
            return self.scope["read_only"]
        if statement.startswith("SELECT count(*) FROM pg_class WHERE relnamespace='public'::regnamespace"):
            return self.present_tables
        raise AssertionError("unexpected scripted scalar command")


@pytest.fixture
def target():
    # Explicit project CODE target; no captured schema DATA is imported.
    path = Path(__file__).resolve().parents[1] / "scripts/media_scan_0031_capture.py"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == TARGET_SHA256
    name = "_media_scan_capture_boundary_" + uuid4().hex
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(name, None)


@pytest.fixture(params=("catalogue", "shared"))
def boundary(target, monkeypatch, request):
    kind = request.param
    catalogue = {name: [] for name in CATALOGUE}
    catalogue["schema_head"] = "0031"
    catalogue["revision_protections"] = {}
    shared = {name: [] for name in SHARED}
    shared["database_scope"] = {}
    shared["system_functions"] = {}
    state = SimpleNamespace(module=target, connection=Connection(), kind=kind,
        shape=catalogue if kind == "catalogue" else shared, captured=[], hook=None, transport_error=None)

    async def transport(which, connection, roles):
        assert connection is state.connection and tuple(roles) == ROLES
        state.captured.append(which)
        if state.hook is not None:
            state.hook(connection)
        if state.transport_error is not None:
            raise state.transport_error
        assert which == state.kind
        return deepcopy(state.shape)

    async def catalogue_transport(connection, roles):
        return await transport("catalogue", connection, roles)

    async def shared_transport(connection, roles):
        return await transport("shared", connection, roles)

    monkeypatch.setattr(target, "_capture_catalogue", catalogue_transport)
    monkeypatch.setattr(target, "_capture_shared", shared_transport)
    return state


async def collect(boundary, **options):
    method = boundary.module.storage_protections if boundary.kind == "catalogue" else boundary.module.shared_scope
    return await method(boundary.connection, options.get("roles", ROLES),
        administrator=options.get("administrator", ADMIN), expected_database=options.get("expected_database", DATABASE))


async def reject(module, operation, code):
    assert code in CODES
    with pytest.raises(module.CatalogCaptureError) as caught:
        await operation()
    error = caught.value
    assert type(error) is module.CatalogCaptureError and error.args == (code,) and str(error) == code
    assert "private" not in str(error) and error.__cause__ is None
    return error


@pytest.mark.parametrize("isolation", ["repeatable read", "serializable"])
async def test_transports_exact_groups_in_stable_ro_scope_without_approving_them(boundary, isolation):
    boundary.connection.scope["isolation"] = isolation
    actual = await collect(boundary)
    expected = CATALOGUE if boundary.kind == "catalogue" else SHARED
    assert set(actual) == expected and len(actual) == (31 if boundary.kind == "catalogue" else 6)
    assert actual == boundary.shape and actual is not boundary.shape
    if boundary.kind == "catalogue":
        assert actual["tables"] == actual["functions"] == []  # Invalid genuine catalogue.
    else:
        assert actual["role_flags"] == [] and actual["database_scope"] == {}  # Invalid shared evidence.
    assert boundary.module.CAPTURE_QUALIFIED is False and boundary.module.INTEGRATION_APPROVED is False
    assert boundary.captured == [boundary.kind]
    assert boundary.connection.scope_reads == boundary.connection.head_reads == 2
    assert boundary.connection.events == []
    assert all(statement.startswith("SELECT ") for _, statement, _ in boundary.connection.calls)
    assert "snapshot" not in actual and "virtual_xids" not in actual


@pytest.mark.parametrize("roles", [None, "messenger_runtime", {}, ROLES[:3], (*ROLES, "extra_role"),
    ("other_runtime", *ROLES[1:]), (*ROLES[:3], ROLES[1]), (*ROLES[:3], "messenger_media_scanner"),
    (*ROLES[:3], "private;SQL"), (*ROLES[:3], 1)])
async def test_four_distinct_original_role_arguments_required_before_sql(boundary, roles):
    await reject(boundary.module, lambda: collect(boundary, roles=roles), "media_scan_catalog_roles_invalid")
    assert boundary.connection.calls == [] and boundary.captured == []


@pytest.mark.parametrize("field,value", [("administrator", None), ("administrator", "private;SQL"),
    ("administrator", "messenger_media_scanner"), ("administrator", "x" * 64),
    ("expected_database", None), ("expected_database", ""), ("expected_database", "private;SQL"),
    ("expected_database", "x" * 64)])
async def test_scope_arguments_rejected_before_sql(boundary, field, value):
    await reject(boundary.module, lambda: collect(boundary, **{field: value}), "media_scan_catalog_arguments_invalid")
    assert boundary.connection.calls == [] and boundary.captured == []


@pytest.mark.parametrize("active", [False, None, 1])
async def test_active_transaction_must_be_exact_true_before_sql(boundary, active):
    boundary.connection.active = active
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_snapshot_required")
    assert boundary.connection.calls == [] and boundary.captured == []


@pytest.mark.parametrize("field,value", [
    ("database_name", "foreign_database"), ("administrator", "foreign_admin"),
    ("isolation", "read committed"), ("read_only", "off"),
    ("schemas", ["public", "pg_catalog"]), ("schemas", ["pg_temp_7", "pg_catalog", "public"]),
    ("schemas", ["pg_catalog", "public", "foreign_schema"]), ("schemas", ("pg_catalog", "public")),
    ("encoding", "SQL_ASCII"), ("encoding", "utf8"),
    ("backend_pid", 0), ("backend_pid", True), ("backend_pid", "123"),
    ("database_oid", 0), ("database_oid", 4294967296), ("database_oid", True),
    ("statement_ms", 0), ("statement_ms", 15001), ("statement_ms", True), ("statement_ms", "5000"),
    ("lock_ms", 0), ("lock_ms", 5001), ("lock_ms", True), ("lock_ms", "1000"),
    ("timezone", None), ("timezone", ""), ("timezone", "x" * 129),
    ("virtual_xids", None), ("virtual_xids", []), ("virtual_xids", ["7/42", "8/43"]),
    ("virtual_xids", ("7/42",)), ("virtual_xids", [None]), ("virtual_xids", [1]),
    ("virtual_xids", [""]), ("virtual_xids", ["00/42"]), ("virtual_xids", ["7/0"]),
    ("virtual_xids", ["7/0042"]), ("virtual_xids", ["7-42"]), ("virtual_xids", ["7/42\n"]),
    ("virtual_xids", ["7/" + "1" * 127]),
    ("snapshot", None), ("snapshot", 12), ("snapshot", ""), ("snapshot", "1:2"),
    ("snapshot", "1:2::"), ("snapshot", "1:2:x"), ("snapshot", "1:2:1,,2"),
    ("snapshot", "1" * 21 + ":2:"), ("snapshot", "+1:2:"), ("snapshot", "1:2:\n"),
])
async def test_ro_server_scope_rejects_invalid_values_before_transport(boundary, field, value):
    boundary.connection.scope[field] = value
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_scope")
    assert len(boundary.connection.calls) == 1 and boundary.captured == []


async def test_lock_timeout_cannot_exceed_statement_timeout(boundary):
    boundary.connection.scope.update(statement_ms=1000, lock_ms=1001)
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_scope")
    assert boundary.captured == []


@pytest.mark.parametrize("snapshot", ["1:2:", "1:2:1", "4294967301:4294967305:4294967302,4294967304"])
async def test_snapshot_wire_shape_accepts_empty_and_nonempty_in_progress_sets(boundary, snapshot):
    # Syntax/transport only; these strings do not prove genuine PG visibility.
    boundary.connection.scope["snapshot"] = snapshot
    assert await collect(boundary) == boundary.shape


@pytest.mark.parametrize("rows,code", [([], "media_scan_catalog_scope"), ([{}, {}], "media_scan_catalog_scope"),
    (None, "media_scan_catalog_shape"), ([None], "media_scan_catalog_shape"), ([{}], "media_scan_catalog_shape")])
async def test_invalid_scope_rows_have_fixed_errors(boundary, rows, code):
    boundary.connection.scope_rows = rows
    error = await reject(boundary.module, lambda: collect(boundary), code)
    if code == "media_scan_catalog_shape":
        assert error.__suppress_context__
    assert boundary.captured == []


@pytest.mark.parametrize("phase", [1, 2])
@pytest.mark.parametrize("rows", [[], [{"version_num": "0030"}], [{"version_num": "0031"}, {"version_num": "0031"}],
    [{"version_num": "0031"}, {"version_num": "0032"}], [{"version_num": "0031", "extra": 1}]])
async def test_actual_head_must_be_exactly_one_0031_row_pre_and_post(boundary, phase, rows):
    boundary.connection.head_replies[phase] = rows
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_schema_head")
    assert boundary.captured == ([] if phase == 1 else [boundary.kind])


@pytest.mark.parametrize("rows", [None, [None], [1]])
async def test_unreadable_head_rows_are_sanitized(boundary, rows):
    boundary.connection.heads = rows
    error = await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_shape")
    assert error.__suppress_context__ and boundary.captured == []


@pytest.mark.parametrize("change", ["missing", "extra", "none", "list"])
async def test_transport_requires_the_exact_31_or_6_keyset(boundary, change):
    if change == "missing":
        del boundary.shape["tables" if boundary.kind == "catalogue" else "membership_edges"]
    elif change == "extra":
        boundary.shape["unexpected"] = []
    else:
        boundary.shape = None if change == "none" else []
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_group_shape")
    assert boundary.captured == [boundary.kind] and boundary.connection.scope_reads == 1


async def test_catalogue_transport_cannot_forge_the_recorded_head(boundary):
    if boundary.kind == "catalogue":
        boundary.shape["schema_head"] = "0030"
        await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_schema_head")
    else:
        # schema_head is not one of the6 shared families, even if its value31.
        boundary.shape["schema_head"] = "0031"
        await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_group_shape")


@pytest.mark.parametrize("field,value", [("backend_pid", 124), ("database_oid", 1000),
    ("snapshot", "4294967301:4294967306:"), ("virtual_xids", ["7/43"]),
    ("isolation", "serializable"), ("timezone", "UTC"), ("statement_ms", 6000), ("lock_ms", 2000)])
async def test_changed_but_individually_valid_scope_rejected_after_transport(boundary, field, value):
    boundary.hook = lambda connection: connection.scope.__setitem__(field, value)
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_scope_changed")
    assert boundary.connection.scope_reads == 2 and boundary.captured == [boundary.kind]


async def test_raw_restart_same_pid_and_snapshot_is_detected_by_virtual_xid(boundary):
    original = deepcopy(boundary.connection.scope)
    boundary.hook = lambda connection: connection.restart_same_backend_and_snapshot()
    await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_scope_changed")
    assert boundary.connection.scope["backend_pid"] == original["backend_pid"]
    assert boundary.connection.scope["snapshot"] == original["snapshot"]
    assert boundary.connection.scope["virtual_xids"] != original["virtual_xids"]
    assert {key: value for key, value in boundary.connection.scope.items() if key != "virtual_xids"} == {
        key: value for key, value in original.items() if key != "virtual_xids"}
    assert boundary.connection.events == ["COMMIT", "BEGIN"]


async def test_legitimate_scripted_savepoint_keeps_virtual_xid_and_snapshot(boundary):
    original = deepcopy(boundary.connection.scope)
    boundary.hook = lambda connection: connection.nested_savepoint()
    assert await collect(boundary) == boundary.shape
    assert boundary.connection.scope == original and boundary.connection.nested_savepoints == 1
    assert boundary.connection.events == ["SAVEPOINT", "ROLLBACK TO SAVEPOINT", "RELEASE SAVEPOINT"]


@pytest.mark.parametrize("change,code", [("inactive", "media_scan_catalog_snapshot_required"),
    ("rw", "media_scan_catalog_scope"), ("bad_virtual", "media_scan_catalog_scope"),
    ("missing_field", "media_scan_catalog_shape")])
async def test_post_transport_scope_guard_rejects_new_invalid_state(boundary, change, code):
    def mutate(connection):
        if change == "inactive":
            connection.active = False
        elif change == "rw":
            connection.scope["read_only"] = "off"
        elif change == "bad_virtual":
            connection.scope["virtual_xids"] = []
        else:
            del connection.scope["snapshot"]
    boundary.hook = mutate
    await reject(boundary.module, lambda: collect(boundary), code)
    assert boundary.captured == [boundary.kind]


@pytest.mark.parametrize("call_index", [1, 2, 3, 4])
@pytest.mark.parametrize("failure", [ReadFault, TimeoutError])
async def test_scope_and_head_read_failures_are_fixed_without_private_text(boundary, call_index, failure):
    original = failure("synthetic private SQL and parameters")
    boundary.connection.failures[call_index] = original
    error = await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_sql")
    assert error.__suppress_context__ and error is not original
    assert boundary.captured == ([] if call_index <= 2 else [boundary.kind])


@pytest.mark.parametrize("failure,code", [(ReadFault, "media_scan_catalog_sql"), (TimeoutError, "media_scan_catalog_sql"),
    (AttributeError, "media_scan_catalog_shape"), (KeyError, "media_scan_catalog_shape"),
    (TypeError, "media_scan_catalog_shape"), (ValueError, "media_scan_catalog_shape"),
    (OverflowError, "media_scan_catalog_shape"), (RecursionError, "media_scan_catalog_shape")])
async def test_transport_failures_are_sanitized(boundary, failure, code):
    boundary.transport_error = failure("synthetic private transport response")
    error = await reject(boundary.module, lambda: collect(boundary), code)
    assert error.__suppress_context__ and boundary.captured == [boundary.kind]


async def test_existing_fixed_capture_error_keeps_identity(boundary):
    original = boundary.module.CatalogCaptureError("media_scan_catalog_shared_shape")
    boundary.transport_error = original
    assert await reject(boundary.module, lambda: collect(boundary), "media_scan_catalog_shared_shape") is original


@pytest.mark.parametrize("phase", ["scope", "transport"])
async def test_original_cancellation_is_not_reclassified_as_sql_failure(boundary, phase):
    original = asyncio.CancelledError("synthetic private cancellation")
    if phase == "scope":
        boundary.connection.failures[1] = original
    else:
        boundary.transport_error = original
    with pytest.raises(asyncio.CancelledError) as caught:
        await collect(boundary)
    assert caught.value is original


@pytest.mark.parametrize("heads", [[], [{"version_num": "0030"}], [{"version_num": "0031"}, {"version_num": "0032"}]])
async def test_unstubbed_catalogue_body_refuses_wrong_head_before_core(target, heads):
    connection = Connection()
    connection.heads = heads
    await reject(target, lambda: target._capture_catalogue(connection, ROLES), "media_scan_catalog_schema_head")
    assert len(connection.calls) == 3 and all("SELECT count(*)" not in sql for _, sql, _ in connection.calls)


@pytest.mark.parametrize("present", [0, 19, 23, 25])
async def test_unstubbed_core_requires_all24_tables_but_no_guessed_function_count(target, present):
    connection = Connection()
    connection.present_tables = present
    await reject(target, lambda: target._collect_core(connection, ROLES), "media_scan_catalog_schema_incomplete")
    assert len(connection.calls) == 1 and connection.calls[0][2] == (target.TABLES,)


@pytest.mark.parametrize("database_rows", [[], [{}, {}]])
async def test_unstubbed_shared_database_projection_requires_exactly_one_row(target, database_rows):
    connection = Connection()
    connection.raw_metadata = True
    connection.database_rows = database_rows
    await reject(target, lambda: target._capture_shared(connection, ROLES), "media_scan_catalog_shared_shape")
    assert len(connection.calls) == 4


async def test_unstubbed_shared_transport_keeps_system_schema_closure_visible(target):
    connection = Connection()
    connection.raw_metadata = True
    actual = await target._capture_shared(connection, ROLES)
    assert set(actual) == SHARED and len(actual) == 6
    assert actual["role_flags"] == []  # This stub remains invalid shared evidence.
    assert set(actual["system_functions"]) == {"acls", "definers", "schema_acls", "schema_privileges"}
    system_queries = [sql for _, sql, _ in connection.calls if "n.nspname LIKE 'pg_toast%'" in sql]
    assert len(system_queries) == 4
    assert all("n.nspname IN('pg_catalog','information_schema')" in sql for sql in system_queries)
    schema_acl = next(sql for sql in system_queries if "n.nspowner" in sql and "aclexplode" in sql)
    assert "acldefault('n',n.nspowner)" in schema_acl and "CASE WHEN a.grantee=0 THEN 'PUBLIC'" in schema_acl
    schema_matrix = next((sql, parameters) for _, sql, parameters in connection.calls if "AS can_create" in sql)
    assert "'CREATE'" in schema_matrix[0] and "'USAGE'" in schema_matrix[0]
    assert schema_matrix[1] == (target._roles(ROLES),)
    assert len(connection.calls) == 11 and all(sql.startswith("SELECT ") for _, sql, _ in connection.calls)


def test_draft_scope_and_diagnostic_inventory_are_finite_and_unapproved(target):
    assert target.CATALOGUE_GROUPS == CATALOGUE and len(CATALOGUE) == 31
    assert target.SHARED_GROUPS == SHARED and len(SHARED) == 6
    assert len(target.TABLES) == len(set(target.TABLES)) == 24
    assert len(target.PRINCIPALS) == 4 and target.SCANNER in target.PRINCIPALS
    assert len(target._roles(ROLES)) == 10
    assert target.CAPTURE_QUALIFIED is False and target.INTEGRATION_APPROVED is False
    assert len(CODES) == 11
