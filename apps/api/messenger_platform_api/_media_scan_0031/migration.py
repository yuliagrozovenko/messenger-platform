"""Supplied-connection installer for the explicit 0030 to 0031 migration.

Intended package location: messenger_platform_api/_media_scan_0031/migration.py.
The owner retains this object before run(), and supplies an exclusive active
asyncpg RW/RC root transaction as postgres, with LOCAL search_path pg_catalog,
public and statement/lock limits bounded by 2s/1s. The owner retains the LOCAL
setup ACKs, the dedicated-cluster maintenance fence and a durable planned role
marker. Activity snapshots supplement that fence. The owner supervises the
original task and handles its settlement and transaction finalization.

The production env dispatches to run_scanner_environment() when either of the
two handoff attributes is present. Its generic path independently rejects a
destination that includes 0031 before engine creation. Revision 0031's upgrade
calls upgrade_scanner_revision(). Both hooks require this operation's exact
typed handoff and active original transaction. This draft registers neither.
"""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import re
import time

from alembic import command, context, op
from alembic.config import Config

from messenger_platform_api import media_scan_0031_sql as authority
from messenger_platform_api._media_scan_0031.cursor_boundary import CursorDispatchBoundary
from messenger_platform_api._media_scan_0031.installation_boundary import ScannerInstallationCheck, _PARENT_LOCKS


INSTALLATION_ATTRIBUTE = "scanner_installation_0031"
__all__ = ["INSTALLATION_ATTRIBUTE", "ScannerMigration0031", "ScannerMigration0031Error",
    "run_scanner_environment", "upgrade_scanner_revision"]

_now = time.monotonic
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_MARKER = re.compile(r"media-scan-0031-[a-f0-9]{32}\Z", re.ASCII)
_ROLE_IDENTITY_SQL = """SELECT oid::bigint AS oid,pg_catalog.shobj_description(oid,'pg_authid') AS marker
    FROM pg_catalog.pg_roles WHERE rolname='messenger_media_scanner'"""
_OTHER_CLIENTS_SQL = """SELECT count(*) AS clients FROM pg_catalog.pg_stat_activity
    WHERE backend_type='client backend' AND pid<>pg_catalog.pg_backend_pid()"""
_DATABASE_OWNER_SQL = """SELECT pg_catalog.pg_get_userbyid(datdba)::text AS owner
    FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()"""
_DDL = (*authority.SCHEMA_SQL, *authority.FUNCTION_SQL, *authority.TRIGGER_SQL,
    *authority.REVISION_SECURITY_SQL, *authority.TABLE_SECURITY_SQL, *authority.FUNCTION_SECURITY_SQL)


class ScannerMigration0031Error(RuntimeError):
    def __init__(self):
        super().__init__("media_scan_migration_0031_refused")


def _require(value):
    if value is not True:
        raise ScannerMigration0031Error() from None


def _oid(value):
    return type(value) is int and 0 < value < 2**32


class _InstallationContext:
    __slots__ = ("owner", "config")

    def __init__(self, owner, config):
        self.owner = owner
        self.config = config


