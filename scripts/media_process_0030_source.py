"""Independent0030 source arithmetic and historical ownership integrity.

This audit reads the caller's stable READ ONLY snapshot. It never authenticates
an owner, attests death, changes a recovery domain, releases a lease or decides
readiness. A restored active domain's historical database OID/name is valid
structural data; deployment fencing and operational restore are separate gates.

The immutable0029 object reconstruction, sanitized source projection and
aggregate arithmetic are reused explicitly. Those three helpers contain no
head assertion, transaction control or mutation; the0029 public wrappers and
their head guard are never called. Full independent Inbox reconstruction and
the separate0030 catalogue audit remain mandatory caller responsibilities.
"""
from __future__ import annotations

import json
from uuid import UUID

import media_process_0030_catalog as catalog
import media_storage_0029_check as legacy


__all__ = ["SourceValidationError", "verify_media_process_storage_resource_meter",
    "verify_inbox_storage_bindings_0030"]

_NIL = "00000000-0000-0000-0000-000000000000"
_MAX_OWNERS, _MAX_HOST_OWNERS, _MAX_OWNER_RECEIVES = 4096, 256, 8


class SourceValidationError(ValueError):
    """Only fixed diagnostics, never private source values or SQL exceptions."""


def _require(condition, code):
    if condition is not True:
        raise SourceValidationError(code)


async def _require_source_snapshot(connection):
    _require(catalog.PINS_APPROVED is True, "media_process_catalog_pins_not_approved")
    _require(connection.is_in_transaction() is True, "media_process_audit_snapshot_required")
    isolation = await connection.fetchval("SHOW transaction_isolation")
    readonly = await connection.fetchval("SHOW transaction_read_only")
    _require(isolation in {"repeatable read", "serializable"} and readonly == "on",
        "media_process_audit_snapshot_required")
    heads = await connection.fetch("SELECT version_num FROM public.alembic_version")
    _require(len(heads) == 1 and type(heads[0]["version_num"]) is str
        and heads[0]["version_num"] == "0030", "media_process_audit_schema_head")


_DOMAIN_VALID = f"""SELECT count(*)=1 AND coalesce(bool_and(
    singleton IS TRUE AND created_at IS NOT NULL AND isfinite(created_at)
    AND ((active IS FALSE AND domain_id IS NULL AND activation_epoch=0
        AND activated_at IS NULL AND database_oid IS NULL AND database_name IS NULL)
    OR (active IS TRUE AND domain_id IS NOT NULL AND domain_id<>'{_NIL}'::uuid
        AND activation_epoch IS NOT NULL AND activation_epoch>0
        AND activated_at IS NOT NULL AND isfinite(activated_at)
        AND database_oid IS NOT NULL AND database_oid BETWEEN 1 AND 4294967295
        AND database_name IS NOT NULL AND octet_length(database_name) BETWEEN 1 AND 63))),false)
    FROM public.media_process_domain"""

# Only booleans leave these ownership checks. In particular, neither the secret
# verifier nor an identity is fetched into Python or included in a diagnostic.
_OWNER_INVALID = f"""SELECT EXISTS(SELECT 1 FROM public.media_process_owners o
    LEFT JOIN public.media_process_domain d ON d.domain_id=o.domain_id
    WHERE o.owner_id IS NULL OR o.owner_id='{_NIL}'::uuid
    OR o.domain_id IS NULL OR o.domain_id='{_NIL}'::uuid
    OR d.singleton IS NOT TRUE OR d.active IS NOT TRUE
    OR o.supervisor_id IS NULL OR o.supervisor_id='{_NIL}'::uuid
    OR o.host_id IS NULL OR o.host_id='{_NIL}'::uuid
    OR o.supervisor_epoch IS NULL OR o.supervisor_epoch<=0
    OR o.driver IS DISTINCT FROM 'windows-retained-v1'
    OR o.native_pid IS NULL OR o.native_pid NOT BETWEEN 1 AND 4294967295
    OR o.native_birth IS NULL OR o.native_birth NOT BETWEEN 1 AND 18446744073709551615
    OR o.native_birth<>trunc(o.native_birth)
    OR o.secret_verifier IS NULL OR octet_length(o.secret_verifier)<>32
    OR o.registered_at IS NULL OR NOT isfinite(o.registered_at)
    OR ((o.state='alive' AND o.dead_at IS NULL AND o.exit_code IS NULL)
        OR (o.state='dead' AND o.dead_at IS NOT NULL AND isfinite(o.dead_at)
            AND o.dead_at>=o.registered_at AND o.exit_code IS NOT NULL
            AND o.exit_code BETWEEN 0 AND 4294967295)) IS NOT TRUE)"""

