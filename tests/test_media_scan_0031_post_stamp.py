"""Scripted original-transaction checks after a caller-side fake stamp.

This reuses the existing explicitly fake boundary Harness and its incomplete
collector/PRE_STAMP stubs. Only the committed policy is additionally stubbed
here. These cases exercise phase/ownership routing, not actual Alembic, PostgreSQL,
catalogue policy correctness, DDL, stamping, COMMIT or scanner admission. Existing
pure committed-policy tests still use their independently captured inert fixture.
"""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from messenger_platform_api._media_scan_0031 import installation_boundary as boundary

from test_media_scan_0031_installation_boundary import harness as harness, reject


@pytest.fixture
def stamp(harness, monkeypatch):
    state = SimpleNamespace(h=harness, hook=None, calls=[], inputs=[])

    def committed_policy(local, shared, supplement, **options):
        assert local == {"schema_head": "0031", "test_only": "incomplete_local"}
        assert shared == {"test_only": "incomplete_shared"}
        assert set(supplement) == {"index_states", "scanner_dependencies", "setting_safety"}
        assert options == {"database_name": "owned_clone", "database_oid": 42}
        before = deepcopy((local, shared, supplement))
        state.calls.append((local, shared, supplement))
        state.inputs.append(before)
        try:
            if state.hook is not None:
                state.hook()
        finally:
            assert (local, shared, supplement) == before

    monkeypatch.setattr(boundary, "validate_scanner_installation_evidence", committed_policy)
    return state


def after_pre_stamp(stamp):
    check = stamp.h.ready()
    assert check.check_post_ddl_pre_stamp()["schema_head"] == "0030"
    assert check.phase == "postchecked"
    return check


def after_fake_stamp(stamp):
    check = after_pre_stamp(stamp)
    # Only this fake connection's caller changes the simulated physical head.
    # The guard never executes UPDATE/stamp/transaction control to achieve it.
    stamp.h.connection.heads = [{"version_num": "0031"}]
    return check


def test_fixed_post_stamp_path_keeps_original_witness_and_real_metadata_head(stamp):
    h = stamp.h
    check = after_fake_stamp(stamp)
    original_scope, original_transaction, original_deadline = check._base_scope, h.connection.transaction, check.deadline
    before_heads = deepcopy(h.connection.heads)
    result = check.check_post_stamp()
    assert result == {"phase": "post_stamp", "schema_head": "0031", "target_schema": "0031",
        "database_oid": 42, "role_oid": 77, "families": 40}
    assert check.phase == "post_stamp_checked" and check.role_oid == 77
    assert check._base_scope == original_scope and h.connection.transaction is original_transaction
    assert check.deadline == original_deadline and h.connection.scope["transaction_id"] == "100"
    assert h.connection.heads == before_heads and len(h.post_calls) == len(stamp.calls) == 1
    assert h.collector_calls == ["previous", "local", "shared", "local", "shared"]
    assert tuple(check.observations[-3:]) == stamp.inputs[0]
    assert all(result.closed is True and result.close_calls == 1 for result in h.connection.results)
    assert all(statement.lstrip().startswith("SELECT ") for statement, _ in h.connection.calls)
    assert h.connection.calls[-1][0] == boundary._SCOPE_SQL
    assert h.connection.control_calls == []


@pytest.mark.parametrize("phase", ["new", "prechecked", "role_bound", "failed"])
def test_post_stamp_requires_the_successful_pre_stamp_phase_before_any_sql(stamp, phase):
    h = stamp.h
    if phase == "role_bound":
        check = h.ready()
    else:
        check = h.make()
        if phase == "prechecked":
            check.check_previous()
        elif phase == "failed":
            reject(check, check.check_post_ddl_pre_stamp)
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    reject(check, check.check_previous)
    assert len(h.connection.calls) == before and check._reader.stopped is True and stamp.calls == []


def test_duplicate_post_stamp_is_terminal_without_io(stamp):
    check = after_fake_stamp(stamp)
    check.check_post_stamp()
    before = len(stamp.h.connection.calls)
    reject(check, check.check_post_stamp)
    reject(check, check.check_post_ddl_pre_stamp)
    assert len(stamp.h.connection.calls) == before and len(stamp.calls) == 1
    assert check._reader.stopped is True


def test_post_stamp_has_no_caller_selected_expected_head(stamp):
    check = after_fake_stamp(stamp)
    before = len(stamp.h.connection.calls)
    with pytest.raises(TypeError):
        check.check_post_stamp(expected_head="0030")
    assert len(stamp.h.connection.calls) == before and stamp.calls == []
    assert check.phase == "postchecked" and stamp.h.connection.heads == [{"version_num": "0031"}]


@pytest.mark.parametrize("heads", [[], [{"version_num": "0030"}], [{"version_num": "0029"}],
    [{"version_num": "0031"}] * 2, [{"version_num": "0030"}, {"version_num": "0031"}]])
