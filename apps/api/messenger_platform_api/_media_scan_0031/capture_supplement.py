"""Read-only supplement to the 0031 installation catalogue capture.

The caller owns the existing connection, original task, session timeouts and
transaction. Before calling, it must establish REPEATABLE READ/READ ONLY and
server statement/lock timeouts bounded by two/one seconds, respectively, and
retain ownership on error or cancellation. This module starts no transaction,
sets no session values, opens no connection and never retries or cleans up.
No returned data includes role secrets or raw setting values. This is neither a
complete cluster dependency inventory nor permission for a later operation.
"""

import asyncio
import math
import re


_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_VIRTUAL_XID = re.compile(r"(?:0|[1-9][0-9]*)/[1-9][0-9]*\Z", re.ASCII)
_SNAPSHOT = re.compile(r"[0-9]{1,20}:[0-9]{1,20}:(?:[0-9]{1,20}(?:,[0-9]{1,20})*)?\Z", re.ASCII)
_TABLES = ("media_resource_usage", "inbox_storage_births", "inbox_storage_receipt_charges",
    "storage_cleanup_transitions", "media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements", "media_source_usage",
    "media_tenant_usage", "media_account_usage", "media_receive_controls", "media_receive_sessions",
    "media_process_domain", "media_process_owners", "media_receive_ownership", "media_scan_controls",
    "media_scan_claims", "media_scan_structural_results", "media_scan_antivirus_results", "media_scan_projections")

_SCOPE_SQL = """SELECT current_database() AS database_name,current_user::text AS administrator,
    session_user::text AS login,pg_backend_pid() AS backend_pid,
    current_setting('transaction_isolation') AS isolation,current_setting('transaction_read_only') AS read_only,
    current_schemas(true) AS schemas,pg_current_snapshot()::text AS snapshot,
    ARRAY(SELECT l.virtualxid::text FROM pg_catalog.pg_locks l WHERE l.pid=pg_backend_pid()
        AND l.locktype='virtualxid' AND l.mode='ExclusiveLock' AND l.granted ORDER BY 1) AS virtual_xids,
    (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=current_database()) AS database_oid,
    (SELECT oid::bigint FROM pg_catalog.pg_roles WHERE rolname='messenger_media_scanner') AS role_oid,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='statement_timeout') AS statement_ms,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='lock_timeout') AS lock_ms,
    current_setting('server_encoding') AS encoding,current_setting('TimeZone') AS timezone"""
_HEAD_SQL = "SELECT version_num FROM public.alembic_version ORDER BY version_num"
_INDEX_SQL = """SELECT t.relname::text AS table_name,x.relname::text AS index_name,
    i.indisvalid,i.indisready,i.indislive,i.indisunique,i.indimmediate,i.indisprimary,i.indisexclusion,i.indcheckxmin
    FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class t ON t.oid=i.indrelid
    JOIN pg_catalog.pg_namespace tn ON tn.oid=t.relnamespace
    JOIN pg_catalog.pg_class x ON x.oid=i.indexrelid JOIN pg_catalog.pg_namespace xn ON xn.oid=x.relnamespace
    WHERE tn.nspname='public' AND xn.nspname='public'
        AND (t.relname=ANY($1::text[]) OR x.relname LIKE 'uq_inbox_storage_%')
    ORDER BY t.relname,x.relname"""
