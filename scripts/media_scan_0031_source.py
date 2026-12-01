"""Independent scanner row audit in a caller-owned 0031 read-only snapshot.

The caller validates the complete catalogue, including the shared canonical
codec, and separately reconstructs legacy media, ownership and Inbox sources.
This audit reconstructs scanner facts, history, controls and their share of
prepaid capacity. The SQL retains private row values inside PostgreSQL. Only
fixed diagnostics and aggregate counts leave this module.
"""
from __future__ import annotations

import re


__all__ = ["SourceValidationError", "verify_media_scan_source_0031"]

_VIRTUAL_XID = re.compile(r"(?:0|[1-9][0-9]*)/[1-9][0-9]*\Z", re.ASCII)
_SNAPSHOT = re.compile(r"[0-9]{1,20}:[0-9]{1,20}:(?:[0-9]{1,20}(?:,[0-9]{1,20})*)?\Z", re.ASCII)
_NIL = "00000000-0000-0000-0000-000000000000"
_MAX_BIGINT = 9223372036854775807
_SCOPE = ("tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id")
_CONTROLS = "media_scan_controls"
_FACT_TABLES = ("media_scan_claims", "media_scan_structural_results", "media_scan_antivirus_results",
    "media_scan_projections")
_TABLES = (_CONTROLS, *_FACT_TABLES)
_COUNT_FIELDS = ("controls_checked", "claims_checked", "structural_results_checked",
    "antivirus_results_checked", "projections_checked")


class SourceValidationError(ValueError):
    """Fixed diagnostic for invalid scanner source evidence."""


def _require(condition, code):
    if condition is not True:
        raise SourceValidationError(code) from None


_SNAPSHOT_SQL = """SELECT pg_catalog.pg_backend_pid() AS backend_pid,
    (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()) AS database_oid,
    current_user::text AS actor,session_user::text AS login,
    pg_catalog.current_setting('transaction_isolation') AS isolation,
    pg_catalog.current_setting('transaction_read_only') AS read_only,
    pg_catalog.current_setting('server_encoding') AS encoding,
    pg_catalog.current_schemas(true)=ARRAY['pg_catalog','public']::name[] AS safe_search_path,
    pg_catalog.pg_current_snapshot()::text AS snapshot,
    ARRAY(SELECT l.virtualxid::text FROM pg_catalog.pg_locks l
        WHERE l.pid=pg_catalog.pg_backend_pid() AND l.locktype='virtualxid'
        AND l.mode='ExclusiveLock' AND l.granted AND l.virtualxid=l.virtualtransaction) AS virtual_xids,
    ARRAY(SELECT version_num::text FROM public.alembic_version ORDER BY version_num) AS heads"""


async def _snapshot(connection):
    _require(connection.is_in_transaction() is True, "media_scan_source_snapshot_required")
    rows = await connection.fetch(_SNAPSHOT_SQL)
    _require(len(rows) == 1 and connection.is_in_transaction() is True, "media_scan_source_snapshot_required")
    row = rows[0]
    heads = row["heads"]
    _require(type(heads) is list and len(heads) == 1 and type(heads[0]) is str and heads[0] == "0031",
        "media_scan_source_schema_head")
    snapshot, vxids = row["snapshot"], row["virtual_xids"]
    _require(row["isolation"] in {"repeatable read", "serializable"} and row["read_only"] == "on"
        and row["encoding"] == "UTF8" and row["safe_search_path"] is True
        and type(row["backend_pid"]) is int and 0 < row["backend_pid"] < 2**32
        and type(row["database_oid"]) is int and 0 < row["database_oid"] < 2**32
        and all(type(row[name]) is str and row[name] for name in ("actor", "login"))
        and type(snapshot) is str and len(snapshot) <= 262144 and _SNAPSHOT.fullmatch(snapshot) is not None
        and type(vxids) is list and len(vxids) == 1 and type(vxids[0]) is str
        and len(vxids[0]) <= 128 and _VIRTUAL_XID.fullmatch(vxids[0]) is not None,
        "media_scan_source_snapshot_scope")
    return (row["backend_pid"], row["database_oid"], row["actor"], row["login"], row["isolation"], snapshot, vxids[0])


