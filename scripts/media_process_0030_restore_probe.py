"""Rollback-only paid Inbox admission and physical purge on an owned0030 clone.

The caller authorizes its marked, exclusively owned restored clone and supplies
an idle administrator connection. It remains responsible for all saved row and
catalogue fingerprints and removing the clone, including on failure. This module
opens no connection, environment, file, key, migration or native process. It
never changes a recovery domain, owner, binding, lease or death attestation.

The qualified0030 read-only helper runs directly before and after the temporary
write transaction, with both nonempty gates enabled and the complete head-free
Inbox callback. The immutable0029 public wrapper/dispatcher and its zero-media
audit are never used. Only fixed diagnostics escape; no rows, identities,
verifiers or private fingerprints are returned. Success does not grant readiness.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import re
from uuid import UUID, uuid4

from inbox_storage_check import reject_storage_probe
import media_process_0030_check as catalogue
from media_process_0030_restore import verify_storage_snapshot_0030


__all__ = ["StorageRestoreProbe0030Error", "verify_storage_purge_rollback_probe_0030"]

_REVISION_FIELDS = ("tenant_id", "account_id", "conversation_id", "actor_user_id",
    "actor_membership_id", "actor_session_id")
_MEDIA_COLUMNS = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")
_PROCESS_KEYS = (("media_process_domain", "singleton"), ("media_process_owners", "owner_id"),
    ("media_receive_ownership", "upload_id"))
_TRANSACTION_IDENTITY = """SELECT pg_catalog.pg_backend_pid() AS backend_pid,
    current_user::text AS administrator,l.virtualtransaction::text AS virtual_transaction
    FROM pg_catalog.pg_locks l WHERE l.pid=pg_catalog.pg_backend_pid()
    AND l.locktype='virtualxid' AND l.mode='ExclusiveLock' AND l.granted
    AND l.virtualxid=l.virtualtransaction"""


class StorageRestoreProbe0030Error(ValueError):
    """Fixed private diagnostics, never a driver or callback exception message."""


def _require(condition, code):
    if condition is not True:
        raise StorageRestoreProbe0030Error(code)


def _arguments(admin, runtime_role, revision, reconstruct_source, manifest_revision, administrator,
        restricted_roles, normalize_check, maintenance_login, timeout_seconds):
    _require(__debug__, "media_process_probe_checks_disabled")
    _require(type(manifest_revision) is str and manifest_revision == "0030", "media_process_probe_schema_revision")
    _require(type(timeout_seconds) in (int, float) and 0 < timeout_seconds <= 60
        and math.isfinite(timeout_seconds), "media_process_probe_budget_invalid")
    _require(type(maintenance_login) is bool and callable(reconstruct_source) and callable(normalize_check),
        "media_process_probe_arguments_invalid")
    _require(type(restricted_roles) in (tuple, list) and len(restricted_roles) == 4
        and all(type(role) is str and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", role) for role in restricted_roles),
        "media_process_probe_arguments_invalid")
    roles = tuple(restricted_roles)
    _require(type(runtime_role) is str and runtime_role == roles[0] == "messenger_runtime",
        "media_process_probe_runtime_role")
    _require(type(administrator) is str and administrator != "" and "\0" not in administrator,
        "media_process_probe_arguments_invalid")
    try:
        target = {field: revision[field] for field in _REVISION_FIELDS}
    except Exception:
        raise StorageRestoreProbe0030Error("media_process_probe_revision_invalid") from None
    _require(all(isinstance(value, UUID) and value.int > 0 for value in target.values()),
        "media_process_probe_revision_invalid")
    _require(admin.is_in_transaction() is False, "media_process_probe_requires_idle_connection")
    _require(catalogue.PINS_APPROVED is True, "media_process_catalog_pins_not_approved")
    return target, roles


async def _limits(connection):
    await connection.execute("SET LOCAL statement_timeout='5s'")
    await connection.execute("SET LOCAL lock_timeout='1s'")
    # Canonical timestamp text in the private, server-computed fingerprints.
    await connection.execute("SET LOCAL TIME ZONE 'UTC'")


async def _private_state(connection):
    # No ownership row/verifier crosses the SQL boundary. Fixed-width SHA256
    # leaves are ordered by each table's actual primary key before hashing.
    state = []
    projection = "tenant_id," + ",".join(_MEDIA_COLUMNS)
    totals = ",".join("coalesce(sum(" + column + "),0)::text AS " + column for column in _MEDIA_COLUMNS)
    media = await connection.fetchrow("SELECT count(*) AS rows," + totals + ","
        "encode(sha256(convert_to(coalesce(string_agg(encode(sha256(convert_to(to_jsonb(item)::text,'UTF8')),"
        "'hex'),'' ORDER BY tenant_id),''),'UTF8')),'hex') AS digest FROM (SELECT " + projection +
        " FROM public.media_resource_usage) item")
    _require(media is not None and type(media["rows"]) is int and media["rows"] > 0
        and type(media["digest"]) is str and re.fullmatch(r"[0-9a-f]{64}", media["digest"]) is not None
        and all(type(media[column]) is str and re.fullmatch(r"[0-9]+", media[column]) for column in _MEDIA_COLUMNS),
        "media_process_probe_media_state")
    state.append((media["rows"], media["digest"], *(media[column] for column in _MEDIA_COLUMNS)))
    for table, key in _PROCESS_KEYS:
        row = await connection.fetchrow("SELECT count(*) AS rows,"
            "encode(sha256(convert_to(coalesce(string_agg(encode(sha256(convert_to(to_jsonb(item)::text,'UTF8')),"
            "'hex'),'' ORDER BY " + key + "),''),'UTF8')),'hex') AS digest FROM public." + table + " item")
        _require(row is not None and type(row["rows"]) is int and row["rows"] > 0
            and type(row["digest"]) is str and re.fullmatch(r"[0-9a-f]{64}", row["digest"]) is not None,
            "media_process_probe_ownership_state")
        state.append((row["rows"], row["digest"]))
    return tuple(state)


async def _unchanged(connection, baseline):
    _require(await _private_state(connection) == baseline, "media_process_probe_protected_state_changed")


async def _rollback_transaction(connection, transaction, started):
    # This single cleanup budget cannot run or retry any qualification step.
    # In particular, it does not extend the original pre/write/post proof timer.
    async with asyncio.timeout(5):
        if started:
            await transaction.rollback()
        elif connection.is_in_transaction():
            # start() can be interrupted after BEGIN reached the server. The
            # caller's originally idle connection has no older transaction.
            await connection.execute("ROLLBACK")
        _require(connection.is_in_transaction() is False, "media_process_probe_rollback_incomplete")


async def _settle_rollback(connection, transaction, started):
    cleanup = asyncio.create_task(_rollback_transaction(connection, transaction, started))
    cancellation = None
    while True:
        try:
            await asyncio.shield(cleanup)
            break
        except asyncio.CancelledError as error:
            if cleanup.cancelled():
                raise StorageRestoreProbe0030Error("media_process_probe_rollback_failed") from None
            if cancellation is None:
                cancellation = error
        except Exception:
            raise StorageRestoreProbe0030Error("media_process_probe_rollback_failed") from None
    if cancellation is not None:
        raise cancellation


async def _snapshot_state(admin, reconstruct_source, options):
    transaction = admin.transaction(isolation="repeatable_read", readonly=True)
    started = False
    try:
        await transaction.start()
        started = True
        await _limits(admin)
        await verify_storage_snapshot_0030(admin, reconstruct_source, **options)
        return await _private_state(admin)
    finally:
        await _settle_rollback(admin, transaction, started)


async def _write_identity(connection, administrator):
    _require(connection.is_in_transaction() is True
        and await connection.fetchval("SHOW transaction_isolation") == "repeatable read"
        and await connection.fetchval("SHOW transaction_read_only") == "off", "media_process_probe_write_transaction")
    rows = await connection.fetch(_TRANSACTION_IDENTITY)
    _require(len(rows) == 1, "media_process_probe_write_identity")
    row = rows[0]
    _require(type(row["backend_pid"]) is int and row["backend_pid"] > 0
        and row["administrator"] == administrator and type(row["virtual_transaction"]) is str
        and re.fullmatch(r"[0-9]+/[0-9]+", row["virtual_transaction"]) is not None,
        "media_process_probe_write_identity")
    return row["backend_pid"], row["virtual_transaction"], row["administrator"]


async def _verify_meter(connection, tenant, baseline, reconstruct_source, administrator, identity):
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_resource_usage i
        JOIN public.media_resource_usage s USING(tenant_id) WHERE i.tenant_id=$1
        AND ROW(i.retained_content_bytes,i.notes,i.revisions,i.mentions,i.markers,i.labels,i.saved_replies,i.changes)
            IS NOT DISTINCT FROM ROW(s.inbox_measured_bytes,s.inbox_measured_notes,s.inbox_measured_revisions,
                s.inbox_measured_mentions,s.inbox_measured_markers,s.inbox_measured_labels,
                s.inbox_measured_saved_replies,s.inbox_measured_changes) AND s.policy_version=1)""", tenant) is True,
        "media_process_probe_inbox_shadow")
    _require(await _write_identity(connection, administrator) == identity, "media_process_probe_write_changed")
    _require(await reconstruct_source(connection) is None, "media_process_probe_inbox_source_result")
    _require(await _write_identity(connection, administrator) == identity, "media_process_probe_write_changed")
    await _unchanged(connection, baseline)


