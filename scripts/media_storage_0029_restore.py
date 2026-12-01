"""Version-specific Inbox purge evidence on an owned0029 restore clone.

This is a source-only integration candidate. The controller owns target/marker
authorization, full row/catalog fingerprints and removal of its fresh clone.
Unlike the unchanged0028 helper, these probes allow charged media dimensions.
Full Inbox reconstruction and the independent0029 audit run in separate caller-
owned READ ONLY stable snapshots before and after the rollback-only write phase.
No environment, files, keys, database connection or migration is opened here.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from uuid import uuid4

from inbox_storage_check import reject_storage_probe
from storage_schema_dispatch import select_storage_checker


__all__ = ["StorageRestore0029Error", "verify_storage_snapshot_0029", "verify_storage_purge_rollback_probe_0029"]

_MEDIA_COLUMNS = ("media_payload_reserved_bytes", "media_payload_retained_bytes",
    "media_metadata_reserved_bytes", "media_metadata_retained_bytes")


class StorageRestore0029Error(ValueError):
    """Fixed diagnostics contain no source row, receipt or connection details."""


def _require(condition, code):
    if not condition:
        raise StorageRestore0029Error(code)


async def verify_storage_snapshot_0029(connection, reconstruct_source, *, manifest_revision, require_nonempty=True):
    """Audit an exact0029 head in the existing READ ONLY RR/serializable snapshot.

    ``reconstruct_source`` is the existing complete Python Inbox byte/count audit.
    This does not begin/end the caller's snapshot or normalize catalogue evidence.
    Restore callers must supply their saved manifest revision explicitly.
    """
    _require(__debug__, "media_restore_checks_disabled")
    _require(type(manifest_revision) is str and manifest_revision == "0029", "media_restore_schema_revision")
    _require(connection.is_in_transaction(), "media_restore_snapshot_required")
    _require(await connection.fetchval("SHOW transaction_isolation") in {"repeatable read", "serializable"}
        and await connection.fetchval("SHOW transaction_read_only") == "on", "media_restore_snapshot_required")
    heads = await connection.fetch("SELECT version_num FROM public.alembic_version ORDER BY version_num")
    _require(len(heads) == 1, "media_restore_schema_revision")
    selected = select_storage_checker(heads[0]["version_num"], manifest_revision=manifest_revision)
    _require(selected.schema_revision == "0029", "media_restore_schema_revision")
    await reconstruct_source(connection)
    return await selected.verify_source(connection, require_nonempty=require_nonempty)


async def _media_dimensions(connection, tenant):
    row = await connection.fetchrow("""SELECT media_payload_reserved_bytes,media_payload_retained_bytes,
        media_metadata_reserved_bytes,media_metadata_retained_bytes
        FROM public.media_resource_usage WHERE tenant_id=$1""", tenant)
    _require(row is not None, "media_restore_target_meter")
    return tuple(row[column] for column in _MEDIA_COLUMNS)


async def _verify_target_meter(connection, tenant, media_dimensions, reconstruct_source):
    # Only the temporary Inbox source changes in this write transaction. Media's
    # four dimensions must remain the captured nonzero-or-zero values, not zero.
    _require(await connection.fetchval("""SELECT EXISTS(SELECT 1 FROM public.inbox_resource_usage i
        JOIN public.media_resource_usage s USING(tenant_id) WHERE i.tenant_id=$1
        AND ROW(i.retained_content_bytes,i.notes,i.revisions,i.mentions,i.markers,i.labels,i.saved_replies,i.changes)
            IS NOT DISTINCT FROM ROW(s.inbox_measured_bytes,s.inbox_measured_notes,s.inbox_measured_revisions,
                s.inbox_measured_mentions,s.inbox_measured_markers,s.inbox_measured_labels,
                s.inbox_measured_saved_replies,s.inbox_measured_changes) AND s.policy_version=1)""", tenant) is True,
        "media_restore_inbox_shadow")
    _require(await _media_dimensions(connection, tenant) == media_dimensions, "media_restore_media_unchanged")
    await reconstruct_source(connection)


async def _verify_paid_receipt(connection, revision, note_id, receipt_id, sequence, canonical_bytes):
    # Independent transient evidence: the exact paid receipt, source birth and
    # server top-level xid agree. No receipt body is returned to the controller.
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
        revision["actor_session_id"], canonical_bytes) is True, "media_restore_paid_receipt")


async def verify_storage_purge_rollback_probe_0029(admin, runtime_role, revision, reconstruct_source):
    """Preserve the old paid-admission/first-purge/repeat-purge proof on0029.

    Call only outside any transaction, after the controller's ordinary Inbox
    immutability and runtime-purge-denial probes have rolled back. The controller
    must compare all saved row and catalogue fingerprints after this function.
    It never calls the old zero-media audit. The original0028 helper is untouched.
    """
    _require(__debug__, "media_restore_checks_disabled")
    _require(not admin.is_in_transaction(), "media_restore_probe_requires_idle_connection")
    _require(type(runtime_role) is str and re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", runtime_role) is not None,
        "media_restore_runtime_role")
    _require(runtime_role not in {"messenger_media_storage_owner", "messenger_media_maintenance",
        "messenger_inbox_maintenance"}, "media_restore_runtime_role")
    async with admin.transaction(isolation="repeatable_read", readonly=True):
        await verify_storage_snapshot_0029(admin, reconstruct_source, manifest_revision="0029")
    transaction = admin.transaction()
    await transaction.start()
    try:
        tenant = revision["tenant_id"]
        media_dimensions = await _media_dimensions(admin, tenant)
        # This increase is rollback-only administrator work on the owned clone.
        await admin.execute("UPDATE public.billing_subscriptions SET storage_bytes_limit=9223372036854775807 WHERE tenant_id=$1", tenant)
        await admin.execute('SET LOCAL ROLE "'+runtime_role+'"')
        await admin.execute("SELECT set_config('app.tenant_id',$1,true)", str(tenant))
        await admin.execute("SELECT id FROM public.messenger_accounts WHERE tenant_id=$1 AND id=$2 FOR NO KEY UPDATE",
            tenant, revision["account_id"])
        await admin.execute("SELECT id FROM public.conversations WHERE tenant_id=$1 AND id=$2 FOR UPDATE",
            tenant, revision["conversation_id"])
        generation = await admin.fetchval("SELECT access_generation FROM public.memberships WHERE tenant_id=$1 AND id=$2 FOR SHARE",
            tenant, revision["actor_membership_id"])
        await admin.fetchrow("SELECT * FROM public.inbox_storage_prepare($1)", tenant)
        await reject_storage_probe(admin, "UPDATE public.inbox_resource_usage SET notes=notes+1 WHERE tenant_id=$1", tenant, state="42501")
        await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_prepare($1)", uuid4(), state="42501")
        await reject_storage_probe(admin, "SELECT * FROM public.inbox_storage_charge($1,0,0,0,0,0,1)", tenant)
        selected = select_storage_checker("0029", manifest_revision="0029")
        for table in selected.protected_tables:
            await reject_storage_probe(admin, 'SELECT count(*) FROM public."'+table+'"', state="42501")
        note_id, revision_id, receipt_id = uuid4(), uuid4(), uuid4()
        payload = "Synthetic retained storage restore probe заметка"
        content_bytes = len(payload.encode("utf-8"))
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
            hashlib.sha256(payload.encode("utf-8")).hexdigest(), datetime(1970, 1, 1, tzinfo=timezone.utc),
            datetime(1970, 2, 1, tzinfo=timezone.utc))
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
        await _verify_target_meter(admin, tenant, media_dimensions, reconstruct_source)
        await admin.execute("SET CONSTRAINTS ALL DEFERRED")
        await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
        result = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
        await admin.execute("RESET ROLE")
        await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
        _require(result["purged_revisions"] >= 1 and result["released_bytes"] >= content_bytes, "media_restore_first_purge")
        retained = await admin.fetchrow("""SELECT body,body_purged_at,original_content_bytes,content_hash
            FROM public.inbox_note_revisions WHERE id=$1""", revision_id)
        _require(retained is not None and retained["body"] is None and retained["body_purged_at"] is not None
            and retained["original_content_bytes"] == content_bytes
            and retained["content_hash"] == hashlib.sha256(payload.encode("utf-8")).hexdigest(), "media_restore_purge_payload")
        after = await admin.fetchval("SELECT retained_content_bytes FROM public.inbox_resource_usage WHERE tenant_id=$1", tenant)
        _require(before-after == result["released_bytes"], "media_restore_purge_bytes")
        await _verify_paid_receipt(admin, revision, note_id, receipt_id, sequence, metadata_bytes)
        await _verify_target_meter(admin, tenant, media_dimensions, reconstruct_source)
        await admin.execute("SET CONSTRAINTS ALL DEFERRED")
        await admin.execute('SET LOCAL ROLE "messenger_inbox_maintenance"')
        second = await admin.fetchrow("SELECT * FROM public.inbox_purge_expired($1,100)", tenant)
        await admin.execute("RESET ROLE")
        await admin.execute("SET CONSTRAINTS ALL IMMEDIATE")
        _require(await admin.fetchrow("""SELECT body,body_purged_at,original_content_bytes,content_hash
            FROM public.inbox_note_revisions WHERE id=$1""", revision_id) == retained, "media_restore_repeat_payload")
        final = await admin.fetchval("SELECT retained_content_bytes FROM public.inbox_resource_usage WHERE tenant_id=$1", tenant)
        _require(after-final == second["released_bytes"], "media_restore_repeat_bytes")
        await _verify_paid_receipt(admin, revision, note_id, receipt_id, sequence, metadata_bytes)
        await _verify_target_meter(admin, tenant, media_dimensions, reconstruct_source)
    finally:
        await transaction.rollback()
    async with admin.transaction(isolation="repeatable_read", readonly=True):
        await verify_storage_snapshot_0029(admin, reconstruct_source, manifest_revision="0029")