# An RLS-filtered empty view cannot qualify as an empty source. The catalogue
# gate verifies that RLS is installed and enabled. This proves audit visibility.
_VISIBLE_TABLES = (*_TABLES, "alembic_version", "media_uploads", "media_scan_jobs", "media_blobs",
    "messenger_accounts", "conversations", "media_metadata_slots", "media_storage_admissions",
    "media_storage_allocations", "media_storage_measurements")
_VISIBILITY_SQL = "SELECT NOT EXISTS(SELECT 1 FROM pg_catalog.unnest(ARRAY[" + ",".join(
    "'public." + table + "'" for table in _VISIBLE_TABLES
) + "]::regclass[]) AS relations(relation_oid) WHERE pg_catalog.row_security_active(relation_oid))"

# Each generation maps to one fixed cell per fact family. The additional
# request/lease/observation/projection identities have independent uniqueness.
_KEYS = (
    (_CONTROLS, ("job_id", "upload_id")),
    (_FACT_TABLES[0], ("job_id,generation", "request_id", "lease_id")),
    (_FACT_TABLES[1], ("job_id,generation", "fact_id")),
    (_FACT_TABLES[2], ("job_id,generation", "observation_id")),
    (_FACT_TABLES[3], ("job_id,generation", "projection_id")),
)
_KEYS_INVALID = "SELECT " + " OR ".join(
    f"EXISTS(SELECT 1 FROM public.{table} GROUP BY {key} HAVING count(*)>1)"
    for table, keys in _KEYS for key in keys)


def _scope_row(alias):
    return "ROW(" + ",".join(f"{alias}.{column}" for column in _SCOPE) + ")"


def _non_nil(alias, columns):
    return " AND ".join(f"NULLIF({alias}.{column},'{_NIL}'::uuid) IS NOT NULL" for column in columns)


_CLAIMS_INVALID = f"""SELECT EXISTS(
    SELECT 1 FROM public.media_scan_claims c
    LEFT JOIN public.media_uploads u ON u.id=c.upload_id
    LEFT JOIN public.media_scan_jobs j ON j.id=c.job_id
    LEFT JOIN public.media_blobs b ON b.blob_id=c.blob_id
    WHERE (
        {_non_nil('c', (*_SCOPE, 'worker_id', 'request_id', 'lease_id'))}
        AND c.generation BETWEEN 1 AND 3
        AND u.id IS NOT NULL AND j.id IS NOT NULL AND b.blob_id IS NOT NULL
        AND {_scope_row('c')}=ROW(u.tenant_id,u.account_id,u.conversation_id,u.id,j.id,u.blob_id)
        AND ROW(j.tenant_id,j.account_id,j.conversation_id,j.upload_id)
            =ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id)
        AND ROW(b.tenant_id,b.account_id,b.conversation_id,b.upload_id)
            =ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id)
        AND EXISTS(SELECT 1 FROM public.messenger_accounts a WHERE (a.tenant_id,a.id)=(c.tenant_id,c.account_id))
        AND EXISTS(SELECT 1 FROM public.conversations v
            WHERE (v.tenant_id,v.account_id,v.id)=(c.tenant_id,c.account_id,c.conversation_id))
        AND octet_length(c.secret_verifier)=32 AND c.upload_version=2
        AND c.required_profile=1 AND u.required_profile=1 AND j.required_profile=1
        AND c.byte_length BETWEEN 1 AND 2097152 AND c.sha256 ~ '^[0-9a-f]{{64}}$'
        AND c.media_type IN ('image/png','text/plain')
        AND ROW(c.byte_length,c.sha256,c.media_type)=ROW(b.plaintext_bytes,b.plaintext_sha256,b.declared_mime)
        AND ROW(c.byte_length,c.sha256,c.media_type)=ROW(u.declared_bytes,u.plaintext_sha256,u.declared_mime)
        AND isfinite(j.created_at) AND isfinite(u.committed_at)
        AND isfinite(j.scan_expires_at) AND isfinite(u.payload_expires_at)
        AND c.claimed_at_us BETWEEN 1 AND {_MAX_BIGINT - 45000000}
        AND c.claimed_at_us>=extract(epoch FROM j.created_at)*1000000
        AND c.claimed_at_us>=extract(epoch FROM u.committed_at)*1000000
        AND c.quarantine_expires_us=least(extract(epoch FROM j.scan_expires_at),
            extract(epoch FROM u.payload_expires_at))*1000000
        AND c.quarantine_expires_us::numeric>=c.claimed_at_us::numeric+35000000
        AND c.deadline_us=least(c.claimed_at_us::numeric+45000000,c.quarantine_expires_us)
        AND NOT EXISTS(SELECT 1 FROM (VALUES (u.terminal_at),(u.deleted_at),(j.terminal_at),(b.purged_at)) AS ended(event_time)
            WHERE event_time IS NOT NULL AND (NOT isfinite(event_time)
                OR c.claimed_at_us>=extract(epoch FROM event_time)*1000000))
    ) IS NOT TRUE)"""

