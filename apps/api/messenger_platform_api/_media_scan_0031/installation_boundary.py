"""Owned RW/RC checks across PRE0030, fresh role creation and real stamping.

No connection, DDL, settings, locks, COMMIT/ROLLBACK or cleanup is performed.
The caller retains this object and its original connection/task on any error,
and owns global writer/DDL/role quiescence for the complete cutover. RC reads
are not one snapshot. Construct before PRE, keep through DDL, then call POST;
creating a new object only after DDL cannot substitute for the original witness.
No migration or startup integration is registered by this module.
"""
import math
import re
import time

from . import capture_supplement as supplement
from . import catalog_queries
from .catalog_policy import validate_scanner_installation_evidence
from .phase_policy import validate_post_ddl_pre_stamp_evidence
from .._media_scan_previous import collect_0030 as previous
from .._media_scan_previous.checks import canonical_check_definition
from .._media_scan_previous.validate_0030 import validate_storage_protections


_ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
_PARENT_LOCKS = (*previous._CUTOVER_LOCKS, "alembic_version")
_NEW_LOCKS = ("media_scan_controls", "media_scan_claims", "media_scan_structural_results",
    "media_scan_antivirus_results", "media_scan_projections")
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_XID = re.compile(r"[1-9][0-9]{0,19}\Z", re.ASCII)
_now = time.monotonic
_SCOPE_SQL = """SELECT current_database() AS database_name,current_user::text AS administrator,
    session_user::text AS login,pg_backend_pid() AS backend_pid,
    current_setting('transaction_isolation') AS isolation,current_setting('transaction_read_only') AS read_only,
    current_schemas(true) AS schemas,pg_current_xact_id()::text AS transaction_id,
    (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=current_database()) AS database_oid,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='statement_timeout') AS statement_ms,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='lock_timeout') AS lock_ms,
    current_setting('server_encoding') AS encoding,current_setting('TimeZone') AS timezone"""
_LOCK_SQL = """SELECT DISTINCT c.relname FROM pg_catalog.pg_locks l
    JOIN pg_catalog.pg_class c ON c.oid=l.relation JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
    WHERE l.pid=pg_backend_pid() AND l.locktype='relation' AND l.granted
    AND l.mode='AccessExclusiveLock' AND n.nspname='public' AND c.relname=ANY($1::text[])
    ORDER BY c.relname"""
_HEAD_SQL = "SELECT version_num FROM public.alembic_version ORDER BY version_num"
_ROLE_SQL = """SELECT oid::bigint AS oid,rolname,rolcanlogin,rolsuper,rolinherit,rolcreatedb,
    rolcreaterole,rolreplication,rolbypassrls,rolconnlimit,rolvaliduntil IS NOT NULL AS expires
    FROM pg_catalog.pg_roles WHERE rolname='messenger_media_scanner'"""


class ScannerInstallationBoundaryError(ValueError):
    """Fixed diagnostic with no SQL, row values or underlying driver message."""

    def __init__(self):
        super().__init__("media_scan_installation_boundary_invalid")


def _require(value):
    if value is not True:
        raise ScannerInstallationBoundaryError() from None


class _Reader:
    """Retain raw results/returns before deadline postchecks; never cancel SQL."""

    def __init__(self, owner):
        self.owner, self.stopped = owner, False
        self.results, self.returns = [], []

    def check(self, *, sql=True):
        owner = self.owner
        try:
            _require(not self.stopped and owner.phase != "failed"
                and _now() < owner.deadline - (2.0 if sql else 0.001))
            _require(owner._connection.closed is False and owner._connection.in_transaction() is True
                and owner._connection.get_transaction() is owner._transaction
                and owner._transaction.is_active is True)
        except BaseException:
            self.stopped = True
            raise

    def execute(self, statement, parameters):
        self.check()
        try:
            result = self.owner._connection.exec_driver_sql(statement, tuple(parameters))
            self.results.append(result)
        except BaseException:
            self.stopped = True
            raise
        self.check()
        return result

    def fetch(self, statement, *parameters):
        result = self.execute(statement, parameters)
        try:
            try:
                rows = [dict(row) for row in result.mappings().all()]
                self.returns.append(rows)
            except BaseException:
                self.stopped = True
                raise
            self.check()
            return rows
        finally:
            # A late/unknown operation retains the original result. There is
            # no automatic close/rollback competing with its owner.
            if not self.stopped:
                self.check(sql=False)
                try:
                    value = result.close()
                    self.returns.append(value)
                except BaseException:
                    self.stopped = True
                    raise
                self.check(sql=False)
                try:
                    _require(value is None and result.closed is True)
                except BaseException:
                    self.stopped = True
                    raise

    def fetchval(self, statement, *parameters):
        rows = self.fetch(statement, *parameters)
        _require(len(rows) == 1 and len(rows[0]) == 1)
        return next(iter(rows[0].values()))