async def _verify_paid_receipt(connection, revision, note_id, receipt_id, sequence, canonical_bytes):
    # Copied head-free0029 receipt/source-birth evidence. Only a Boolean leaves
    # the join, including its server top-level xid and canonical metadata check.
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_changes c
        JOIN public.inbox_storage_receipt_charges q ON q.receipt_id=c.id
        JOIN public.inbox_storage_births b ON b.tenant_id=c.tenant_id AND b.family='note' AND b.object_id=c.note_id
        WHERE c.id=$1 AND c.tenant_id=$2 AND c.account_id=$3 AND c.conversation_id=$4 AND c.note_id=$5
        AND c.sequence=$6 AND c.object_version=1 AND c.action='note_create' AND c.resource_metadata='{}'::jsonb
        AND c.actor_user_id=$7 AND c.actor_membership_id=$8 AND c.actor_session_id=$9
        AND c.retained_metadata_bytes=$10 AND octet_length(public.inbox_change_metadata_v1(c))=$10
        AND q.charged AND q.tenant_id=c.tenant_id AND q.account_id=c.account_id AND q.receipt_sequence=c.sequence
        AND q.canonical_bytes=$10 AND q.inserted_xid=pg_current_xact_id()::text::numeric
        AND b.account_id=c.account_id AND b.conversation_id=c.conversation_id AND b.note_id=c.note_id
        AND b.born_xid=q.inserted_xid)""", receipt_id, revision["tenant_id"], revision["account_id"],
        revision["conversation_id"], note_id, sequence, revision["actor_user_id"], revision["actor_membership_id"],
        revision["actor_session_id"], canonical_bytes) is True, "media_process_probe_paid_receipt")


async def _write_phase(admin, revision, reconstruct_source, administrator, baseline):
    tenant = revision["tenant_id"]
    identity = await _write_identity(admin, administrator)
    await _unchanged(admin, baseline)
    # Administrator-only headroom and every synthetic write disappear on rollback.
    await admin.execute("UPDATE public.billing_subscriptions SET storage_bytes_limit=9223372036854775807 WHERE tenant_id=$1", tenant)
    await admin.execute('SET LOCAL ROLE "messenger_runtime"')
    await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
    await admin.execute("SELECT id FROM public.messenger_accounts WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE",
        tenant, revision["account_id"])
    await admin.execute("SELECT id FROM public.conversations WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
        tenant, revision["conversation_id"])
    generation = await admin.fetchval("SELECT access_generation FROM public.memberships WHERE tenant_id=$1 AND id=$2 FOR SHARE",
        tenant, revision["actor_membership_id"])
    _require(type(generation) is int and generation > 0, "media_process_probe_actor_missing")
    await admin.fetchrow("SELECT * FROM public.inbox_storage_prepare($1)", tenant)
    await reject_storage_probe(admin, "UPDATE public.inbox_resource_usage SET notes=notes+1 WHERE tenant_id=$1", tenant, state="42501")
    await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_prepare($1)", uuid4(), state="42501")
    await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_charge($1,0,0,0,0,0,1)", tenant)
    await reject_storage_probe(admin, "SELECT * FROM public.inbox_purge_expired($1,100)", tenant, state="42501")
    for table in catalogue.TABLES:
        await reject_storage_probe(admin, 'SELECT count(*) FROM public."' + table + '"', state="42501")
    await admin.execute("RESET ROLE")
    await _unchanged(admin, baseline)
    await admin.execute('SET LOCAL ROLE "messenger_runtime"')
    note_id, revision_id, receipt_id = uuid4(), uuid4(), uuid4()
    payload = "Synthetic retained storage0030 restore probe заметка"
    content_bytes = len(payload.encode("utf-8"))
    content_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    await admin.fetchrow("SELECT * FROM public.inbox_storage_charge($1,$2,1,1)", tenant, content_bytes)
    note_sequence = await admin.fetchval("""UPDATE public.conversations SET next_note_sequence=next_note_sequence+1
        WHERE tenant_id=$1 AND account_id=$2 AND id=$3 RETURNING next_note_sequence""", tenant,
        revision["account_id"], revision["conversation_id"])
    await admin.execute("""INSERT INTO public.inbox_notes(id,tenant_id,account_id,conversation_id,note_sequence,
        author_user_id,author_membership_id,author_membership_generation,synthetic)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,true)""", note_id, tenant, revision["account_id"], revision["conversation_id"],
        note_sequence, revision["actor_user_id"], revision["actor_membership_id"], generation)
    await admin.execute("""INSERT INTO public.inbox_note_revisions(id,tenant_id,account_id,conversation_id,note_id,version,
        action,body,actor_user_id,actor_membership_id,actor_session_id,original_content_bytes,content_hash,
        occurred_at,body_expires_at,synthetic) VALUES($1,$2,$3,$4,$5,1,'create',$6,$7,$8,$9,$10,$11,$12,$13,true)""",
        revision_id, tenant, revision["account_id"], revision["conversation_id"], note_id, payload,
        revision["actor_user_id"], revision["actor_membership_id"], revision["actor_session_id"], content_bytes,
        content_hash, datetime(1970, 1, 1, tzinfo=timezone.utc), datetime(1970, 2, 1, tzinfo=timezone.utc))
    sequence = await admin.fetchval("""UPDATE public.messenger_accounts SET next_inbox_sequence=next_inbox_sequence+1
        WHERE tenant_id=$1 AND id=$2 RETURNING next_inbox_sequence""", tenant, revision["account_id"])
    now = await admin.fetchval("SELECT clock_timestamp()")
    metadata = {"change_id": str(receipt_id), "tenant_id": str(tenant), "account_id": str(revision["account_id"]),
        "sequence": sequence, "command_scope": "storage.restore.note", "idempotency_key": receipt_id.hex,
        "request_hash": "0"*64, "action": "note_create", "object_version": 1,
        **{name: str(revision[name]) for name in ("actor_user_id", "actor_membership_id", "actor_session_id")},
        "conversation_id": str(revision["conversation_id"]), "note_id": str(note_id), "label_id": None,
        "saved_reply_id": None, "response_snapshot": {"id": str(note_id), "version": 1}, "resource_metadata": {}}
    metadata_bytes = len(json.dumps(metadata, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    await admin.execute("""INSERT INTO public.inbox_changes(id,tenant_id,account_id,sequence,command_scope,idempotency_key,
        request_hash,action,object_version,actor_user_id,actor_membership_id,actor_session_id,conversation_id,note_id,
        response_snapshot,resource_metadata,retained_metadata_bytes,occurred_at,idempotency_expires_at,synthetic)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,1,$9,$10,$11,$12,$13,$14::jsonb,'{}'::jsonb,$15,$16,$17,true)""",
        receipt_id, tenant, revision["account_id"], sequence, metadata["command_scope"], metadata["idempotency_key"],
        metadata["request_hash"], metadata["action"], revision["actor_user_id"], revision["actor_membership_id"],
        revision["actor_session_id"], revision["conversation_id"], note_id, json.dumps(metadata["response_snapshot"]),
        metadata_bytes, now, now+timedelta(days=7))
    await admin.fetchrow("SELECT * FROM public.inbox_storage_charge($1,$2,0,0,0,0,0,0,1,$3)", tenant, metadata_bytes, receipt_id)
    await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
    before = await admin.fetchval("SELECT retained_content_bytes FROM public.inbox_resource_usage WHERE tenant_id=$1", tenant)
    await admin.execute("RESET ROLE")
    await _verify_paid_receipt(admin, revision, note_id, receipt_id, sequence, metadata_bytes)
    await _verify_meter(admin, tenant, baseline, reconstruct_source, administrator, identity)
    await admin.execute("SET CONSTRAINTS ALL DEFERRED")
    await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
    result = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
    await admin.execute("RESET ROLE")
    await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
    _require(result is not None and type(result["purged_revisions"]) is int and result["purged_revisions"] >= 1
        and type(result["released_bytes"]) is int and result["released_bytes"] >= content_bytes, "media_process_probe_first_purge")
    retained = await admin.fetchrow("""SELECT body,body_purged_at,original_content_bytes,content_hash
        FROM public.inbox_note_revisions WHERE id=$1""", revision_id)
    _require(retained is not None and retained["body"] is None and retained["body_purged_at"] is not None
        and retained["original_content_bytes"] == content_bytes and retained["content_hash"] == content_hash,
        "media_process_probe_purge_payload")
    after = await admin.fetchval("SELECT retained_content_bytes FROM public.inbox_resource_usage WHERE tenant_id=$1", tenant)
    _require(before-after == result["released_bytes"], "media_process_probe_purge_bytes")
    await _verify_paid_receipt(admin, revision, note_id, receipt_id, sequence, metadata_bytes)
    await _verify_meter(admin, tenant, baseline, reconstruct_source, administrator, identity)
    await admin.execute("SET CONSTRAINTS ALL DEFERRED")
    await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
    second = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
    await admin.execute("RESET ROLE")
    await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
    _require(second is not None and type(second["purged_revisions"]) is int and second["purged_revisions"] == 0
        and type(second["released_bytes"]) is int and second["released_bytes"] == 0, "media_process_probe_repeat_purge")
    _require(await admin.fetchrow("""SELECT body,body_purged_at,original_content_bytes,content_hash
        FROM public.inbox_note_revisions WHERE id=$1""", revision_id) == retained, "media_process_probe_repeat_payload")
    final = await admin.fetchval("SELECT retained_content_bytes FROM public.inbox_resource_usage WHERE tenant_id=$1", tenant)
    _require(after == final, "media_process_probe_repeat_bytes")
    await _verify_paid_receipt(admin, revision, note_id, receipt_id, sequence, metadata_bytes)
    await _verify_meter(admin, tenant, baseline, reconstruct_source, administrator, identity)


async def verify_storage_purge_rollback_probe_0030(admin, runtime_role, revision, reconstruct_source, *,
        manifest_revision, administrator, restricted_roles, normalize_check, maintenance_login=False, timeout_seconds=60):
    """Prove paid fresh-source admission, first purge and repeat zero; roll back.

    ``revision`` supplies only the six scope/actor UUID fields. Both before/after
    read-only audits require actual media, owners and bindings. All four original
    media dimensions and all three process sidecars retain their complete counts
    and hashes at every administrator checkpoint. Historical revoked actors,
    dead owners and elapsed leases remain untouched and valid audit evidence.

    The purge batch is deliberately bounded at100; a clone whose target tenant
    needs further batches fails this proof rather than silently renewing it.
    One original at-most60-second budget spans pre-audit, writes and post-audit.
    Cancellation/timeout propagate after rollback cleanup settles. Its one
    separate at-most5-second cleanup timer can only roll back, including after
    interrupted BEGIN; it never renews/retries proof. No commit or recovery runs.
    """
    try:
        target, roles = _arguments(admin, runtime_role, revision, reconstruct_source, manifest_revision,
            administrator, restricted_roles, normalize_check, maintenance_login, timeout_seconds)
        async with asyncio.timeout(timeout_seconds):
            options = {"manifest_revision": manifest_revision, "administrator": administrator,
                "restricted_roles": roles, "normalize_check": normalize_check, "maintenance_login": maintenance_login,
                "require_nonempty": True, "require_ownership_nonempty": True}
            baseline = await _snapshot_state(admin, reconstruct_source, options)
            transaction = admin.transaction(isolation="repeatable_read")
            started = False
            try:
                await transaction.start()
                started = True
                await _limits(admin)
                await _write_phase(admin, target, reconstruct_source, administrator, baseline)
            finally:
                await _settle_rollback(admin, transaction, started)
            _require(admin.is_in_transaction() is False, "media_process_probe_rollback_incomplete")
            _require(await _snapshot_state(admin, reconstruct_source, options) == baseline,
                "media_process_probe_protected_state_changed")
            _require(admin.is_in_transaction() is False, "media_process_probe_connection_not_idle")
    except StorageRestoreProbe0030Error:
        raise
    except TimeoutError:
        raise
    except Exception:
        raise StorageRestoreProbe0030Error("media_process_probe_unavailable") from None