_DEPENDENCY_SQL = """SELECT d.dbid::bigint AS database_oid,n.nspname||'.'||c.relname AS class_identity,
    d.objid::bigint AS objid,d.objsubid,d.deptype::text AS deptype,d.refobjid::bigint AS role_oid,
    CASE WHEN d.dbid=$2 AND d.classid='pg_catalog.pg_proc'::regclass
            THEN pn.nspname||'.'||p.proname
        WHEN d.dbid=$2 AND d.classid='pg_catalog.pg_namespace'::regclass THEN sn.nspname ELSE NULL END AS local_object_name,
    CASE WHEN d.dbid=$2 AND d.classid='pg_catalog.pg_proc'::regclass
        THEN pg_catalog.pg_get_function_identity_arguments(p.oid) ELSE NULL END AS local_identity_arguments,
    CASE WHEN d.dbid=$2 AND d.classid='pg_catalog.pg_proc'::regclass
            THEN pg_catalog.pg_get_userbyid(p.proowner)
        WHEN d.dbid=$2 AND d.classid='pg_catalog.pg_namespace'::regclass
            THEN pg_catalog.pg_get_userbyid(sn.nspowner) ELSE NULL END AS local_owner
    FROM pg_catalog.pg_shdepend d LEFT JOIN pg_catalog.pg_class c ON c.oid=d.classid
    LEFT JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
    LEFT JOIN pg_catalog.pg_proc p ON d.dbid=$2 AND d.classid='pg_catalog.pg_proc'::regclass AND p.oid=d.objid
    LEFT JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
    LEFT JOIN pg_catalog.pg_namespace sn ON d.dbid=$2 AND d.classid='pg_catalog.pg_namespace'::regclass AND sn.oid=d.objid
    WHERE d.refclassid='pg_catalog.pg_authid'::regclass AND d.refobjid=$1
    ORDER BY d.dbid,d.classid,d.objid,d.objsubid,d.deptype"""
_SETTING_SQL = """SELECT s.setdatabase::bigint AS database_oid,s.setrole::bigint AS role_oid,
    coalesce(cardinality(s.setconfig),0)::bigint AS entry_count,
    CASE WHEN s.setrole=0 AND s.setdatabase=$2 THEN
        (coalesce(cardinality(s.setconfig),0)=0 OR
         (cardinality(s.setconfig)=2 AND
          ARRAY(SELECT pg_catalog.convert_to(v,'UTF8') FROM unnest(s.setconfig) AS v
              ORDER BY pg_catalog.convert_to(v,'UTF8'))=
              ARRAY[pg_catalog.convert_to('lock_timeout=5000ms','UTF8'),
                    pg_catalog.convert_to('statement_timeout=15000ms','UTF8')]))
        ELSE false END AS only_allowed
    FROM pg_catalog.pg_db_role_setting s
    WHERE s.setrole=$1 OR (s.setrole=0 AND (s.setdatabase=0 OR s.setdatabase=$2))
    ORDER BY s.setrole,s.setdatabase"""
_SCOPE_FIELDS = frozenset(("database_name", "administrator", "login", "backend_pid", "isolation", "read_only",
    "schemas", "snapshot", "virtual_xids", "database_oid", "role_oid", "statement_ms", "lock_ms", "encoding", "timezone"))
_INDEX_FIELDS = frozenset(("table_name", "index_name", "indisvalid", "indisready", "indislive", "indisunique",
    "indimmediate", "indisprimary", "indisexclusion", "indcheckxmin"))
_DEPENDENCY_FIELDS = frozenset(("database_oid", "class_identity", "objid", "objsubid", "deptype", "role_oid",
    "local_object_name", "local_identity_arguments", "local_owner"))
_SETTING_FIELDS = frozenset(("database_oid", "role_oid", "entry_count", "only_allowed"))


class ScannerSupplementCaptureError(RuntimeError):
    """Fixed error: no SQL, settings, role values or driver exception text."""

    def __init__(self):
        super().__init__("media_scan_supplement_capture_invalid")


def _require(value):
    if value is not True:
        raise ScannerSupplementCaptureError() from None


def _now():
    return asyncio.get_running_loop().time()


def _check(deadline):
    _require(type(deadline) in (int, float) and math.isfinite(deadline) and deadline - _now() >= 2.0)


async def _fetch(connection, deadline, query, *arguments):
    _check(deadline)
    rows = await connection.fetch(query, *arguments)
    _check(deadline)
    _require(type(rows) is list)
    return [dict(row) for row in rows]