class ScannerMigration0031:
    """One shot on the supplied AsyncConnection and its existing root transaction.

    expected_database_oid comes from the caller's owned target identity.
    role_marker has form media-scan-0031- followed by 32 lowercase hex digits.
    A successful return reports readiness for the caller's separate COMMIT.
    Any refusal after run starts conservatively marks the operation unknown.
    Raw results, errors, framework contexts and the original task stay private.
    """

    def __init__(self, connection, *, expected_database, expected_database_oid, deadline, role_marker):
        self._connection = connection
        self._database = expected_database
        self._database_oid = expected_database_oid
        self._deadline = deadline
        self._role_marker = role_marker
        self._phase = "new"
        self._unknown = False
        self._task = None
        self._sync = self._async_transaction = self._root_transaction = None
        self._guard = self._observer = self._original_scope = None
        self._config = self._handoff = self._migration_context = None
        self._pending = None
        self._returns, self._results, self._errors = [], [], []
        self._creation_attempted = self._creation_ack = False
        self._role_oid = None
        self._upgrade_count = self._callback_count = 0
        self._pre_stamp_summary = self._post_stamp_summary = None
        self._observer_summary = None
        try:
            _require(type(expected_database) is str and _NAME.fullmatch(expected_database) is not None
                and _oid(expected_database_oid) and type(deadline) in (int, float) and math.isfinite(deadline)
                and type(role_marker) is str and _MARKER.fullmatch(role_marker) is not None)
            self._sync = connection.sync_connection
            self._async_transaction = connection.get_transaction()
            self._root_transaction = self._sync.get_transaction()
            self._connection_check()
        except BaseException as error:
            self._fail(error)

    @property
    def phase(self):
        return self._phase

    @property
    def unknown(self):
        return self._unknown

    @property
    def role_oid(self):
        return self._role_oid

    @property
    def deadline(self):
        return self._deadline

    def _connection_check(self):
        connection, sync = self._connection, self._sync
        _require(connection.closed is False and connection.invalidated is False
            and connection.sync_connection is sync and connection.in_transaction() is True
            and connection.get_transaction() is self._async_transaction
            and self._async_transaction is not None and self._async_transaction.is_active is True
            and self._async_transaction.sync_transaction is self._root_transaction
            and sync.closed is False and sync.invalidated is False and sync.in_transaction() is True
            and sync.get_nested_transaction() is None and sync.get_transaction() is self._root_transaction
            and self._root_transaction is not None and self._root_transaction.is_active is True
            and sync.dialect.name == "postgresql" and sync.dialect.driver == "asyncpg"
            and sync.dialect.paramstyle == "numeric_dollar")

    def _fail(self, error):
        self._errors.append(error)
        self._unknown = self._unknown or self._task is not None
        self._phase = "failed"
        if self._observer is not None:
            try:
                self._returns.append(("observer_stop", self._observer.stop()))
            except BaseException as stop_error:
                self._errors.append(stop_error)
        if isinstance(error, Exception):
            raise ScannerMigration0031Error() from None
        raise error

    def _check(self, *, sql=True):
        _require(self._phase not in ("new", "failed", "ready_for_commit")
            and self._task is not None and asyncio.current_task() is self._task
            and _now() < self._deadline - (2.0 if sql else 0.001))
        self._connection_check()
        if self._guard is not None:
            _require(self._guard.phase != "failed" and self._guard._reader.stopped is False)
        _require(self._phase != "failed")

    def _call(self, label, factory, *, sql=False, retain=None):
        self._check(sql=sql)
        _require(self._pending is None)
        self._pending = label
        value = factory()
        self._returns.append((label, value))
        if retain is not None:
            retain(value)
        self._pending = None
        self._check(sql=False)
        return value

    def _execute(self, label, statement, *, retain=None):
        def retain_result(result):
            self._results.append(result)
            if retain is not None:
                retain(result)

        return self._call(label, lambda: self._sync.exec_driver_sql(statement), sql=True, retain=retain_result)

    def _close_result(self, label, result):
        _require(self._call("close:" + label, result.close) is None and result.closed is True)

    def _statement(self, label, statement, *, retain=None):
        self._close_result(label, self._execute(label, statement, retain=retain))

    def _query(self, label, statement, *, retain=None):
        result = self._execute(label, statement)
        mapping = self._call("mappings:" + label, result.mappings)
        raw = self._call("rows:" + label, mapping.all)
        _require(type(raw) is list)
        rows = self._call("normalize:" + label, lambda: [dict(row) for row in raw], retain=retain)
        self._close_result(label, result)
        return rows

    def _quiescence(self):
        self._statement("clear_activity_snapshot", "SELECT pg_catalog.pg_stat_clear_snapshot()")
        rows = self._query("other_clients", _OTHER_CLIENTS_SQL)
        _require(rows == [{"clients": 0}] and type(rows[0]["clients"]) is int)

    def _same_physical_scope(self):
        _require(self._call("physical_scope", self._guard._scope, sql=True) == self._original_scope)

    def _closed_results(self):
        _require(all(result.closed is True for result in self._results)
            and all(result.closed is True for result in self._guard._reader.results))

    def _observer_complete(self, *, detached):
        observer = self._observer
        _require(self._call("observer_settled", observer.assert_settled) is None)
        value = self._call("observer_summary", observer.summary)
        flags = {"stopped", "unknown", "attached", "detached"}
        counts = {"started_count", "completed_count", "pending_count", "core_select_count", "core_update_count",
            "core_other_count", "driver_count"}
        _require(type(value) is dict and set(value) == flags | counts
            and all(type(value[key]) is bool for key in flags)
            and all(type(value[key]) is int and value[key] >= 0 for key in counts)
            and value["stopped"] is value["unknown"] is False and value["detached"] is detached
            and value["attached"] is (not detached) and value["pending_count"] == 0
            and value["core_select_count"] >= 1 and value["core_update_count"] == 1
            and value["core_other_count"] == 0 and value["started_count"] == value["completed_count"]
            and value["started_count"] == sum(value[key] for key in
                ("core_select_count", "core_update_count", "core_other_count", "driver_count")))
        return value

    def _summary(self, *, stamped):
        return {"phase": "post_stamp" if stamped else "post_ddl_pre_stamp",
            "schema_head": "0031" if stamped else "0030", "target_schema": "0031",
            "database_oid": self._database_oid, "role_oid": self._role_oid, "families": 40}

    def _prepare(self):
        _require(len(_PARENT_LOCKS) == 21 and len(authority.TABLES) == 5 and len(authority.SCANNER_SIGNATURES) == 7)
        self._guard = ScannerInstallationCheck(self._sync, expected_database=self._database, deadline=self._deadline)
        self._observer = CursorDispatchBoundary(self._sync, deadline=self._deadline)
        _require(self._call("observer_attach", self._observer.attach, sql=True) is None)
        # Establish the server witness before quiescence reads or acquiring locks.
        self._call("initial_scope", self._guard._scope, sql=True,
            retain=lambda value: setattr(self, "_original_scope", value))
        _require(dict(self._original_scope)["database_oid"] == self._database_oid)
        _require(self._query("database_owner", _DATABASE_OWNER_SQL) == [{"owner": "postgres"}])
        self._quiescence()
        _require(self._query("scanner_absent", _ROLE_IDENTITY_SQL) == [])
        for table in _PARENT_LOCKS:
            self._statement("parent_lock", "LOCK TABLE public." + table + " IN ACCESS EXCLUSIVE MODE")
        self._quiescence()
        self._same_physical_scope()
        _require(self._call("check_previous", self._guard.check_previous, sql=True) is None
            and self._guard.phase == "prechecked" and self._guard._base_scope == self._original_scope)
        self._closed_results()

    def _require_handoff(self, config, handoff):
        self._check()
        _require(config is self._config and handoff is self._handoff and handoff.config is config
            and handoff.owner is self and set(config.attributes) == {"connection", INSTALLATION_ATTRIBUTE}
            and config.attributes["connection"] is self._sync and config.attributes[INSTALLATION_ATTRIBUTE] is handoff)

    def _require_external_context(self, migration):
        _require(migration is self._migration_context and migration.connection is self._sync
            and migration._in_external_transaction is True)

    def _run_environment(self):
        _require(self._phase == "calling_framework" and self._guard.phase == "prechecked"
            and context.is_offline_mode() is False and context.get_revision_argument() == "0031")
        self._phase = "environment"
        value = context.configure(connection=self._sync, target_metadata=None,
            transactional_ddl=True, transaction_per_migration=False, version_table_schema="public",
            on_version_apply=self._on_version_apply)
        self._returns.append(("configure_environment", value))
        self._migration_context = context.get_context()
        self._check()
        _require(value is None)
        self._require_external_context(self._migration_context)
        # The verified external-transaction branch is a no-op transaction scope.
        with context.begin_transaction():
            value = context.run_migrations()
            self._returns.append(("run_migrations", value))
            self._check(sql=False)
            _require(value is None and self._phase == "post_stamp")
        self._check(sql=False)
        self._phase = "environment_finished"

    def _upgrade_revision(self, bind):
        self._require_external_context(context.get_context())
        _require(self._phase == "environment" and bind is self._sync and self._upgrade_count == 0
            and self._guard.phase == "prechecked")
        self._phase = "applying_revision"
        self._upgrade_count += 1
        self._quiescence()
        self._call("previous_boundary_before_create", self._guard._boundary, sql=True)
        self._creation_attempted = True
        self._statement("create_scanner_role", authority.ROLE_SQL,
            retain=lambda _value: setattr(self, "_creation_ack", True))
        self._statement("mark_scanner_role", "COMMENT ON ROLE messenger_media_scanner IS '" + self._role_marker + "'")

        def retain_oid(rows):
            _require(len(rows) == 1 and set(rows[0]) == {"oid", "marker"} and _oid(rows[0]["oid"]))
            self._role_oid = rows[0]["oid"]
            _require(rows[0]["marker"] == self._role_marker)

        self._query("created_scanner_identity", _ROLE_IDENTITY_SQL, retain=retain_oid)
        _require(self._creation_ack is True and _oid(self._role_oid))
        _require(self._call("bind_created_scanner", lambda: self._guard.bind_created_scanner(role_oid=self._role_oid),
            sql=True) is None and self._guard.phase == "role_bound")
        for statement in _DDL:
            self._statement("scanner_ddl", statement)
        self._statement("immediate_constraints", "SET CONSTRAINTS ALL IMMEDIATE")
        self._call("post_ddl_pre_stamp", self._guard.check_post_ddl_pre_stamp, sql=True,
            retain=lambda value: setattr(self, "_pre_stamp_summary", value))
        _require(self._pre_stamp_summary == self._summary(stamped=False) and self._guard.phase == "postchecked")
        self._closed_results()
        self._phase = "pre_stamp"

    def _on_version_apply(self, ctx, step, heads, run_args):
        try:
            self._check()
            self._require_external_context(ctx)
            _require(self._phase == "pre_stamp" and self._upgrade_count == 1 and self._callback_count == 0
                and step.is_upgrade is True and step.is_migration is True and step.is_stamp is False
                and step.up_revision_id == "0031" and tuple(step.up_revision_ids) == ("0031",)
                and tuple(step.down_revision_ids) == ("0030",) and type(heads) is set and heads == {"0031"}
                and type(run_args) is dict and run_args == {})
            self._phase = "checking_stamp"
            self._callback_count += 1
            self._observer_complete(detached=False)
            self._call("post_stamp", self._guard.check_post_stamp, sql=True,
                retain=lambda value: setattr(self, "_post_stamp_summary", value))
            _require(self._post_stamp_summary == self._summary(stamped=True)
                and self._guard.phase == "post_stamp_checked")
            self._closed_results()
            self._phase = "post_stamp"
            return None
        except BaseException as error:
            self._fail(error)

    def _drive(self, sync):
        _require(sync is self._sync and self._phase == "preparing")
        self._check()
        self._prepare()
        config = self._config = Config()
        self._handoff = _InstallationContext(self, config)
        script_location = Path(__file__).resolve().parents[2] / "migrations"
        config.set_main_option("script_location", str(script_location).replace("%", "%%"))
        config.attributes.update({"connection": sync, INSTALLATION_ATTRIBUTE: self._handoff})
        self._check()
        self._phase = "calling_framework"
        value = command.upgrade(config, "0031")
        self._returns.append(("alembic_upgrade", value))
        self._check()
        _require(value is None and self._phase == "environment_finished" and self._upgrade_count == self._callback_count == 1
            and self._guard.phase == "post_stamp_checked")
        self._quiescence()
        self._call("post_command_boundary", lambda: self._guard._boundary(new_tables=True, role=True, post_stamp=True),
            sql=True)
        self._same_physical_scope()
        self._closed_results()
        self._observer_complete(detached=False)
        _require(self._call("observer_detach", self._observer.detach) is None)
        self._observer_summary = self._observer_complete(detached=True)
        self._phase = "framework_finished"
        return None

    async def run(self):
        if self._phase != "new":
            self._fail(ScannerMigration0031Error())
        self._task = asyncio.current_task()
        self._phase = "preparing"
        try:
            self._check()
            value = await self._connection.run_sync(self._drive)
            self._returns.append(("run_sync", value))
            self._check(sql=False)
            _require(value is None and self._phase == "framework_finished")
            self._phase = "ready_for_commit"
            return {"phase": self._phase, "schema_head": "0031", "database_oid": self._database_oid,
                "role_oid": self._role_oid, "pre_stamp_summary": dict(self._pre_stamp_summary),
                "post_stamp_summary": dict(self._post_stamp_summary), "observer_summary": dict(self._observer_summary),
                "framework_private_result_close_claimed": False}
        except BaseException as error:
            self._fail(error)


def _current_handoff():
    config = getattr(context, "config", None)
    _require(type(config) is Config)
    handoff = config.attributes.get(INSTALLATION_ATTRIBUTE)
    _require(type(handoff) is _InstallationContext and type(handoff.owner) is ScannerMigration0031)
    return config, handoff


def run_scanner_environment():
    """The production env delegates its explicit supplied-connection branch here."""
    config, handoff = _current_handoff()
    owner = handoff.owner
    try:
        owner._require_handoff(config, handoff)
        owner._run_environment()
    except BaseException as error:
        owner._fail(error)


def upgrade_scanner_revision():
    """Only the packaged revision 0031 upgrade body calls this hook."""
    config, handoff = _current_handoff()
    owner = handoff.owner
    try:
        owner._require_handoff(config, handoff)
        owner._upgrade_revision(op.get_bind())
    except BaseException as error:
        owner._fail(error)