_CHILD_SCOPE_INVALID = "SELECT " + " OR ".join(f"""EXISTS(
    SELECT 1 FROM public.{table} x LEFT JOIN public.media_scan_claims c USING(job_id,generation)
    WHERE c.job_id IS NULL OR {_scope_row('x')} IS DISTINCT FROM {_scope_row('c')}
    OR NOT ({_non_nil('x', (identity,))}))"""
    for table, identity in zip(_FACT_TABLES[1:], ("fact_id", "observation_id", "projection_id"), strict=True))

_REJECTED = """file_size media_type_not_allowed png_decoded_bound png_zlib_trailing png_scanline_length
png_filter png_zlib_truncated png_zlib_invalid png_signature png_chunk_count png_chunk_truncated png_chunk_name
png_crc png_chunk_not_allowed png_ihdr_order png_ihdr png_dimensions png_color_depth png_methods png_palette_order
png_palette_length png_transparency_order png_transparency png_palette_missing png_iend png_trailing_bytes
png_iend_missing png_decoder_mismatch png_palette_index png_animated png_pillow_rejected txt_invalid_utf8
txt_bom_not_allowed txt_control txt_bidi_control"""
_UNCONFIRMED = """inspection_internal decoder_unavailable decoder_version inspection_cancelled inspection_timeout
inspection_pipe inspection_exit inspection_platform_unverified inspection_process inspection_output"""


def _literals(words):
    return ",".join("'" + word + "'" for word in words.split())