def test_post_stamp_requires_exact_single_physical_head0031(stamp, heads):
    check = after_pre_stamp(stamp)
    stamp.h.connection.heads = deepcopy(heads)
    reject(check, check.check_post_stamp)
    assert stamp.h.connection.heads == heads and stamp.calls == []


def test_existing_pre_stamp_entry_still_refuses_physical_head0031(stamp):
    check = stamp.h.ready()
    stamp.h.connection.heads = [{"version_num": "0031"}]
    reject(check, check.check_post_ddl_pre_stamp)
    assert stamp.h.post_calls == stamp.calls == []


@pytest.mark.parametrize(("field", "value"), [
    ("database_name", "other_clone"), ("administrator", "other_admin"), ("login", "other_login"),
    ("backend_pid", 124), ("database_oid", 43), ("transaction_id", "101"),
    ("read_only", "on"), ("isolation", "repeatable read"), ("schemas", ["public"]),
    ("statement_ms", 1999), ("lock_ms", 999), ("timezone", "Asia/Novosibirsk"), ("encoding", "LATIN1"),
])
def test_post_stamp_cannot_replace_any_original_scope_field(stamp, field, value):
    check = after_fake_stamp(stamp)
    stamp.h.connection.scope[field] = value
    reject(check, check.check_post_stamp)
    assert stamp.calls == []


@pytest.mark.parametrize("changed", ["python_transaction", "inactive_transaction", "closed_connection"])
def test_original_connection_and_root_transaction_are_required_before_sql(stamp, changed):
    check = after_fake_stamp(stamp)
    h = stamp.h
    if changed == "python_transaction":
        h.connection.transaction = SimpleNamespace(is_active=True)
    elif changed == "inactive_transaction":
        h.connection.transaction.is_active = False
    else:
        h.connection.closed = True
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    assert len(h.connection.calls) == before and stamp.calls == [] and check._reader.stopped is True


@pytest.mark.parametrize("missing", ["alembic_version", "messenger_accounts", "media_scan_claims"])
def test_post_stamp_requires_parent_head_and_all_new_table_locks(stamp, missing):
    check = after_fake_stamp(stamp)
    stamp.h.connection.locks.remove(missing)
    reject(check, check.check_post_stamp)
    assert stamp.calls == []


@pytest.mark.parametrize(("field", "value"), [("oid", 78), ("rolcanlogin", True)])
def test_post_stamp_keeps_the_bound_nologin_role_identity(stamp, field, value):
    check = after_fake_stamp(stamp)
    stamp.h.connection.role_rows[0][field] = value
    reject(check, check.check_post_stamp)
    assert stamp.calls == []


@pytest.mark.parametrize("dependencies", [[], [{"role_oid": 78}], [{"role_oid": True}], [{"other": 77}]])
def test_dependency_oid_crosslink_precedes_committed_policy(stamp, dependencies):
    check = after_fake_stamp(stamp)
    stamp.h.connection.dependencies = dependencies
    reject(check, check.check_post_stamp)
    assert stamp.calls == []