_KEY_INVALID = """SELECT EXISTS(SELECT 1 FROM public.media_process_owners
    GROUP BY owner_id HAVING count(*)<>1)
    OR EXISTS(SELECT 1 FROM public.media_receive_ownership GROUP BY upload_id HAVING count(*)<>1)"""

_CAPACITY_INVALID = f"""SELECT (SELECT count(*) FROM public.media_process_owners)>{_MAX_OWNERS}
    OR EXISTS(SELECT 1 FROM public.media_process_owners GROUP BY host_id HAVING count(*)>{_MAX_HOST_OWNERS})
    OR EXISTS(SELECT 1 FROM public.media_receive_ownership GROUP BY owner_id HAVING count(*)>{_MAX_OWNER_RECEIVES})
    OR (SELECT count(*) FROM public.media_receive_ownership)>{_MAX_OWNERS * _MAX_OWNER_RECEIVES}"""

_BINDING_INVALID = f"""SELECT EXISTS(SELECT 1 FROM public.media_receive_ownership b
    LEFT JOIN public.media_receive_controls r ON r.upload_id=b.upload_id
    LEFT JOIN public.media_uploads u ON u.id=b.upload_id
    LEFT JOIN public.media_process_owners o ON o.owner_id=b.owner_id
    LEFT JOIN public.media_process_domain d ON d.domain_id=b.domain_id
    LEFT JOIN public.messenger_accounts a ON (a.tenant_id,a.id)=(b.tenant_id,b.account_id)
    LEFT JOIN public.conversations c ON (c.tenant_id,c.account_id,c.id)=(b.tenant_id,b.account_id,b.conversation_id)
    LEFT JOIN public.memberships m ON (m.tenant_id,m.id,m.user_id)=(b.tenant_id,b.membership_id,b.user_id)
    LEFT JOIN public.user_sessions s ON (s.id,s.user_id)=(b.session_id,b.user_id)
    WHERE b.upload_id IS NULL OR r.upload_id IS NULL OR u.id IS NULL OR o.owner_id IS NULL
    OR a.id IS NULL OR c.id IS NULL OR m.id IS NULL OR s.id IS NULL
    OR b.owner_id IS NULL OR b.owner_id='{_NIL}'::uuid
    OR b.domain_id IS NULL OR b.domain_id='{_NIL}'::uuid
    OR d.singleton IS NOT TRUE OR d.active IS NOT TRUE
    OR b.domain_id IS DISTINCT FROM o.domain_id
    OR b.bound_at IS NULL OR NOT isfinite(b.bound_at)
    OR b.generation IS NULL OR b.generation NOT BETWEEN 1 AND 32
    OR r.state IS DISTINCT FROM 'held'
    OR ROW(b.tenant_id,b.account_id,b.conversation_id,b.upload_id,b.session_id,b.lease_id,b.generation,
        b.user_id,b.membership_id)
        IS DISTINCT FROM ROW(r.tenant_id,r.account_id,r.conversation_id,r.upload_id,r.session_id,r.lease_id,r.generation,
            u.uploader_user_id,u.uploader_membership_id)
    OR ROW(b.tenant_id,b.account_id,b.conversation_id,b.upload_id)
        IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.id)
    OR b.session_id IS DISTINCT FROM u.uploader_session_id)
    OR EXISTS(SELECT 1 FROM public.media_receive_controls r
        LEFT JOIN public.media_receive_ownership b ON b.upload_id=r.upload_id
        WHERE (r.state='held') IS DISTINCT FROM (b.upload_id IS NOT NULL))"""

_OWNERSHIP_CHECKS = (
    (_KEY_INVALID, "media_process_source_duplicate"),
    (_OWNER_INVALID, "media_process_source_owner"),
    (_CAPACITY_INVALID, "media_process_source_capacity"),
    (_BINDING_INVALID, "media_process_source_binding"),
)