_RESULTS_INVALID = f"""SELECT EXISTS(
    SELECT 1 FROM public.media_scan_structural_results s
    JOIN public.media_scan_claims c USING(job_id,generation)
    JOIN public.media_uploads u ON u.id=c.upload_id
    JOIN public.media_scan_jobs j ON j.id=c.job_id
    JOIN public.media_blobs b ON b.blob_id=c.blob_id
    LEFT JOIN public.media_scan_antivirus_results a USING(job_id,generation)
    WHERE (s.received_at_us>=c.claimed_at_us AND s.request_sha256 ~ '^[0-9a-f]{{64}}$'
        AND CASE s.kind
        WHEN 'cleanup_only' THEN s.policy IS NULL AND s.outcome IS NULL
            AND s.code IN ('attempt_deadline','attempt_cancelled','object_superseded','envelope_unavailable')
            AND s.received_at_us<={_MAX_BIGINT} - CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END
            AND a.job_id IS NULL
        WHEN 'observation' THEN s.policy='m1-structural-v1' AND (
            (s.outcome='structural_ok' AND s.code='structural_ok')
            OR (s.outcome='rejected' AND s.code IN ({_literals(_REJECTED)}))
            OR (s.outcome='unconfirmed' AND s.code IN ({_literals(_UNCONFIRMED)})))
            AND s.received_at_us<c.deadline_us
            AND ROW(a.observation_id,a.received_at_us,a.request_sha256,a.outcome,a.code)
                IS NOT DISTINCT FROM ROW(s.fact_id,s.received_at_us,s.request_sha256,'not_run'::text,'av_gate_closed'::text)
            AND NOT EXISTS(SELECT 1 FROM (VALUES (u.terminal_at),(u.deleted_at),(j.terminal_at),(b.purged_at)) AS ended(event_time)
                WHERE event_time IS NOT NULL AND s.received_at_us>=extract(epoch FROM event_time)*1000000)
        ELSE false END) IS NOT TRUE)
    OR EXISTS(SELECT 1 FROM public.media_scan_antivirus_results a
        LEFT JOIN public.media_scan_structural_results s USING(job_id,generation)
        WHERE s.kind IS DISTINCT FROM 'observation')"""

# The history is interpreted at the saved event time. Current time, account
# liveness, purged ciphertext and restored domain identity are not gates here.
_PROJECTIONS_INVALID = f"""WITH projection_inputs AS (
    SELECT p.disposition,p.retry_not_before_us,p.projected_at_us,p.observation_id,
        c.generation,c.quarantine_expires_us,s.kind,s.outcome,s.received_at_us,
        a.observation_id AS paired_id,s.fact_id,
        s.received_at_us::numeric+CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END AS retry_us,
        least(extract(epoch FROM u.terminal_at),extract(epoch FROM j.terminal_at),
            extract(epoch FROM b.purged_at))*1000000 AS ended_us
    FROM public.media_scan_projections p
    JOIN public.media_scan_claims c USING(job_id,generation)
    JOIN public.media_uploads u ON u.id=c.upload_id
    JOIN public.media_scan_jobs j ON j.id=c.job_id
    JOIN public.media_blobs b ON b.blob_id=c.blob_id
    LEFT JOIN public.media_scan_structural_results s ON (s.job_id,s.generation)=(c.job_id,c.generation)
    LEFT JOIN public.media_scan_antivirus_results a ON (a.job_id,a.generation)=(c.job_id,c.generation)
), expected AS (
    SELECT *,CASE WHEN projected_at_us>=quarantine_expires_us OR projected_at_us>=ended_us THEN 'superseded'
        WHEN outcome='rejected' THEN 'rejected_structure'
        WHEN generation<3 AND retry_us<quarantine_expires_us THEN 'retry_wait'
        ELSE 'failed_unconfirmed' END AS expected_disposition
    FROM projection_inputs
)
SELECT EXISTS(SELECT 1 FROM expected WHERE (
    kind='observation' AND observation_id=paired_id AND observation_id=fact_id
    AND projected_at_us>=received_at_us AND disposition=expected_disposition
    AND (expected_disposition IN ('superseded','rejected_structure') OR retry_us<={_MAX_BIGINT})
    AND retry_not_before_us IS NOT DISTINCT FROM (CASE WHEN expected_disposition='retry_wait' THEN retry_us END)
) IS NOT TRUE)"""