def test_fake_savepoint_does_not_replace_original_xid(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    h.connection.savepoint()
    stamp.hook = h.connection.savepoint
    assert check.check_post_stamp()["families"] == 40
    assert h.connection.scope["transaction_id"] == "100"


@pytest.mark.parametrize("raises", [False, True])
def test_committed_policy_restart_is_detected_after_return_or_ordinary_raise(stamp, raises):
    check = after_fake_stamp(stamp)
    h = stamp.h

    def restart():
        h.connection.events.append(("committed_policy_entered", "post_stamp"))
        h.connection.raw_restart()
        if raises:
            raise RuntimeError("synthetic_private_committed_policy_error")

    stamp.hook = restart
    reject(check, check.check_post_stamp)
    entered = h.connection.events.index(("committed_policy_entered", "post_stamp"))
    assert any(event == ("sql", boundary._SCOPE_SQL, "101") for event in h.connection.events[entered + 1:])
    assert h.connection.calls[-1][0] == boundary._SCOPE_SQL and len(stamp.calls) == 1


def test_ordinary_committed_policy_failure_still_finishes_full_boundary(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h

    def refusal():
        h.connection.events.append(("committed_policy_raised", "known"))
        raise RuntimeError("synthetic_private_committed_policy_error")

    stamp.hook = refusal
    reject(check, check.check_post_stamp)
    assert [statement for statement, _ in h.connection.calls[-5:]] == [
        boundary._SCOPE_SQL, boundary._HEAD_SQL, boundary._LOCK_SQL, boundary._ROLE_SQL, boundary._SCOPE_SQL]
    assert all(result.closed is True for result in h.connection.results)


@pytest.mark.parametrize("query", [boundary._HEAD_SQL, boundary._LOCK_SQL, boundary._ROLE_SQL])
def test_restart_during_each_final_head_lock_or_role_query_is_seen_by_last_xid(stamp, query):
    check = after_fake_stamp(stamp)
    h = stamp.h
    fired = []

    def restart_at_final(statement):
        if statement == query and stamp.calls and not fired:
            fired.append(True)
            h.connection.raw_restart()

    h.connection.execute_hook = restart_at_final
    reject(check, check.check_post_stamp)
    assert fired == [True] and len(stamp.calls) == 1
    assert h.connection.events[-1] == ("sql", boundary._SCOPE_SQL, "101")


def test_caught_reentrant_post_stamp_refusal_cannot_resume_outer_reader(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    at_reentry = []

    def illegal_reentry():
        at_reentry.append(len(h.connection.calls))
        reject(check, check.check_post_stamp)

    stamp.hook = illegal_reentry
    reject(check, check.check_post_stamp)
    assert len(h.connection.calls) == at_reentry[0] and check._reader.stopped is True
    assert h.connection.control_calls == []


def test_expired_post_stamp_budget_does_not_start_a_query(stamp):
    check = after_fake_stamp(stamp)
    stamp.h.clock.value = check.deadline
    before = len(stamp.h.connection.calls)
    reject(check, check.check_post_stamp)
    assert len(stamp.h.connection.calls) == before and stamp.calls == [] and check._reader.stopped is True


def test_late_post_stamp_driver_return_retains_result_without_materialization_or_close(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    h.connection.execute_hook = lambda _statement: setattr(h.clock, "value", check.deadline - 1)
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    result = h.connection.results[-1]
    assert len(h.connection.calls) == before + 1 and check._reader.results[-1] is result
    assert result.all_calls == result.close_calls == 0 and result.closed is False
    assert check._reader.stopped is True and stamp.calls == []


def test_late_post_stamp_materialization_retains_rows_without_close(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    h.connection.behaviors = [{"all_hook": lambda: setattr(h.clock, "value", check.deadline - 1)}]
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    assert len(h.connection.calls) == before + 1 and check._reader.returns[-1] == [h.connection.scope]
    assert h.connection.results[-1].close_calls == 0 and check._reader.stopped is True


def test_late_post_stamp_close_return_is_retained_without_next_query(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    h.connection.behaviors = [{"close_hook": lambda: setattr(h.clock, "value", check.deadline - 0.0005)}]
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    result = h.connection.results[-1]
    assert len(h.connection.calls) == before + 1 and result.closed is True and result.close_calls == 1
    assert check._reader.returns[-1] is None and check._reader.stopped is True


def test_expiry_inside_committed_policy_prevents_final_sql(stamp):
    check = after_fake_stamp(stamp)
    at_expiry = []

    def expire():
        at_expiry.append(len(stamp.h.connection.calls))
        stamp.h.clock.value = check.deadline

    stamp.hook = expire
    reject(check, check.check_post_stamp)
    assert len(stamp.h.connection.calls) == at_expiry[0] and check._reader.stopped is True


def test_post_stamp_driver_failure_is_terminal_without_replacement_or_close(stamp):
    check = after_fake_stamp(stamp)
    h = stamp.h
    h.connection.execute_error = RuntimeError("synthetic_private_driver_error")
    before = len(h.connection.calls)
    reject(check, check.check_post_stamp)
    reject(check, check.check_post_stamp)
    assert len(h.connection.calls) == before + 1 and check._reader.stopped is True
    assert h.connection.closed is False and h.connection.control_calls == []


@pytest.mark.parametrize("at", ["driver", "materialization", "committed_policy"])
def test_post_stamp_cancellation_propagates_with_no_later_sql_or_close(stamp, at):
    check = after_fake_stamp(stamp)
    h = stamp.h
    failure = asyncio.CancelledError()
    counts_at_cancel = []
    before = len(h.connection.calls)
    closes_before = sum(result.close_calls for result in h.connection.results)

    def cancel():
        counts_at_cancel.append((len(h.connection.calls), sum(result.close_calls for result in h.connection.results)))
        raise failure

    if at == "driver":
        h.connection.execute_error = failure
    elif at == "materialization":
        h.connection.behaviors = [{"all_error": failure}]
    else:
        stamp.hook = cancel
    with pytest.raises(asyncio.CancelledError) as raised:
        check.check_post_stamp()
    assert raised.value is failure and check.phase == "failed" and check._reader.stopped is True
    expected_calls, expected_closes = counts_at_cancel[0] if counts_at_cancel else (before + 1, closes_before)
    assert len(h.connection.calls) == expected_calls
    assert sum(result.close_calls for result in h.connection.results) == expected_closes
    reject(check, check.check_post_stamp)
    assert len(h.connection.calls) == expected_calls and h.connection.closed is False
    assert h.connection.control_calls == []