# Explicit0030 copies of the three qualified old Inbox receipt/first-cleanup
# checks. Their0029 wrapper contains a head assertion and is never reused here.
_INBOX_BINDINGS = (
    ("""SELECT EXISTS(SELECT 1 FROM public.inbox_changes c
        WHERE octet_length(public.inbox_change_metadata_v1(c))<>c.retained_metadata_bytes)""",
        "media_process_inbox_canonical_bytes"),
    ("""SELECT EXISTS(SELECT 1 FROM public.inbox_storage_receipt_charges q
        LEFT JOIN public.inbox_changes c ON c.id=q.receipt_id WHERE c.id IS NULL OR NOT q.charged
        OR c.tenant_id<>q.tenant_id OR c.account_id<>q.account_id OR c.sequence<>q.receipt_sequence
        OR c.retained_metadata_bytes<>q.canonical_bytes
        OR octet_length(public.inbox_change_metadata_v1(c))<>q.canonical_bytes)""",
        "media_process_inbox_receipt_binding"),
    ("""SELECT EXISTS(SELECT 1 FROM public.storage_cleanup_transitions t
        LEFT JOIN public.inbox_changes c ON c.id=t.receipt_id
        LEFT JOIN public.inbox_storage_receipt_charges q ON q.receipt_id=t.receipt_id
        WHERE t.receipt_id IS NULL OR c.id IS NULL OR q.receipt_id IS NULL OR NOT q.charged
        OR t.transition_xid<>q.inserted_xid OR c.tenant_id<>t.tenant_id OR c.account_id<>t.account_id
        OR c.sequence<>t.receipt_sequence OR c.object_version<>t.terminal_version
        OR c.retained_metadata_bytes<>t.canonical_bytes OR t.canonical_bytes<>q.canonical_bytes
        OR c.resource_metadata<>'{}'::jsonb OR c.conversation_id IS DISTINCT FROM t.conversation_id
        OR c.note_id IS DISTINCT FROM t.note_id OR c.label_id IS DISTINCT FROM t.label_id
        OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id
        OR (t.family='note' AND (c.action<>'note_redact' OR c.note_id IS DISTINCT FROM t.note_id
            OR c.conversation_id IS DISTINCT FROM t.conversation_id))
        OR (t.family='label' AND (c.action<>'label_archive' OR c.label_id IS DISTINCT FROM t.label_id))
        OR (t.family='saved_reply' AND (c.action<>'saved_reply_archive' OR c.saved_reply_id IS DISTINCT FROM t.saved_reply_id))
        OR t.cleanup_exempt IS DISTINCT FROM (NOT EXISTS(SELECT 1 FROM public.inbox_storage_births b
            WHERE b.tenant_id=t.tenant_id AND b.family=t.family AND b.object_id=t.object_id AND b.born_xid=t.transition_xid))
        OR (t.family='note' AND (NOT EXISTS(SELECT 1 FROM public.inbox_notes n WHERE n.tenant_id=t.tenant_id
            AND n.account_id=t.account_id AND n.conversation_id=t.conversation_id AND n.id=t.note_id
            AND n.version=t.terminal_version AND n.redacted_at IS NOT NULL)
            OR NOT EXISTS(SELECT 1 FROM public.inbox_note_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.conversation_id=t.conversation_id AND r.note_id=t.note_id AND r.version=t.terminal_version
                AND r.action='redact' AND r.body IS NULL AND r.original_content_bytes=0)))
        OR (t.family='label' AND NOT EXISTS(SELECT 1 FROM public.inbox_labels l WHERE l.tenant_id=t.tenant_id
            AND l.account_id=t.account_id AND l.id=t.label_id AND l.version=t.terminal_version AND l.archived_at IS NOT NULL))
        OR (t.family='saved_reply' AND (NOT EXISTS(SELECT 1 FROM public.inbox_saved_replies s WHERE s.tenant_id=t.tenant_id
            AND s.account_id=t.account_id AND s.id=t.saved_reply_id AND s.version=t.terminal_version AND s.archived_at IS NOT NULL)
            OR NOT EXISTS(SELECT 1 FROM public.inbox_saved_reply_revisions r WHERE r.tenant_id=t.tenant_id AND r.account_id=t.account_id
                AND r.saved_reply_id=t.saved_reply_id AND r.version=t.terminal_version AND r.action='archive'
                AND r.title IS NULL AND r.body IS NULL AND r.original_content_bytes=0))))""",
        "media_process_inbox_cleanup_binding"),
)