_CONTROLS_INVALID = f"""WITH facts AS (
    SELECT c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,c.generation,
        c.claimed_at_us,c.quarantine_expires_us,s.kind,s.code,p.disposition,p.retry_not_before_us AS projected_retry_us,
        s.job_id IS NULL AS unsettled,
        s.kind IS NOT DISTINCT FROM 'observation' AND p.job_id IS NULL AS projection_pending,
        coalesce(p.projected_at_us,s.received_at_us) AS settled_at_us,
        s.received_at_us::numeric+CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END AS cleanup_retry_us
    FROM public.media_scan_claims c
    LEFT JOIN public.media_scan_structural_results s USING(job_id,generation)
    LEFT JOIN public.media_scan_projections p USING(job_id,generation)
), derived AS (
    SELECT *,CASE WHEN kind='cleanup_only'
            THEN generation=3 OR code='object_superseded' OR cleanup_retry_us>=quarantine_expires_us
        ELSE coalesce(disposition<>'retry_wait',false) END AS terminal,
        CASE WHEN kind='cleanup_only' AND generation<3 AND code<>'object_superseded'
                AND cleanup_retry_us<quarantine_expires_us THEN cleanup_retry_us
            ELSE projected_retry_us END AS retry_not_before_us
    FROM facts
), ordered AS (
    SELECT *,row_number() OVER attempts AS ordinal,lead(generation) OVER attempts AS next_generation,
        lag(settled_at_us) OVER attempts AS prior_settled_at_us,
        lag(retry_not_before_us) OVER attempts AS prior_retry_us
    FROM derived WINDOW attempts AS (PARTITION BY job_id ORDER BY generation)
), latest AS (SELECT * FROM ordered WHERE next_generation IS NULL)
SELECT EXISTS(SELECT 1 FROM ordered WHERE generation<>ordinal OR (generation>1 AND (
        prior_settled_at_us IS NULL OR prior_retry_us IS NULL
        OR claimed_at_us<prior_settled_at_us OR claimed_at_us<prior_retry_us)))
    OR EXISTS(SELECT 1 FROM latest x FULL JOIN public.media_scan_controls r USING(job_id)
        WHERE x.job_id IS NULL OR r.job_id IS NULL OR {_scope_row('x')} IS DISTINCT FROM {_scope_row('r')}
        OR ROW(x.generation,x.unsettled,x.projection_pending,x.terminal,x.retry_not_before_us)
            IS DISTINCT FROM ROW(r.last_generation,r.unsettled,r.projection_pending,r.terminal,r.retry_not_before_us))
    OR (SELECT count(*) FROM public.media_scan_controls WHERE unsettled)>2
    OR EXISTS(SELECT 1 FROM public.media_scan_controls WHERE unsettled GROUP BY tenant_id,account_id HAVING count(*)>1)"""

_REQUESTS_INVALID = """WITH reconstructed AS (
    SELECT s.request_sha256,pg_catalog.jsonb_build_object('format_version',1,
        'kind',CASE s.kind WHEN 'observation' THEN 'capture' ELSE 'finish' END,
        'claim_request_id',c.request_id,'lease_id',c.lease_id,
        'secret_verifier',pg_catalog.encode(c.secret_verifier,'hex'),'generation',c.generation,'job_id',c.job_id)
        || CASE s.kind WHEN 'observation' THEN pg_catalog.jsonb_build_object('observation_id',s.fact_id,
            'structural',pg_catalog.jsonb_build_object('policy',s.policy,'outcome',s.outcome,'code',s.code,
                'media_type',c.media_type,'byte_length',c.byte_length,'sha256',c.sha256),
            'antivirus',pg_catalog.jsonb_build_object('outcome',a.outcome,'code',a.code,
                'byte_length',c.byte_length,'sha256',c.sha256))
        ELSE pg_catalog.jsonb_build_object('finish_id',s.fact_id,'completion_code',s.code) END AS body
    FROM public.media_scan_structural_results s
    JOIN public.media_scan_claims c USING(job_id,generation)
    LEFT JOIN public.media_scan_antivirus_results a USING(job_id,generation)
)
SELECT EXISTS(SELECT 1 FROM reconstructed WHERE request_sha256 COLLATE pg_catalog."C" IS DISTINCT FROM
    pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(public.storage_canonical_json_v1(body),'UTF8')),'hex'))"""