def _scope_valid(scope, administrator, expected_database):
    _require(type(scope) is dict and set(scope) == _SCOPE_FIELDS
        and all(type(key) is str for key in scope)
        and all(type(scope[key]) is str for key in ("database_name", "administrator", "login", "isolation", "read_only", "encoding"))
        and scope["database_name"] == expected_database and scope["administrator"] == scope["login"] == administrator
        and scope["isolation"] in {"repeatable read", "serializable"} and scope["read_only"] == "on"
        and scope["schemas"] == ["pg_catalog", "public"] and scope["encoding"] == "UTF8"
        and all(type(scope[key]) is int and 0 < scope[key] < 2**32 for key in ("backend_pid", "database_oid", "role_oid"))
        and type(scope["statement_ms"]) is type(scope["lock_ms"]) is int
        and 1 <= scope["statement_ms"] <= 2000 and 1 <= scope["lock_ms"] <= min(1000, scope["statement_ms"])
        and type(scope["timezone"]) is str and 1 <= len(scope["timezone"]) <= 128
        and type(scope["snapshot"]) is str and len(scope["snapshot"]) <= 262144
        and _SNAPSHOT.fullmatch(scope["snapshot"]) is not None
        and type(scope["virtual_xids"]) is list and len(scope["virtual_xids"]) == 1
        and type(scope["virtual_xids"][0]) is str and len(scope["virtual_xids"][0]) <= 128
        and _VIRTUAL_XID.fullmatch(scope["virtual_xids"][0]) is not None)


def _rows(rows, fields):
    _require(type(rows) is list and all(type(row) is dict and set(row) == fields
        and all(type(key) is str for key in row) for row in rows))
    return rows


async def capture_scanner_installation_supplement(connection, *, administrator, expected_database, deadline):
    """Capture three unqualified metadata families in the caller's RO snapshot.

    Absolute monotonic deadline is never renewed. The connection/facade must
    already enforce the bounded timeouts before the first SQL dispatch; this
    routine verifies their observed settings, but cannot set or establish them.
    On unknown, cancellation or late response, the caller must retain the task
    and connection and not use partial data as a successful observation.
    """
    try:
        _require(type(administrator) is str and _NAME.fullmatch(administrator) is not None
            and type(expected_database) is str and _NAME.fullmatch(expected_database) is not None)
        _check(deadline)
        _require(connection.is_in_transaction() is True)
        before_rows = await _fetch(connection, deadline, _SCOPE_SQL)
        _require(len(before_rows) == 1)
        before = before_rows[0]
        _scope_valid(before, administrator, expected_database)
        _require(await _fetch(connection, deadline, _HEAD_SQL) == [{"version_num": "0031"}])
        indexes = _rows(await _fetch(connection, deadline, _INDEX_SQL, list(_TABLES)), _INDEX_FIELDS)
        _require(all(type(row["table_name"]) is str and type(row["index_name"]) is str
            and all(type(row[key]) is bool for key in _INDEX_FIELDS - {"table_name", "index_name"}) for row in indexes))
        dependencies = _rows(await _fetch(connection, deadline, _DEPENDENCY_SQL, before["role_oid"],
            before["database_oid"]), _DEPENDENCY_FIELDS)
        _require(all(type(row["database_oid"]) is int and 0 <= row["database_oid"] < 2**32
            and type(row["role_oid"]) is int and row["role_oid"] == before["role_oid"]
            and type(row["objid"]) is int and 0 < row["objid"] < 2**32
            and type(row["objsubid"]) is int and row["objsubid"] >= 0
            and type(row["class_identity"]) is str and bool(row["class_identity"])
            and type(row["deptype"]) is str and len(row["deptype"]) == 1
            and all(row[key] is None or type(row[key]) is str
                for key in ("local_object_name", "local_identity_arguments", "local_owner")) for row in dependencies))
        settings = _rows(await _fetch(connection, deadline, _SETTING_SQL, before["role_oid"],
            before["database_oid"]), _SETTING_FIELDS)
        _require(all(type(row["database_oid"]) is int and 0 <= row["database_oid"] < 2**32
            and type(row["role_oid"]) is int and row["role_oid"] in (0, before["role_oid"])
            and type(row["entry_count"]) is int and row["entry_count"] >= 0
            and type(row["only_allowed"]) is bool for row in settings))
        _require(await _fetch(connection, deadline, _HEAD_SQL) == [{"version_num": "0031"}])
        after_rows = await _fetch(connection, deadline, _SCOPE_SQL)
        _require(len(after_rows) == 1)
        _scope_valid(after_rows[0], administrator, expected_database)
        _require(before == after_rows[0] and connection.is_in_transaction() is True)
        _check(deadline)
        return {"index_states": indexes, "scanner_dependencies": dependencies, "setting_safety": settings}
    except ScannerSupplementCaptureError:
        raise
    except Exception:
        # No SQL text, driver diagnostics, secret, or connection details escape.
        raise ScannerSupplementCaptureError() from None
