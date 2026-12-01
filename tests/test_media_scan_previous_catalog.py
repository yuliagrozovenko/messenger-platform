"""Scripted scope/driver boundaries for collector05e2ef18; NOT catalogue evidence.

The packaged reviewed collector is the code under test. No ignored capture,
dump or evidence data, application SQL or generated expected pins are read.
_capture_groups is replaced by deliberately invalid empty-row transport shapes.
The validator double only exercises callback wiring and post-callback fencing;
it does not validate a PostgreSQL catalogue or approve any literal pins.
All transaction/savepoint/restart operations below are scripted state changes,
not actual SQL, driver compatibility or Alembic migration qualification.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import SQLAlchemyError


ADMIN = "synthetic_admin"
DATABASE = "synthetic_owned_preflight"
ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
LOCKS = ("messenger_accounts", "media_resource_usage", "inbox_storage_births",
    "inbox_storage_receipt_charges", "storage_cleanup_transitions", "media_uploads", "media_blobs",
    "media_scan_jobs", "media_metadata_slots", "media_storage_admissions", "media_storage_allocations",
    "media_storage_measurements", "media_source_usage", "media_tenant_usage", "media_account_usage",
    "media_receive_controls", "media_receive_sessions", "media_process_domain", "media_process_owners",
    "media_receive_ownership")
GROUPS = frozenset("""schema_head tables functions triggers policies constraints indexes columns
privileges column_privileges function_privileges role_state function_acls table_acls column_acls
default_acls schema_acls nonpublic_owner_acls principal_table_privileges principal_column_privileges
principal_function_privileges principal_schema_privileges principal_default_acls principal_object_acls
principal_ownership revision_protections table_storage parameter_acls ownership_boundary
principal_sequence_privileges principal_extra_acls""".split())
COUNT_KEYS = ("tables", "functions", "triggers", "policies", "constraints", "indexes", "columns")


class Rows:
    def __init__(self, rows, *, failure=None):
        self.rows = deepcopy(rows)
        self.failure = failure
        self.closed = False
        self.close_calls = 0

    def mappings(self):
        if self.failure == "mappings":
            raise SQLAlchemyError("synthetic private mapping failure")
        return self

    def all(self):
        if self.failure == "all":
            raise SQLAlchemyError("synthetic private row failure")
        return deepcopy(self.rows)

    def first(self):
        if self.failure == "first":
            raise SQLAlchemyError("synthetic private scalar failure")
        if not self.rows:
            return None
        return tuple(self.rows[0].values())

    def close(self):
        self.close_calls += 1
        self.closed = True


class Connection:
    """No real connection. Only exact metadata commands in this boundary run."""

    def __init__(self):
        self.dialect = SimpleNamespace(name="postgresql", driver="asyncpg", paramstyle="numeric_dollar")
        self.root = SimpleNamespace(is_active=True)
        self.active = True
        self.scope = {"database_name": DATABASE, "administrator": ADMIN, "backend_pid": 123,
            "isolation": "read committed", "read_only": "off", "schemas": ["pg_catalog", "public"],
            "transaction_id": "4294967301", "database_oid": 999, "statement_ms": 15000, "lock_ms": 5000}
        self.locks = set(LOCKS)
        self.heads = [{"version_num": "0030"}]
        self.calls = []
        self.results = []
        self.scope_reads = self.lock_reads = 0
        self.scope_reply = None
        self.scope_fault_at = None
        self.scope_result_failure = None
        self.actor_events = []
        self.nested_generation = 0

    def in_transaction(self):
        return self.active

    def get_transaction(self):
        return self.root

    def raw_commit_begin_relock(self):
        # Simulate raw driver transaction control hidden from SQLAlchemy's same
        # RootTransaction. Every other scope field/lock is deliberately restored.
        self.actor_events.extend(("COMMIT", "BEGIN", "RELOCK"))
        self.scope["transaction_id"] = str(int(self.scope["transaction_id"]) + 1)
        self.locks = set(LOCKS)

    def nested_savepoint(self):
        # A nested savepoint changes no PostgreSQL top-level transaction ID.
        self.actor_events.extend(("SAVEPOINT", "ROLLBACK TO SAVEPOINT", "RELEASE SAVEPOINT"))
        self.nested_generation += 1

    def exec_driver_sql(self, statement, parameters=()):
        assert type(statement) is str and type(parameters) is tuple
        self.calls.append((statement, parameters))
        if "pg_current_xact_id()::text AS transaction_id" in statement:
            self.scope_reads += 1
            if self.scope_reads == self.scope_fault_at:
                raise SQLAlchemyError("synthetic private SQL parameters")
            result = Rows([self.scope] if self.scope_reply is None else self.scope_reply,
                          failure=self.scope_result_failure)
        elif "FROM pg_catalog.pg_locks l" in statement:
            self.lock_reads += 1
            assert parameters == (LOCKS,)
            result = Rows([{"relname": name} for name in sorted(self.locks & set(parameters[0]))])
        elif statement == "SELECT version_num FROM public.alembic_version ORDER BY version_num":
            result = Rows(self.heads)
        else:
            raise AssertionError("unexpected scripted metadata command")
        self.results.append(result)
        return result


@pytest.fixture
def target():
    from messenger_platform_api._media_scan_previous import collect_0030
    return collect_0030


@pytest.fixture
def boundary(target, monkeypatch):
    connection = Connection()
    # Intentionally invalid as a real catalogue: no tables/functions/pins/ACLs.
    shape = {name: [] for name in GROUPS}
    shape["schema_head"] = "0030"
    shape["revision_protections"] = {}
    state = SimpleNamespace(module=target, connection=connection, shape=shape,
        captured=[], hook=None, original_capture=target._capture_groups)

    def transport_only(reader, roles):
        assert type(reader) is target._DriverReader and reader.connection is connection
        state.captured.append(tuple(roles))
        if state.hook is not None:
            state.hook(connection)
        return deepcopy(state.shape)

    monkeypatch.setattr(target, "_capture_groups", transport_only)
    return state


def collect(boundary, **options):
    return boundary.module.collect_previous_catalog(boundary.connection, ROLES,
        administrator=options.get("administrator", ADMIN), expected_database=options.get("expected_database", DATABASE))


def reject(module, operation, code):
    with pytest.raises(module.PreviousCatalogError) as caught:
        operation()
    assert type(caught.value) is module.PreviousCatalogError and caught.value.args == (code,)
    return caught.value


def closed(connection):
    assert all(result.closed and result.close_calls == 1 for result in connection.results)


def normalizer(value):
    # Callback identity/wiring only; not a Boolean-tree parser qualification.
    return ("scripted normalizer", value)


def summary(*, maintenance_login=False):
    # Deliberately not genuine old catalogue counts beyond interface19/59.
    return {"schema_head": "0030", "tables": 19, "functions": 59, "triggers": 1,
        "policies": 1, "constraints": 1, "indexes": 1, "columns": 1,
        "maintenance_login": maintenance_login, "supervisor_login": False}


def verify(boundary, validator, *, maintenance_login=False):
    return boundary.module.verify_previous_catalog(boundary.connection, ROLES,
        administrator=ADMIN, expected_database=DATABASE, validate_catalog=validator,
        normalize_check=normalizer, maintenance_login=maintenance_login)


def test_collection_transports_opaque_groups_without_approving_catalogue(boundary):
    actual = collect(boundary)
    assert set(actual) == GROUPS and len(actual) == 31 and actual["schema_head"] == "0030"
    assert actual["tables"] == actual["functions"] == []  # Not a valid0030 catalogue.
    assert "transaction_id" not in actual and boundary.captured == [ROLES]
    assert boundary.module.INTEGRATION_APPROVED is False
    assert boundary.connection.scope_reads == boundary.connection.lock_reads == 2
    assert all(sql.startswith("SELECT ") for sql, _ in boundary.connection.calls)
    assert boundary.connection.actor_events == []
    closed(boundary.connection)


@pytest.mark.parametrize("key,value", [("name", "sqlite"), ("driver", "psycopg"), ("paramstyle", "pyformat")])
def test_other_driver_or_placeholder_style_rejected_before_sql(boundary, key, value):
    setattr(boundary.connection.dialect, key, value)
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_dialect")
    assert boundary.connection.calls == [] and boundary.captured == []


@pytest.mark.parametrize("active,root_active", [(False, True), (True, False)])
def test_active_owned_root_transaction_required_before_sql(boundary, active, root_active):
    boundary.connection.active = active
    boundary.connection.root.is_active = root_active
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_transaction_required")
    assert boundary.connection.calls == [] and boundary.captured == []


@pytest.mark.parametrize("options", [{"administrator": "messenger_runtime"}, {"administrator": "private;SQL"},
    {"administrator": None}, {"expected_database": "private;SQL"}, {"expected_database": ""}])
def test_expected_scope_arguments_are_fixed_before_sql(boundary, options):
    error = reject(boundary.module, lambda: collect(boundary, **options), "media_scan_previous_arguments")
    assert "private" not in repr(error) and boundary.connection.calls == []


@pytest.mark.parametrize("roles", [ROLES[:3], ("other_runtime", *ROLES[1:]), (*ROLES[:3], ROLES[1])])
def test_four_distinct_restricted_roles_required_before_sql(boundary, roles):
    reject(boundary.module, lambda: boundary.module.collect_previous_catalog(boundary.connection, roles,
        administrator=ADMIN, expected_database=DATABASE), "media_checker_roles_invalid")
    assert boundary.connection.calls == []


@pytest.mark.parametrize("key,value", [
    ("database_name", "foreign_database"), ("administrator", "foreign_admin"),
    ("isolation", "repeatable read"), ("isolation", "serializable"), ("read_only", "on"),
    ("schemas", ["public", "pg_catalog"]), ("schemas", ["pg_temp_7", "pg_catalog", "public"]),
    ("schemas", ["pg_catalog", "public", "foreign_schema"]),
    ("backend_pid", 0), ("backend_pid", True), ("database_oid", 0), ("database_oid", 4294967296),
    ("database_oid", True), ("statement_ms", 0), ("statement_ms", 15001), ("statement_ms", True),
    ("statement_ms", "15000"), ("lock_ms", 0), ("lock_ms", 5001), ("lock_ms", True),
    ("transaction_id", None), ("transaction_id", 12), ("transaction_id", "0"),
    ("transaction_id", "01"), ("transaction_id", "-1"), ("transaction_id", "1.0"),
    ("transaction_id", "18446744073709551616"), ("transaction_id", "1" * 21),
])
def test_actual_rw_rc_scope_is_checked_before_catalogue(boundary, key, value):
    boundary.connection.scope[key] = value
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_scope")
    assert boundary.captured == [] and boundary.connection.lock_reads == 0
    closed(boundary.connection)


def test_lock_timeout_cannot_exceed_statement_timeout(boundary):
    boundary.connection.scope.update(statement_ms=1000, lock_ms=1001)
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_scope")
    assert boundary.captured == []


@pytest.mark.parametrize("transaction_id", ["1", "18446744073709551615"])
def test_scripted_uint64_transaction_identity_boundaries(boundary, transaction_id):
    boundary.connection.scope["transaction_id"] = transaction_id
    assert collect(boundary)["schema_head"] == "0030"
    closed(boundary.connection)


@pytest.mark.parametrize("missing", LOCKS)
def test_each_of_twenty_cutover_locks_is_required(boundary, missing):
    boundary.connection.locks.remove(missing)
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_cutover_locks_required")
    assert boundary.captured == [] and boundary.connection.lock_reads == 1
    closed(boundary.connection)


def test_unrelated_additional_lock_does_not_replace_or_invalidate_required_locks(boundary):
    boundary.connection.locks.add("unrelated_relation")
    assert collect(boundary)["schema_head"] == "0030"
    assert len(boundary.connection.locks) == 21


@pytest.mark.parametrize("rows", [[], [{}, {}]])
def test_scope_row_count_must_be_exactly_one(boundary, rows):
    boundary.connection.scope_reply = rows
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_scope")
    assert boundary.captured == []
    closed(boundary.connection)


def test_malformed_scope_projection_has_fixed_shape_error(boundary):
    del boundary.connection.scope["transaction_id"]
    error = reject(boundary.module, lambda: collect(boundary), "media_scan_previous_catalog_shape")
    assert error.__cause__ is None and error.__suppress_context__
    closed(boundary.connection)


@pytest.mark.parametrize("key,value", [("backend_pid", 124), ("database_oid", 1000), ("transaction_id", "4294967302")])
def test_valid_but_changed_server_scope_rejected_after_collection(boundary, key, value):
    boundary.hook = lambda connection: connection.scope.__setitem__(key, value)
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_scope_changed")
    assert boundary.captured == [ROLES] and boundary.connection.scope_reads == 2
    closed(boundary.connection)


def test_raw_restart_and_relock_same_root_object_cannot_hide_changed_pg_xid(boundary):
    original_root = boundary.connection.root
    original_scope = deepcopy(boundary.connection.scope)
    boundary.hook = lambda connection: connection.raw_commit_begin_relock()
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_scope_changed")
    assert boundary.connection.root is original_root and boundary.connection.locks == set(LOCKS)
    assert {key: value for key, value in original_scope.items() if key != "transaction_id"} == {
        key: value for key, value in boundary.connection.scope.items() if key != "transaction_id"}
    assert boundary.connection.actor_events == ["COMMIT", "BEGIN", "RELOCK"]
    closed(boundary.connection)


def test_scripted_nested_savepoint_keeps_same_top_xid_and_root_object(boundary):
    original_root, original_xid = boundary.connection.root, boundary.connection.scope["transaction_id"]
    boundary.hook = lambda connection: connection.nested_savepoint()
    assert collect(boundary)["schema_head"] == "0030"
    assert boundary.connection.root is original_root and boundary.connection.scope["transaction_id"] == original_xid
    assert boundary.connection.nested_generation == 1
    closed(boundary.connection)


@pytest.mark.parametrize("change,code", [
    ("root", "media_scan_previous_transaction_required"),
    ("lock", "media_scan_previous_cutover_locks_required"),
    ("mode", "media_scan_previous_scope"),
])
def test_owned_fences_are_rechecked_after_collection(boundary, change, code):
    def mutate(connection):
        if change == "root":
            connection.root = SimpleNamespace(is_active=True)
        elif change == "lock":
            connection.locks.remove("media_process_domain")
        else:
            connection.scope["read_only"] = "on"
    boundary.hook = mutate
    reject(boundary.module, lambda: collect(boundary), code)
    assert boundary.captured == [ROLES]
    closed(boundary.connection)


@pytest.mark.parametrize("shape", [None, {}, {name: [] for name in GROUPS},
    {**{name: [] for name in GROUPS}, "schema_head": "0031"}])
def test_malformed_group_transport_never_succeeds(boundary, shape):
    boundary.shape = shape
    reject(boundary.module, lambda: collect(boundary), "media_scan_previous_catalog_shape")
    closed(boundary.connection)


@pytest.mark.parametrize("heads", [[], [{"version_num": "0029"}],
    [{"version_num": "0030"}, {"version_num": "0031"}]])
def test_final_head_is_really_read_after_transport(boundary, heads):
    boundary.connection.heads = heads
    reject(boundary.module, lambda: collect(boundary), "media_process_catalog_schema_head")
    assert boundary.captured == [ROLES]
    closed(boundary.connection)


@pytest.mark.parametrize("heads", [[], [{"version_num": "0029"}], [{"version_num": "0031"}],
    [{"version_num": "0030"}, {"version_num": "0031"}]])
def test_literal_copied_body_rejects_real_wrong_head_before_core(boundary, heads):
    boundary.connection.heads = heads
    reject(boundary.module, lambda: boundary.original_capture(
        boundary.module._DriverReader(boundary.connection), ROLES), "media_process_catalog_schema_head")
    assert len(boundary.connection.calls) == 1 and boundary.captured == []
    closed(boundary.connection)


@pytest.mark.parametrize("phase", ["execute", "mappings", "all"])
def test_metadata_sql_failure_is_fixed_and_closes_created_result(boundary, phase):
    if phase == "execute":
        boundary.connection.scope_fault_at = 1
    else:
        boundary.connection.scope_result_failure = phase
    error = reject(boundary.module, lambda: collect(boundary), "media_scan_previous_catalog_sql")
    assert "private" not in str(error) and error.__cause__ is None and error.__suppress_context__
    assert boundary.captured == []
    closed(boundary.connection)


@pytest.mark.parametrize("maintenance_login", [False, True])
def test_scripted_validator_wiring_and_postvalidator_scope_check(boundary, maintenance_login):
    calls = []
    expected = summary(maintenance_login=maintenance_login)

    def callback(actual, administrator, roles, *, normalize_check, maintenance_login):
        calls.append((actual, administrator, roles, normalize_check, maintenance_login))
        assert actual["functions"] == []  # No genuine catalogue is being approved.
        return expected

    assert verify(boundary, callback, maintenance_login=maintenance_login) is expected
    assert len(calls) == 1 and calls[0][1:] == (ADMIN, ROLES, normalizer, maintenance_login)
    assert boundary.connection.scope_reads == boundary.connection.lock_reads == 3
    closed(boundary.connection)


class FixedValidationError(ValueError):
    pass


def test_original_fixed_validator_failure_survives_only_when_scope_unchanged(boundary):
    original = FixedValidationError("scripted_fixed_catalogue_negative")

    def callback(*_args, **_kwargs):
        raise original

    with pytest.raises(FixedValidationError) as caught:
        verify(boundary, callback)
    assert caught.value is original and boundary.connection.scope_reads == 3
    closed(boundary.connection)


@pytest.mark.parametrize("callback_fails", [False, True])
def test_postvalidator_restart_and_relock_overrides_success_or_original_failure(boundary, callback_fails):
    original_root = boundary.connection.root
    original = FixedValidationError("scripted_fixed_catalogue_negative")

    def callback(*_args, **_kwargs):
        boundary.connection.raw_commit_begin_relock()
        if callback_fails:
            raise original
        return summary()

    reject(boundary.module, lambda: verify(boundary, callback), "media_scan_previous_scope_changed")
    assert boundary.connection.root is original_root and boundary.connection.locks == set(LOCKS)
    assert boundary.connection.scope_reads == 3
    closed(boundary.connection)


def test_postvalidator_nested_savepoint_with_stable_top_xid_is_allowed(boundary):
    original_xid = boundary.connection.scope["transaction_id"]

    def callback(*_args, **_kwargs):
        boundary.connection.nested_savepoint()
        return summary()

    assert verify(boundary, callback)["schema_head"] == "0030"
    assert boundary.connection.scope["transaction_id"] == original_xid and boundary.connection.scope_reads == 3
    closed(boundary.connection)


@pytest.mark.parametrize("callback_fails", [False, True])
def test_postvalidator_sql_failure_is_sanitized_even_after_validator_failure(boundary, callback_fails):
    boundary.connection.scope_fault_at = 3

    def callback(*_args, **_kwargs):
        if callback_fails:
            raise FixedValidationError("scripted_fixed_catalogue_negative")
        return summary()

    error = reject(boundary.module, lambda: verify(boundary, callback), "media_scan_previous_catalog_sql")
    assert "private" not in repr(error) and error.__suppress_context__
    closed(boundary.connection)


@pytest.mark.parametrize("option,value", [("validate_catalog", None), ("normalize_check", None), ("maintenance_login", 1)])
def test_explicit_trusted_callbacks_and_bool_expectation_required_before_sql(boundary, option, value):
    arguments = {"validate_catalog": lambda *_a, **_k: summary(), "normalize_check": normalizer, "maintenance_login": False}
    arguments[option] = value
    reject(boundary.module, lambda: boundary.module.verify_previous_catalog(boundary.connection, ROLES,
        administrator=ADMIN, expected_database=DATABASE, **arguments), "media_scan_previous_validator_required")
    assert boundary.connection.calls == []


@pytest.mark.parametrize("key,value", [("schema_head", "0031"), ("tables", 18), ("functions", 58),
    ("triggers", 0), ("columns", True), ("maintenance_login", True), ("supervisor_login", True), ("unexpected", 1)])
def test_scripted_validator_summary_is_checked_after_scope(boundary, key, value):
    result = summary()
    result[key] = value
    reject(boundary.module, lambda: verify(boundary, lambda *_a, **_k: result), "media_scan_previous_validator_result")
    assert boundary.connection.scope_reads == 3
    closed(boundary.connection)


def test_raw_driver_repeated_numeric_dollar_binds_and_casts_are_not_rewritten(target):
    statement = "SELECT $1::text[] AS roles,$2::text AS owner WHERE $2::text=ANY($1::text[]) OR $2::text=$2::text"
    parameters = (ROLES, "messenger_media_storage_owner")
    calls = []
    result = Rows([{"sentinel": "scripted schema metadata"}])

    def execute(sql, values):
        calls.append((sql, values))
        return result

    reader = target._DriverReader(SimpleNamespace(exec_driver_sql=execute))
    assert reader.fetch(statement, *parameters) == [{"sentinel": "scripted schema metadata"}]
    assert calls == [(statement, parameters)] and calls[0][0] is statement
    assert calls[0][1][0] is ROLES and statement.count("$1::text[]") == 2 and statement.count("$2::text") == 4
    assert result.closed and result.close_calls == 1


@pytest.mark.parametrize("rows,expected", [([], None), ([{"value": 42}], 42), ([{"value": None}], None)])
def test_raw_driver_scalar_and_empty_results_are_closed(target, rows, expected):
    result = Rows(rows)
    reader = target._DriverReader(SimpleNamespace(exec_driver_sql=lambda _sql, _args: result))
    assert reader.fetchval("SELECT $1::bigint", 42) == expected
    assert result.closed and result.close_calls == 1


@pytest.mark.parametrize("method,failure", [("fetch", "mappings"), ("fetch", "all"), ("fetchval", "first")])
def test_raw_driver_result_is_closed_when_decoding_raises(target, method, failure):
    result = Rows([{"value": 1}], failure=failure)
    reader = target._DriverReader(SimpleNamespace(exec_driver_sql=lambda _sql, _args: result))
    with pytest.raises(SQLAlchemyError):
        getattr(reader, method)("SELECT $1::bigint", 1)
    assert result.closed and result.close_calls == 1