# Explicit payload fields keep the reconstruction independent of whole-row JSON
# and make unknown envelope keys fail the canonical comparison.
_PAYLOADS = (
    ("claim", """'worker_id',x.worker_id,'request_id',x.request_id,'lease_id',x.lease_id,
        'secret_verifier',pg_catalog.encode(x.secret_verifier,'hex'),'upload_version',x.upload_version,
        'required_profile',x.required_profile,'byte_length',x.byte_length,'sha256',x.sha256,'media_type',x.media_type,
        'claimed_at_us',x.claimed_at_us,'deadline_us',x.deadline_us,'quarantine_expires_us',x.quarantine_expires_us"""),
    ("structural", """'fact_id',x.fact_id,'kind',x.kind,'code',x.code,'received_at_us',x.received_at_us,
        'request_sha256',x.request_sha256,'policy',x.policy,'outcome',x.outcome"""),
    ("antivirus", """'observation_id',x.observation_id,'outcome',x.outcome,'code',x.code,
        'received_at_us',x.received_at_us,'request_sha256',x.request_sha256"""),
    ("projection", """'observation_id',x.observation_id,'projection_id',x.projection_id,
        'disposition',x.disposition,'projected_at_us',x.projected_at_us,'retry_not_before_us',x.retry_not_before_us"""),
)
_ENVELOPES_INVALID = "WITH envelopes AS (" + " UNION ALL ".join(f"""
    SELECT x.envelope,x.canonical_bytes,pg_catalog.jsonb_build_object('format_version',1,'kind','{kind}',
        'tenant_id',x.tenant_id,'account_id',x.account_id,'conversation_id',x.conversation_id,
        'upload_id',x.upload_id,'job_id',x.job_id,'blob_id',x.blob_id,'generation',x.generation,
        'data',pg_catalog.jsonb_build_object({payload})) AS expected FROM public.{table} x"""
    for table, (kind, payload) in zip(_FACT_TABLES, _PAYLOADS, strict=True)) + """
)
SELECT EXISTS(SELECT 1 FROM envelopes WHERE (
    envelope::text COLLATE pg_catalog."C"=expected::text COLLATE pg_catalog."C"
    AND octet_length(envelope::text)<=8192 AND canonical_bytes BETWEEN 1 AND 2048
    AND canonical_bytes=octet_length(public.storage_canonical_json_v1(expected))) IS NOT TRUE)"""

_SCANNER_BYTES = " UNION ALL ".join(f"SELECT upload_id,canonical_bytes FROM public.{table}" for table in _FACT_TABLES)
_ACCOUNTING_INVALID = f"""WITH facts AS ({_SCANNER_BYTES}),
scanner AS (SELECT upload_id,count(*) AS cells,sum(canonical_bytes) AS bytes FROM facts GROUP BY upload_id),
legacy AS (
    SELECT m.upload_id,count(*) AS cells,sum(m.canonical_bytes) AS bytes,
        count(DISTINCT m.slot)=count(*) AND bool_and((m.slot IN (1,2,3,4,5,21,22,23)
            AND m.canonical_bytes BETWEEN 1 AND 2048
            AND ROW(m.tenant_id,m.account_id,m.conversation_id)=ROW(r.tenant_id,r.account_id,r.conversation_id)) IS TRUE) AS valid
    FROM public.media_metadata_slots m JOIN public.media_scan_controls r USING(upload_id) GROUP BY m.upload_id
)
SELECT EXISTS(SELECT 1 FROM public.media_scan_controls r
    LEFT JOIN scanner s USING(upload_id) LEFT JOIN legacy m USING(upload_id)
    LEFT JOIN public.media_storage_admissions a USING(upload_id)
    LEFT JOIN public.media_storage_allocations l USING(upload_id)
    LEFT JOIN public.media_storage_measurements e USING(upload_id)
    WHERE (s.cells BETWEEN 1 AND 12 AND s.bytes BETWEEN 1 AND 24576
        AND m.cells BETWEEN 1 AND 8 AND m.bytes BETWEEN 1 AND 16384 AND m.valid IS TRUE
        AND m.bytes+s.bytes<=40960 AND a.metadata_budget=65536
        AND ROW(l.metadata_reserved,l.metadata_retained)=ROW(65536-m.bytes,m.bytes)
        AND ROW(e.metadata_reserved,e.metadata_retained)=ROW(65536-m.bytes,m.bytes)) IS NOT TRUE)"""

