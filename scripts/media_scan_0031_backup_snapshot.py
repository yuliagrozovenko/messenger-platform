"""Verify a caller-owned 0031 backup or restore snapshot.

The caller owns database and role markers, quiescence, the original deadline,
transport settlement, the RR/RO transaction and archive authentication. Keep
that transaction open through any snapshot export and dump. A supplied reader
must preserve these guarantees through fetch, cursor and Inbox savepoint work.
Only aggregate evidence and the supplementary catalogue observations return.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import json
import math
import re

import media_scan_0031_capture as collector
from media_scan_0031_full_source import FullSourceValidationError, verify_media_scan_full_source_0031
from messenger_platform_api._media_scan_0031.catalog_policy import (
    ScannerCatalogPolicyError,
    validate_scanner_installation_evidence,
    validate_scanner_restored_evidence,
)
from messenger_platform_api._media_scan_0031.capture_supplement import (
    ScannerSupplementCaptureError,
    capture_scanner_installation_supplement,
)


__all__ = ["BackupSnapshot0031Error", "verify_backup_snapshot_0031"]

_ROLES = ("messenger_runtime", "messenger_identity", "messenger_billing_fake", "messenger_billing_ingress")
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_SHA256 = re.compile(r"[a-f0-9]{64}\Z", re.ASCII)
_PROFILES = {
    "installation": validate_scanner_installation_evidence,
    "restored": validate_scanner_restored_evidence,
}
_CATALOGUE_GROUPS = {
    "local": collector.CATALOGUE_GROUPS,
    "shared": collector.SHARED_GROUPS,
    "supplement": frozenset(("index_states", "scanner_dependencies", "setting_safety")),
}
_COUNT_LINKS = {
    "objects_checked": "media_uploads",
    "process_owners_checked": "media_process_owners",
    "receive_bindings_checked": "media_receive_ownership",
    "recovery_domains_checked": "media_process_domain",
    "controls_checked": "media_scan_controls",
    "claims_checked": "media_scan_claims",
    "structural_results_checked": "media_scan_structural_results",
    "antivirus_results_checked": "media_scan_antivirus_results",
    "projections_checked": "media_scan_projections",
}
_SOURCE_COUNTS = {*_COUNT_LINKS, "unsettled_controls", "projection_pending_controls", "scanner_canonical_bytes"}
_EVIDENCE_FIELDS = frozenset(("schema_revision", "profile", "fingerprint_timezone", "database", "table_counts",
    "table_fingerprints", "source", "domain", "catalogue_digests"))
_TABLES_SQL = "SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname='public' ORDER BY tablename"
_DOMAIN_SQL = """SELECT active,database_name,database_oid::bigint AS database_oid,
    public.media_scan_operational() AS operational FROM public.media_process_domain WHERE singleton IS TRUE"""
_INBOX_METER_SQL = "SELECT EXISTS(SELECT 1 FROM public.inbox_resource_usage)"


class BackupSnapshot0031Error(ValueError):
    """Fixed diagnostic for invalid 0031 backup evidence."""


def _require(condition, code):
    if condition is not True:
        raise BackupSnapshot0031Error(code) from None


def _name(value):
    return type(value) is str and _NAME.fullmatch(value) is not None


def _oid(value):
    return type(value) is int and 0 < value < 2**32


def _hash(value):
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _object(value, keys):
    return type(value) is dict and all(type(key) is str for key in value) and set(value) == set(keys)


def _check(deadline):
    if deadline - asyncio.get_running_loop().time() < 2.0:
        raise TimeoutError("media_scan_backup_snapshot_timeout") from None


async def _read(limit, operation, *args, **kwargs):
    _check(limit)
    value = await operation(*args, **kwargs)
    _check(limit)
    return value


async def _scope(connection, deadline, administrator, database, oid):
    scope = await _read(deadline, collector._scope, connection, administrator, database)
    _require(scope["database_oid"] == oid and scope["isolation"] == "repeatable read"
        and 1 <= scope["statement_ms"] <= 2000 and 1 <= scope["lock_ms"] <= min(1000, scope["statement_ms"])
        and connection.is_in_transaction() is True, "media_scan_backup_snapshot_scope")
    return {key: tuple(value) if type(value) is list else value for key, value in scope.items()}


def _encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _group_digests(groups):
    # Match the catalogue policy's ordering of top-level row lists.
    return {key: hashlib.sha256(_encoded(sorted(value, key=_encoded) if type(value) is list else value)).hexdigest()
        for key, value in groups.items()}


async def _table_evidence(connection, deadline):
    rows = await _read(deadline, connection.fetch, _TABLES_SQL)
    names = [row["tablename"] for row in rows]
    _require(len(names) == 103 and all(_name(name) for name in names) and len(set(names)) == 103
        and {"alembic_version", *collector.TABLES} <= set(names), "media_scan_backup_table_inventory")
    counts, fingerprints = {}, {}
    for name in names:
        # Only a validated identifier from the observed inventory enters SQL.
        # The length framing and database text ordering match backup.fingerprints.
        statement = 'SELECT to_jsonb(t)::text AS body FROM public."' + name + '" t ORDER BY to_jsonb(t)::text'
        rows = await _read(deadline, connection.fetch, statement)
        digest = hashlib.sha256()
        for row in rows:
            body = row["body"]
            _require(type(body) is str, "media_scan_backup_table_fingerprint")
            encoded = body.encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
        counts[name], fingerprints[name] = len(rows), digest.hexdigest()
        _check(deadline)
    return counts, fingerprints


def _domain_binding(domain):
    return domain["active"], domain["database_name"], domain["database_oid"]


def _valid_domain(domain, database):
    if not (_object(domain, ("active", "database_name", "database_oid", "operational"))
            and type(domain["active"]) is type(domain["operational"]) is bool):
        return False
    active, name, oid = _domain_binding(domain)
    if not active:
        return name is None and oid is None and domain["operational"] is False
    return (type(name) is str and 1 <= len(name.encode("utf-8")) <= 63 and "\0" not in name and _oid(oid)
        and domain["operational"] is (name == database["name"] and oid == database["oid"]))


def _validate_evidence(evidence):
    code = "media_scan_backup_evidence_shape"
    _require(_object(evidence, _EVIDENCE_FIELDS) and type(evidence["schema_revision"]) is str
        and evidence["schema_revision"] == "0031" and type(evidence["profile"]) is str
        and evidence["profile"] in _PROFILES and type(evidence["fingerprint_timezone"]) is str
        and 1 <= len(evidence["fingerprint_timezone"]) <= 128, code)
    database, domain = evidence["database"], evidence["domain"]
    _require(_object(database, ("name", "oid")) and _name(database["name"]) and _oid(database["oid"])
        and _valid_domain(domain, database), code)
    counts, fingerprints = evidence["table_counts"], evidence["table_fingerprints"]
    _require(type(counts) is dict and len(counts) == 103 and all(_name(name) for name in counts)
        and {"alembic_version", *collector.TABLES} <= set(counts)
        and all(type(count) is int and 0 <= count < 2**63 for count in counts.values())
        and counts["alembic_version"] == counts["media_process_domain"] == 1
        and _object(fingerprints, counts) and all(_hash(value) for value in fingerprints.values()), code)
    source = evidence["source"]
    _require(_object(source, {*_SOURCE_COUNTS, "schema_head", "canonical_policy"})
        and type(source["schema_head"]) is str and source["schema_head"] == "0031"
        and type(source["canonical_policy"]) is int and source["canonical_policy"] == 1
        and all(type(source[key]) is int and 0 <= source[key] < 2**63 for key in _SOURCE_COUNTS)
        and all(source[key] == counts[table] for key, table in _COUNT_LINKS.items()), code)
    digests = evidence["catalogue_digests"]
    _require(_object(digests, _CATALOGUE_GROUPS) and all(_object(digests[family], keys)
        and all(_hash(value) for value in digests[family].values()) for family, keys in _CATALOGUE_GROUPS.items()), code)


async def verify_backup_snapshot_0031(connection, *, administrator, expected_database, expected_database_oid,
        expected_role_oid, deadline, reconstruct_inbox, profile, saved=None, require_nonempty=False,
        require_ownership_nonempty=False):
    """Return manifest ``evidence`` and a separate cleanup ``supplement``.

    Choose the exact catalogue profile for this database independently of
    ``saved``. An authenticated saved evidence mapping requests row and domain
    preservation in a distinct restored database with scanner operation fenced.
    Supply the head-neutral ``verify_collaboration_resource_meter`` callback.
    The nonempty flags apply to scanner/media evidence and ownership separately.
    """
    try:
        _require(__debug__ and type(administrator) is str and administrator == "postgres"
            and _name(expected_database) and _oid(expected_database_oid) and _oid(expected_role_oid)
            and type(deadline) in (int, float) and math.isfinite(deadline) and callable(reconstruct_inbox)
            and type(profile) is str and profile in _PROFILES and type(require_nonempty) is bool
            and type(require_ownership_nonempty) is bool, "media_scan_backup_snapshot_arguments")
        if saved is not None:
            _validate_evidence(saved)
            saved = deepcopy(saved)
            _require(saved["database"]["name"] != expected_database, "media_scan_backup_restore_database")

        async def scope():
            return await _scope(connection, deadline, administrator, expected_database, expected_database_oid)

        async def inbox(reader):
            has_meter = await _read(deadline, reader.fetchval, _INBOX_METER_SQL)
            _require(type(has_meter) is bool, "media_scan_backup_inbox_meter")
            # The full source auditor also rejects a missing Inbox meter when
            # any of the legacy Inbox source rows require it.
            if has_meter:
                return await _read(deadline, reconstruct_inbox, reader)
            return None

        original = await scope()
        if saved is not None:
            _require(original["timezone"] == saved["fingerprint_timezone"], "media_scan_backup_restore_timezone")
        settings = {"administrator": administrator, "expected_database": expected_database}
        local = await _read(deadline, collector.storage_protections, connection, _ROLES, **settings)
        shared = await _read(deadline, collector.shared_scope, connection, _ROLES, **settings)
        supplement = await _read(deadline, capture_scanner_installation_supplement,
            connection, deadline=deadline, **settings)
        _PROFILES[profile](local, shared, supplement, database_name=expected_database,
            database_oid=expected_database_oid, administrator=administrator)
        _require(all(row["role_oid"] == expected_role_oid for row in supplement["scanner_dependencies"]),
            "media_scan_backup_role_identity")
        _require(await scope() == original, "media_scan_backup_snapshot_changed")

        source = await _read(deadline, verify_media_scan_full_source_0031, connection, inbox,
            require_nonempty=require_nonempty, require_ownership_nonempty=require_ownership_nonempty)
        _require(await scope() == original, "media_scan_backup_snapshot_changed")
        domain_rows = await _read(deadline, connection.fetch, _DOMAIN_SQL)
        _require(len(domain_rows) == 1, "media_scan_backup_domain")
        counts, fingerprints = await _table_evidence(connection, deadline)
        evidence = {"schema_revision": "0031", "profile": profile, "fingerprint_timezone": original["timezone"],
            "database": {"name": expected_database, "oid": expected_database_oid}, "table_counts": counts,
            "table_fingerprints": fingerprints, "source": source, "domain": dict(domain_rows[0]),
            "catalogue_digests": {name: _group_digests(groups)
                for name, groups in (("local", local), ("shared", shared), ("supplement", supplement))}}
        _validate_evidence(evidence)
        if saved is not None:
            _require(all(evidence[key] == saved[key] for key in ("table_counts", "table_fingerprints", "source"))
                and _domain_binding(evidence["domain"]) == _domain_binding(saved["domain"])
                and evidence["domain"]["operational"] is False, "media_scan_backup_restore_preservation")
        await _read(deadline, collector._head, connection)
        _require(await scope() == original, "media_scan_backup_snapshot_changed")
        return {"evidence": evidence, "supplement": supplement}
    except BackupSnapshot0031Error:
        raise
    except TimeoutError:
        raise TimeoutError("media_scan_backup_snapshot_timeout") from None
    except (collector.CatalogCaptureError, ScannerCatalogPolicyError, ScannerSupplementCaptureError):
        raise BackupSnapshot0031Error("media_scan_backup_catalogue_invalid") from None
    except FullSourceValidationError:
        raise BackupSnapshot0031Error("media_scan_backup_source_invalid") from None
    except Exception:
        raise BackupSnapshot0031Error("media_scan_backup_snapshot_unavailable") from None