class ScannerInstallationCheck:
    """One-shot original transaction witness, retained by its caller before I/O.

    Required caller order: hold21 parent/head AX locks and2s/1s LOCAL limits;
    construct; check_previous(); CREATE ROLE NOLOGIN and obtain its OID in the
    same transaction; bind_created_scanner(role_oid=...); execute additive DDL;
    SET CONSTRAINTS ALL IMMEDIATE; check_post_ddl_pre_stamp(); caller/framework
    stamps0031 in that same transaction; check_post_stamp(). Neither POST call
    commits. Role creation ACK and external quiescence are caller evidence,
    not inferred from a supplied OID.
    Any refusal makes this object terminal. Caller decides known rollback only
    after its original driver/task physically settles; this object never does it.
    """

    def __init__(self, connection, *, expected_database, deadline):
        _require(type(expected_database) is str and _NAME.fullmatch(expected_database) is not None
            and type(deadline) in (int, float) and math.isfinite(deadline))
        _require(connection.dialect.name == "postgresql" and connection.dialect.driver == "asyncpg"
            and connection.dialect.paramstyle == "numeric_dollar" and connection.closed is False
            and connection.in_transaction() is True)
        transaction = connection.get_transaction()
        _require(transaction is not None and transaction.is_active is True)
        self._connection, self._transaction = connection, transaction
        self._database, self._deadline = expected_database, deadline
        self._phase, self._base_scope, self._role_oid = "new", None, None
        self._requested_role_oid = None
        self._reader = _Reader(self)
        self.observations = []

    @property
    def deadline(self):
        return self._deadline

    @property
    def phase(self):
        return self._phase

    @property
    def role_oid(self):
        return self._role_oid

    def _scope(self):
        rows = self._reader.fetch(_SCOPE_SQL)
        fields = {"database_name", "administrator", "login", "backend_pid", "isolation", "read_only",
            "schemas", "transaction_id", "database_oid", "statement_ms", "lock_ms", "encoding", "timezone"}
        _require(len(rows) == 1 and set(rows[0]) == fields)
        value = rows[0]
        _require(value["database_name"] == self._database and value["administrator"] == value["login"] == "postgres"
            and value["isolation"] == "read committed" and value["read_only"] == "off"
            and value["schemas"] == ["pg_catalog", "public"] and value["encoding"] == "UTF8"
            and all(type(value[key]) is int and 0 < value[key] < 2**32 for key in ("backend_pid", "database_oid"))
            and type(value["statement_ms"]) is type(value["lock_ms"]) is int
            and 1 <= value["statement_ms"] <= 2000 and 1 <= value["lock_ms"] <= min(1000, value["statement_ms"])
            and type(value["transaction_id"]) is str and _XID.fullmatch(value["transaction_id"]) is not None
            and int(value["transaction_id"]) <= 2**64-1
            and type(value["timezone"]) is str and 1 <= len(value["timezone"]) <= 128)
        normalized = tuple((key, tuple(item) if key == "schemas" else item) for key, item in sorted(value.items()))
        if self._base_scope is not None:
            _require(normalized == self._base_scope)
        return normalized

    def _boundary(self, *, new_tables=False, role=False, post_stamp=False):
        _require(type(post_stamp) is bool and (not post_stamp or new_tables is role is True))
        self._scope()
        _require(self._reader.fetch(_HEAD_SQL) == [{"version_num": "0031" if post_stamp else "0030"}])
        expected = (*_PARENT_LOCKS, *(_NEW_LOCKS if new_tables else ()))
        rows = self._reader.fetch(_LOCK_SQL, list(expected))
        _require(all(set(row) == {"relname"} and type(row["relname"]) is str for row in rows)
            and len(rows) == len(expected) and {row["relname"] for row in rows} == set(expected))
        rows = self._reader.fetch(_ROLE_SQL)
        if not role:
            _require(rows == [])
        else:
            keys = {"oid", "rolname", "rolcanlogin", "rolsuper", "rolinherit", "rolcreatedb", "rolcreaterole",
                "rolreplication", "rolbypassrls", "rolconnlimit", "expires"}
            _require(len(rows) == 1 and set(rows[0]) == keys and type(rows[0]["oid"]) is int
                and rows[0]["oid"] == self._requested_role_oid and rows[0]["rolname"] == "messenger_media_scanner"
                and type(rows[0]["rolconnlimit"]) is int and rows[0]["rolconnlimit"] == -1
                and all(rows[0][key] is False for key in keys - {"oid", "rolname", "rolconnlimit"}))
        # The final XID witness follows every head/lock/role query too. A raw
        # COMMIT/BEGIN may retain SQLAlchemy's RootTransaction Python object.
        self._scope()

    def _finish_boundary(self, **options):
        if not self._reader.stopped:
            self._boundary(**options)

    def _admit(self, phase, condition=True):
        if self.phase != phase or condition is not True:
            self._phase = "failed"
            self._reader.stopped = True
            raise ScannerInstallationBoundaryError() from None

    def check_previous(self):
        self._admit("new")
        self._phase = "checking_previous"
        try:
            self._base_scope = self._scope()
            self._boundary()
            try:
                actual = previous._capture_groups(self._reader, _ROLES)
                self.observations.append(actual)
                summary = validate_storage_protections(actual, "postgres", _ROLES,
                    normalize_check=canonical_check_definition, maintenance_login=False)
                _require(type(summary) is dict and summary.get("schema_head") == "0030"
                    and summary.get("tables") == 19 and summary.get("functions") == 59)
            except BaseException as error:
                if not isinstance(error, Exception):
                    self._reader.stopped = True
                raise
            finally:
                self._finish_boundary()
            self._phase = "prechecked"
            return None
        except BaseException as error:
            self._phase = "failed"
            if isinstance(error, Exception):
                raise ScannerInstallationBoundaryError() from None
            raise

    def bind_created_scanner(self, *, role_oid):
        self._admit("prechecked", type(role_oid) is int and 0 < role_oid < 2**32)
        self._requested_role_oid = role_oid
        self._phase = "binding_role"
        try:
            self._boundary(role=True)
            self._role_oid = role_oid
            self._phase = "role_bound"
            return None
        except BaseException as error:
            self._phase = "failed"
            if isinstance(error, Exception):
                raise ScannerInstallationBoundaryError() from None
            raise

    def check_post_ddl_pre_stamp(self):
        self._admit("role_bound", self._role_oid == self._requested_role_oid)
        self._phase = "checking_post"
        try:
            self._boundary(new_tables=True, role=True)
            try:
                local, shared, extra, database_oid = self._collect_target_catalogue()
                validate_post_ddl_pre_stamp_evidence(local, shared, extra,
                    database_name=self._database, database_oid=database_oid)
                self._reader.check(sql=False)
            except BaseException as error:
                if not isinstance(error, Exception):
                    self._reader.stopped = True
                raise
            finally:
                self._finish_boundary(new_tables=True, role=True)
            self._phase = "postchecked"
            return {"phase": "post_ddl_pre_stamp", "schema_head": "0030", "target_schema": "0031",
                "database_oid": database_oid, "role_oid": self._role_oid, "families": 40}
        except BaseException as error:
            self._phase = "failed"
            if isinstance(error, Exception):
                raise ScannerInstallationBoundaryError() from None
            raise

    def _collect_target_catalogue(self):
        """Read the actual target metadata without replacing its observed head."""
        local = catalog_queries.collect_local(self._reader, _ROLES)
        self.observations.append(local)
        shared = catalog_queries.collect_shared(self._reader, _ROLES)
        self.observations.append(shared)
        database_oid = dict(self._base_scope)["database_oid"]
        extra = {
            "index_states": self._reader.fetch(supplement._INDEX_SQL, list(supplement._TABLES)),
            "scanner_dependencies": self._reader.fetch(supplement._DEPENDENCY_SQL, self._role_oid, database_oid),
            "setting_safety": self._reader.fetch(supplement._SETTING_SQL, self._role_oid, database_oid),
        }
        self.observations.append(extra)
        _require(bool(extra["scanner_dependencies"]) and all(type(row.get("role_oid")) is int
            and row["role_oid"] == self._role_oid for row in extra["scanner_dependencies"]))
        return local, shared, extra, database_oid

    def check_post_stamp(self):
        """Check actual0031 after the caller/framework stamps in the original TX.

        Admit this call once, only after the genuine0030 PRE_STAMP check. The
        committed policy inspects all forty families with real head0031, while
        the original connection/RootTransaction/XID,26 AX locks and bound NOLOGIN
        role remain fixed. A successful DTO claims no COMMIT or Alembic action.
        """
        self._admit("postchecked", self._role_oid == self._requested_role_oid)
        self._phase = "checking_post_stamp"
        try:
            self._boundary(new_tables=True, role=True, post_stamp=True)
            try:
                local, shared, extra, database_oid = self._collect_target_catalogue()
                validate_scanner_installation_evidence(local, shared, extra,
                    database_name=self._database, database_oid=database_oid)
                self._reader.check(sql=False)
            except BaseException as error:
                if not isinstance(error, Exception):
                    self._reader.stopped = True
                raise
            finally:
                self._finish_boundary(new_tables=True, role=True, post_stamp=True)
            self._phase = "post_stamp_checked"
            return {"phase": "post_stamp", "schema_head": "0031", "target_schema": "0031",
                "database_oid": database_oid, "role_oid": self._role_oid, "families": 40}
        except BaseException as error:
            self._phase = "failed"
            if isinstance(error, Exception):
                raise ScannerInstallationBoundaryError() from None
            raise