_CHECKS = (
    (_KEYS_INVALID, "media_scan_source_duplicate"),
    (_CLAIMS_INVALID, "media_scan_source_claim"),
    (_CHILD_SCOPE_INVALID, "media_scan_source_child_scope"),
    (_RESULTS_INVALID, "media_scan_source_result_pair"),
    (_PROJECTIONS_INVALID, "media_scan_source_projection"),
    (_CONTROLS_INVALID, "media_scan_source_control_history"),
    (_REQUESTS_INVALID, "media_scan_source_request_digest"),
    (_ENVELOPES_INVALID, "media_scan_source_canonical"),
    (_ACCOUNTING_INVALID, "media_scan_source_prepaid"),
)
_COUNTS_SQL = "SELECT " + ",".join(f"(SELECT count(*) FROM public.{table}) AS {field}"
    for table, field in zip(_TABLES, _COUNT_FIELDS, strict=True)) + f""",
    (SELECT count(*) FROM public.media_scan_controls WHERE unsettled) AS unsettled_controls,
    (SELECT count(*) FROM public.media_scan_controls WHERE projection_pending) AS projection_pending_controls,
    (SELECT coalesce(sum(canonical_bytes),0)::bigint FROM ({_SCANNER_BYTES}) AS facts) AS scanner_canonical_bytes"""


async def verify_media_scan_source_0031(connection, *, require_nonempty=False):
    """Validate scanner rows and return aggregate evidence from the original snapshot.

    ``require_nonempty=True`` requires a retained row in each of the five
    scanner tables. Unsettled claims and pending projections can be valid
    historical evidence even when their lease or quarantine has expired.
    Scanner bytes use the existing 65536-byte escrow. Full old source and meter
    arithmetic remains a separate audit at the same physical head.
    """
    try:
        _require(type(require_nonempty) is bool, "media_scan_source_arguments")
        before = await _snapshot(connection)
        _require(await connection.fetchval(_VISIBILITY_SQL) is True, "media_scan_source_visibility")
        for statement, code in _CHECKS:
            _require(await connection.fetchval(statement) is False, code)
        row = await connection.fetchrow(_COUNTS_SQL)
        counts = dict(row) if row is not None else {}
        _require(set(counts) == {*_COUNT_FIELDS, "unsettled_controls", "projection_pending_controls", "scanner_canonical_bytes"}
            and all(type(count) is int and count >= 0 for count in counts.values()), "media_scan_source_counts")
        controls, claims, structural, antivirus, projections = (counts[field] for field in _COUNT_FIELDS)
        cells = claims + structural + antivirus + projections
        _require(controls <= claims <= 3 * controls and projections <= antivirus <= structural <= claims
            and counts["unsettled_controls"] == claims - structural <= 2
            and counts["projection_pending_controls"] == antivirus - projections
            and counts["unsettled_controls"] + counts["projection_pending_controls"] <= controls
            and cells <= counts["scanner_canonical_bytes"] <= 2048 * cells, "media_scan_source_counts")
        _require(not require_nonempty or all(counts[field] > 0 for field in _COUNT_FIELDS),
            "media_scan_source_nonempty_required")
        _require(await _snapshot(connection) == before, "media_scan_source_snapshot_changed")
        return {"schema_head": "0031", "canonical_policy": 1, **counts}
    except SourceValidationError:
        raise
    except TimeoutError:
        raise TimeoutError("media_scan_source_timeout") from None
    except Exception:
        raise SourceValidationError("media_scan_source_unavailable") from None
