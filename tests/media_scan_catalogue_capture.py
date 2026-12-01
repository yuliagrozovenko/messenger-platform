"""Test-only, caller-owned 0031 catalogue observation on an existing RO snapshot.

The caller supplies a source-guarded independent collector and a connection or
facade that enforces the same deadline before every individual driver dispatch.
This helper opens/closes nothing, controls no transaction and performs no DDL.
The caller retains the task and connection on every unknown or cancellation;
external quiescence and marked database ownership remain caller obligations.
"""

import asyncio
from copy import deepcopy
import hashlib
import json
import math
import re

from messenger_platform_api._media_scan_0031.capture_supplement import capture_scanner_installation_supplement
from messenger_platform_api._media_scan_0031.catalog_policy import validate_scanner_installation_evidence


_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_HASH = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
_ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
_SCANNER_TABLES = ("media_scan_controls", "media_scan_claims", "media_scan_structural_results",
    "media_scan_antivirus_results", "media_scan_projections")
_TABLES_SQL = "SELECT relname FROM pg_class WHERE relnamespace='public'::regnamespace AND relkind='r' AND relname<>'alembic_version' ORDER BY relname"
_HEAD_SQL = "SELECT version_num FROM public.alembic_version ORDER BY version_num"


class CatalogueObservationError(RuntimeError):
    """Fixed error; no SQL, row data, URL or driver diagnostics escape."""

    def __init__(self):
        super().__init__("media_scan_catalogue_observation_invalid")


def _require(value):
    if value is not True:
        raise CatalogueObservationError() from None


def _check(deadline):
    _require(type(deadline) in (int, float) and math.isfinite(deadline)
        and deadline - asyncio.get_running_loop().time() >= 2.0)


def _digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _baseline(value):
    _require(type(value) is dict and len(value) == 97)
    result = {}
    for table, item in value.items():
        _require(type(table) is str and _NAME.fullmatch(table) is not None
            and table not in _SCANNER_TABLES and table != "alembic_version"
            and type(item) in (tuple, list) and len(item) == 2
            and type(item[0]) is int and item[0] >= 0 and type(item[1]) is str
            and _HASH.fullmatch(item[1]) is not None)
        result[table] = [item[0], item[1]]
    return result


def _scope(scope, administrator, expected_database):
    fields = {"database_name", "administrator", "backend_pid", "isolation", "read_only", "schemas", "snapshot",
        "virtual_xids", "database_oid", "statement_ms", "lock_ms", "encoding", "timezone"}
    _require(type(scope) is dict and all(type(key) is str for key in scope) and set(scope) == fields
        and scope["administrator"] == administrator and scope["database_name"] == expected_database
        and scope["isolation"] == "repeatable read" and scope["read_only"] == "on"
        and scope["schemas"] == ["pg_catalog", "public"] and scope["encoding"] == "UTF8"
        and type(scope["backend_pid"]) is int and 0 < scope["backend_pid"] < 2**32
        and type(scope["database_oid"]) is int and 0 < scope["database_oid"] < 2**32
        and type(scope["statement_ms"]) is type(scope["lock_ms"]) is int
        and 1 <= scope["statement_ms"] <= 2000 and 1 <= scope["lock_ms"] <= min(1000, scope["statement_ms"])
        and type(scope["snapshot"]) is str and bool(scope["snapshot"])
        and type(scope["timezone"]) is str and bool(scope["timezone"])
        and type(scope["virtual_xids"]) is list and len(scope["virtual_xids"]) == 1
        and type(scope["virtual_xids"][0]) is str and bool(scope["virtual_xids"][0]))


async def _fetch(connection, deadline, query):
    _check(deadline)
    rows = await connection.fetch(query)
    _check(deadline)
    _require(type(rows) is list)
    return rows


