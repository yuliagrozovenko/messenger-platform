"""Compose full source reconstruction on one caller-owned 0031 snapshot.

The caller binds the database and administrator, checks the full catalogue in
this snapshot, and supplies the trusted head-neutral Inbox reconstructor from
backup_restore_check. Its cursor and nested savepoint use the supplied
connection. Deadline-bound callers retain settlement state for both operations
through that transport. The caller owns the outer transaction throughout.

Scanner material uses the existing prepaid escrow. Legacy retained/reserved
dimensions continue to measure M and 65536-M respectively. Only aggregate
evidence is returned. Operational recovery and restore readiness are separate.
"""
from __future__ import annotations

import media_process_0030_source as process
import media_scan_0031_source as scanner
import media_storage_0029_check as legacy


__all__ = ["FullSourceValidationError", "verify_media_scan_full_source_0031"]

_FULL_VISIBILITY = """SELECT rolsuper OR rolbypassrls FROM pg_catalog.pg_roles WHERE rolname=current_user"""
_SLOTS = """SELECT tenant_id::text,account_id::text,conversation_id::text,upload_id::text,slot,envelope,canonical_bytes
    FROM public.media_metadata_slots WHERE upload_id=$1::uuid ORDER BY slot LIMIT 33"""
_SCANNER_COUNTS = frozenset(("controls_checked", "claims_checked", "structural_results_checked",
    "antivirus_results_checked", "projections_checked", "unsettled_controls", "projection_pending_controls",
    "scanner_canonical_bytes"))


class FullSourceValidationError(ValueError):
    """Fixed diagnostic for invalid full-source evidence."""


def _require(condition, code):
    if condition is not True:
        raise FullSourceValidationError(code) from None


async def _snapshot(connection):
    # Includes the physical 0031 head, RR/RO settings, effective search order,
    # database/backend, actor/login, PostgreSQL snapshot and own virtual XID.
    try:
        witness = await scanner._snapshot(connection)
    except scanner.SourceValidationError:
        raise FullSourceValidationError("media_scan_full_source_snapshot_invalid") from None
    _, _, _, _, isolation, _, _ = witness
    _require(isolation == "repeatable read", "media_scan_full_source_snapshot_invalid")
    return witness


async def _same_snapshot(connection, original):
    _require(await _snapshot(connection) == original, "media_scan_full_source_snapshot_changed")


async def _verify_objects(connection):
    count, previous = 0, None
    while True:
        tenant, upload = previous if previous is not None else (None, None)
        rows = await connection.fetch(legacy._SOURCE_PAGE, tenant, upload)
        _require(len(rows) <= 100, "media_scan_full_source_object_page")
        if not rows:
            return count
        for row in rows:
            cursor = process._cursor(row)
            _require(previous is None or cursor > previous, "media_scan_full_source_object_page")
            slots = [dict(slot) for slot in await connection.fetch(_SLOTS, cursor[1])]
            legacy._verify_object(row, slots)
            previous, count = cursor, count + 1


async def verify_media_scan_full_source_0031(connection, reconstruct_inbox, *, require_nonempty=False,
        require_ownership_nonempty=False):
    """Audit complete Inbox, legacy media, ownership and scanner row evidence.

    Use backup_restore_check.verify_collaboration_resource_meter as
    ``reconstruct_inbox``. It must return None and preserve the original
    REPEATABLE READ READ ONLY transaction. The auditor requires full RLS visibility.
    The Inbox reconstructor expects at least one resource meter row.
    ``require_nonempty`` requires legacy objects and evidence in all five
    scanner tables. ``require_ownership_nonempty`` additionally requires
    retained process owners and receive bindings.
    """
    try:
        # The existing independent Inbox reconstructor uses Python assertions.
        _require(__debug__, "media_scan_full_source_checks_disabled")
        _require(callable(reconstruct_inbox) and type(require_nonempty) is bool
            and type(require_ownership_nonempty) is bool, "media_scan_full_source_arguments")
        original = await _snapshot(connection)
        _require(await connection.fetchval(_FULL_VISIBILITY) is True, "media_scan_full_source_visibility")
        try:
            reconstructed = await reconstruct_inbox(connection)
        except TimeoutError:
            raise
        except Exception:
            raise FullSourceValidationError("media_scan_full_source_inbox_invalid") from None
        _require(reconstructed is None, "media_scan_full_source_inbox_result")
        await _same_snapshot(connection, original)

        owners, bindings = await process._verify_ownership(connection)
        objects = await _verify_objects(connection)
        await legacy._verify_aggregates(connection)
        await process._verify_inbox_bindings(connection)
        _require(not require_nonempty or objects > 0, "media_scan_full_source_objects_required")
        _require(not require_ownership_nonempty or (owners > 0 and bindings > 0),
            "media_scan_full_source_ownership_required")
        await _same_snapshot(connection, original)

        scanned = await scanner.verify_media_scan_source_0031(connection, require_nonempty=require_nonempty)
        _require(type(scanned) is dict and set(scanned) == {*_SCANNER_COUNTS, "schema_head", "canonical_policy"}
            and type(scanned["schema_head"]) is str and scanned["schema_head"] == "0031"
            and type(scanned["canonical_policy"]) is int and scanned["canonical_policy"] == 1
            and all(type(scanned[field]) is int and scanned[field] >= 0 for field in _SCANNER_COUNTS)
            and scanned["controls_checked"] <= objects, "media_scan_full_source_scanner_result")
        await _same_snapshot(connection, original)
        return {**scanned, "objects_checked": objects, "process_owners_checked": owners,
            "receive_bindings_checked": bindings, "recovery_domains_checked": 1}
    except FullSourceValidationError:
        raise
    except TimeoutError:
        raise TimeoutError("media_scan_full_source_timeout") from None
    except (process.SourceValidationError, legacy.StorageValidationError):
        raise FullSourceValidationError("media_scan_full_source_legacy_invalid") from None
    except scanner.SourceValidationError:
        raise FullSourceValidationError("media_scan_full_source_scanner_invalid") from None
    except Exception:
        raise FullSourceValidationError("media_scan_full_source_unavailable") from None