async def _verify_ownership(connection):
    _require(await connection.fetchval(_DOMAIN_VALID) is True, "media_process_source_domain")
    for statement, code in _OWNERSHIP_CHECKS:
        _require(await connection.fetchval(statement) is False, code)
    # Dead referenced owners, revoked actors and elapsed receive deadlines are
    # deliberately valid here. A source snapshot proves none of their processes
    # dead and cannot grant a controller permission to change those rows.
    counts = await connection.fetchrow("""SELECT
        (SELECT count(*) FROM public.media_process_owners) AS owners,
        (SELECT count(*) FROM public.media_receive_ownership) AS bindings""")
    _require(counts is not None and type(counts["owners"]) is int and type(counts["bindings"]) is int
        and 0 <= counts["owners"] <= _MAX_OWNERS
        and 0 <= counts["bindings"] <= _MAX_OWNERS * _MAX_OWNER_RECEIVES,
        "media_process_source_counts")
    return counts["owners"], counts["bindings"]


async def _verify_inbox_bindings(connection):
    for statement, code in _INBOX_BINDINGS:
        _require(await connection.fetchval(statement) is False, code)


async def verify_inbox_storage_bindings_0030(connection):
    """Additional receipt/first-cleanup evidence, never full Inbox reconstruction."""
    try:
        await _require_source_snapshot(connection)
        await _verify_inbox_bindings(connection)
    except SourceValidationError:
        raise
    except TimeoutError:
        raise
    except Exception:
        raise SourceValidationError("media_process_inbox_source_unavailable") from None


def _cursor(row):
    value = row["upload"]
    value = json.loads(value) if type(value) is str else value
    _require(isinstance(value, dict), "media_process_media_source_shape")
    return UUID(value["tenant_id"]), UUID(value["id"])


async def verify_media_process_storage_resource_meter(connection, *, require_nonempty=False):
    """Audit media policy1, exact ownership and old Inbox bindings; return counts.

    The caller separately validates the full0030 catalogue and reconstructs Inbox
    source bytes/counts. Historical ownership is preserved, including dead/held
    state pending a qualified operational recovery procedure.
    """
    try:
        _require(type(require_nonempty) is bool, "media_process_audit_arguments_invalid")
        await _require_source_snapshot(connection)
        owners, bindings = await _verify_ownership(connection)
        count, previous = 0, None
        while True:
            tenant, upload = previous if previous is not None else (None, None)
            rows = await connection.fetch(legacy._SOURCE_PAGE, tenant, upload)
            _require(len(rows) <= 100, "media_process_media_source_page")
            if not rows:
                break
            for row in rows:
                cursor = _cursor(row)
                _require(previous is None or cursor > previous, "media_process_media_source_page")
                slots = [dict(slot) for slot in await connection.fetch("""SELECT tenant_id::text,account_id::text,
                    conversation_id::text,upload_id::text,slot,envelope,canonical_bytes
                    FROM public.media_metadata_slots WHERE upload_id=$1::uuid ORDER BY slot LIMIT 33""", cursor[1])]
                legacy._verify_object(row, slots)
                previous, count = cursor, count + 1
        await legacy._verify_aggregates(connection)
        await _verify_inbox_bindings(connection)
        _require(not require_nonempty or count > 0, "media_process_audit_nonempty_required")
        return {"schema_head": "0030", "objects_checked": count, "canonical_policy": 1,
            "process_owners_checked": owners, "receive_bindings_checked": bindings, "recovery_domains_checked": 1}
    except SourceValidationError:
        raise
    except legacy.StorageValidationError:
        raise SourceValidationError("media_process_legacy_source_invalid") from None
    except TimeoutError:
        raise
    except (KeyError, TypeError, ValueError, OverflowError):
        raise SourceValidationError("media_process_media_source_shape") from None
    except Exception:
        raise SourceValidationError("media_process_source_unavailable") from None