async def _capture(connection, collector, administrator, expected_database, deadline, baseline):
    _check(deadline)
    _require(connection.is_in_transaction() is True)
    before = await collector._scope(connection, administrator, expected_database)
    _check(deadline)
    _scope(before, administrator, expected_database)
    before = deepcopy(before)
    local = await collector.storage_protections(connection, _ROLES, administrator=administrator, expected_database=expected_database)
    _check(deadline)
    shared = await collector.shared_scope(connection, _ROLES, administrator=administrator, expected_database=expected_database)
    _check(deadline)
    supplement = await capture_scanner_installation_supplement(connection, administrator=administrator,
        expected_database=expected_database, deadline=deadline)
    _check(deadline)
    validate_scanner_installation_evidence(local, shared, supplement, database_name=expected_database,
        database_oid=before["database_oid"], administrator=administrator)
    _check(deadline)
    head = [dict(row) for row in await _fetch(connection, deadline, _HEAD_SQL)]
    _require(head == [{"version_num": "0031"}])
    names = [dict(row) for row in await _fetch(connection, deadline, _TABLES_SQL)]
    _require(all(set(row) == {"relname"} and type(row["relname"]) is str
        and _NAME.fullmatch(row["relname"]) is not None for row in names))
    table_names = [row["relname"] for row in names]
    _require(len(table_names) == 102 and len(set(table_names)) == 102
        and set(table_names) == set(baseline) | set(_SCANNER_TABLES))
    current = {}
    for table in sorted(baseline):
        # Identifier comes only from the strict fixed-alphabet observed/baseline
        # intersection; the query is read-only on the supplied owned connection.
        rows = await _fetch(connection, deadline,
            'SELECT to_jsonb(t)::text AS body FROM public."' + table + '" t ORDER BY 1')
        _require(len(rows) == baseline[table][0])
        digest = hashlib.sha256()
        for row in rows:
            item = dict(row)
            _require(set(item) == {"body"} and type(item["body"]) is str)
            encoded = item["body"].encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        current[table] = [len(rows), digest.hexdigest()]
    _require(current == baseline)
    empty = {}
    for table in _SCANNER_TABLES:
        _check(deadline)
        count = await connection.fetchval('SELECT count(*) FROM public."' + table + '"')
        _check(deadline)
        _require(type(count) is int and count == 0)
        empty[table] = count
    after = await collector._scope(connection, administrator, expected_database)
    _check(deadline)
    _scope(after, administrator, expected_database)
    _require(after == before and connection.is_in_transaction() is True)
    digests = {"local_sha256": _digest(local), "shared_sha256": _digest(shared),
        "supplement_sha256": _digest(supplement), "old_fingerprints_sha256": _digest(current)}
    _check(deadline)
    return {"local": local, "shared": shared, "supplement": supplement, "digests": digests,
        "proof": {"qualified": False, "same_read_only_scope": True, "actual_head": "0031",
            "database_oid": before["database_oid"], "old_fingerprints": current,
            "new_table_counts": empty, "transaction_commit_ack": False, "normal_close_ack": False}}


async def capture_validated_catalogue(connection, collector, *, administrator, expected_database, deadline, old_fingerprints):
    """Observe bounded metadata and immutable old-table hashes on one RO/RR snapshot.

    ``old_fingerprints`` is the caller's independently owned pre-install mapping
    of exactly 97 table names to (count, SHA256). This function does not qualify
    a COMMIT or normal close and cannot authorize migration or scanner startup.
    """
    try:
        _check(deadline)
        _require(type(administrator) is str and _NAME.fullmatch(administrator) is not None
            and type(expected_database) is str and _NAME.fullmatch(expected_database) is not None
            and all(callable(getattr(collector, name, None)) for name in ("_scope", "storage_protections", "shared_scope")))
        baseline = _baseline(old_fingerprints)
        return await _capture(connection, collector, administrator, expected_database, deadline, baseline)
    except CatalogueObservationError:
        raise
    except Exception:
        raise CatalogueObservationError() from None
