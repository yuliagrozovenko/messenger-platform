"""Prospective0031 authority SQL. Import only builds finite statement tuples.

Integration approval remains false. Frozen0029/0030 bodies are called, never
replaced. This initial slice accepts AV not_run/av_gate_closed only. The scanner
principal is trusted to attest completion of its own native cleanup; TTL is not
physical proof. Canonical bytes use the frozen database codec.
"""

INTEGRATION_APPROVED = False
OWNER_ROLE = "messenger_media_storage_owner"
SCANNER_ROLE = "messenger_media_scanner"
TABLES = ("media_scan_controls", "media_scan_claims", "media_scan_structural_results",
          "media_scan_antivirus_results", "media_scan_projections")
SOURCE_TABLES = TABLES[1:]
MAX_ATTEMPTS = 3
MAX_GLOBAL_UNSETTLED = 2
MAX_ACCOUNT_UNSETTLED = 1
CELL_BYTES = 2048
MAX_SCANNER_BYTES = 24576
MAX_REACHABLE_BYTES = 40960
VIRTUAL_CELLS = {"claim": (6, 7, 8), "structural": (9, 10, 11),
                 "antivirus": (12, 13, 14), "projection": (15, 16, 17)}
NIL = "00000000-0000-0000-0000-000000000000"
REJECTED_CODES = tuple("""file_size media_type_not_allowed png_decoded_bound
png_zlib_trailing png_scanline_length png_filter png_zlib_truncated png_zlib_invalid
png_signature png_chunk_count png_chunk_truncated png_chunk_name png_crc
png_chunk_not_allowed png_ihdr_order png_ihdr png_dimensions png_color_depth
png_methods png_palette_order png_palette_length png_transparency_order
png_transparency png_palette_missing png_iend png_trailing_bytes png_iend_missing
png_decoder_mismatch png_palette_index png_animated png_pillow_rejected
txt_invalid_utf8 txt_bom_not_allowed txt_control txt_bidi_control""".split())
UNCONFIRMED_CODES = tuple("""inspection_internal decoder_unavailable decoder_version
inspection_cancelled inspection_timeout inspection_pipe inspection_exit
inspection_platform_unverified inspection_process inspection_output""".split())
CLEANUP_CODES = ("attempt_deadline", "attempt_cancelled", "object_superseded", "envelope_unavailable")


def _literals(values):
    return ",".join("'" + value + "'" for value in values)


def _scope():
    return ",".join(name + " uuid NOT NULL" for name in
                    ("tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id"))


def _scope_constraints(label, *extra_ids):
    return f"""CONSTRAINT fk_media_scan_{label}_upload
        FOREIGN KEY(tenant_id,account_id,conversation_id,upload_id)
        REFERENCES public.media_uploads(tenant_id,account_id,conversation_id,id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT fk_media_scan_{label}_blob FOREIGN KEY(tenant_id,account_id,conversation_id,upload_id,blob_id)
        REFERENCES public.media_blobs(tenant_id,account_id,conversation_id,upload_id,blob_id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT fk_media_scan_{label}_job FOREIGN KEY(job_id) REFERENCES public.media_scan_jobs(id)
        DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT ck_media_scan_{label}_scope CHECK(""" + " AND ".join(
        f"{name}<>'{NIL}'::uuid" for name in
        ("tenant_id", "account_id", "conversation_id", "upload_id", "job_id", "blob_id", *extra_ids)) + ")"


def _canonical(label):
    return f"""envelope jsonb NOT NULL,canonical_bytes bigint NOT NULL,
        CONSTRAINT ck_media_scan_{label}_canonical CHECK(jsonb_typeof(envelope)='object'
        AND octet_length(envelope::text)<=8192 AND canonical_bytes BETWEEN 1 AND 2048)"""


CHECKS = {
    "control_state": "last_generation BETWEEN 0 AND 3 AND "
        "(retry_not_before_us IS NULL OR retry_not_before_us>0)",
    "claim_identity": "generation BETWEEN 1 AND 3 AND octet_length(secret_verifier)=32 "
        "AND upload_version=2 AND required_profile=1 AND byte_length BETWEEN 1 AND 2097152 "
        "AND sha256 ~ '^[0-9a-f]{64}$' AND media_type IN('image/png','text/plain')",
    "claim_time": "claimed_at_us>0 AND deadline_us>claimed_at_us AND quarantine_expires_us>0 "
        "AND deadline_us::numeric<=claimed_at_us::numeric+45000000 "
        "AND deadline_us<=quarantine_expires_us "
        "AND quarantine_expires_us::numeric>=claimed_at_us::numeric+35000000",
    "structural_result": "generation BETWEEN 1 AND 3 AND received_at_us>0 "
        "AND request_sha256 ~ '^[0-9a-f]{64}$' AND ("
        "(kind='observation' AND policy IS NOT NULL AND outcome IS NOT NULL "
        "AND policy='m1-structural-v1' AND ("
        "(outcome='structural_ok' AND code='structural_ok') OR "
        "(outcome='rejected' AND code IN(" + _literals(REJECTED_CODES) + ")) OR "
        "(outcome='unconfirmed' AND code IN(" + _literals(UNCONFIRMED_CODES) + ")))) OR "
        "(kind='cleanup_only' AND policy IS NULL AND outcome IS NULL "
        "AND code IN(" + _literals(CLEANUP_CODES) + ")))",
    "antivirus_result": "generation BETWEEN 1 AND 3 AND outcome='not_run' "
        "AND code='av_gate_closed' AND received_at_us>0 AND request_sha256 ~ '^[0-9a-f]{64}$'",
    "projection_result": "generation BETWEEN 1 AND 3 AND projected_at_us>0 AND ("
        "(disposition='retry_wait' AND retry_not_before_us IS NOT NULL AND retry_not_before_us>0) OR "
        "(disposition IN('rejected_structure','failed_unconfirmed','superseded') "
        "AND retry_not_before_us IS NULL))",
}


SCHEMA_SQL = (
    f"""CREATE TABLE public.media_scan_controls ({_scope()},PRIMARY KEY(job_id),UNIQUE(upload_id),
        last_generation smallint NOT NULL,unsettled boolean NOT NULL,projection_pending boolean NOT NULL,
        terminal boolean NOT NULL,retry_not_before_us bigint,{_scope_constraints('control')},
        CONSTRAINT ck_media_scan_control_state CHECK({CHECKS['control_state']}))""",
    f"""CREATE TABLE public.media_scan_claims ({_scope()},generation smallint NOT NULL,
        worker_id uuid NOT NULL,request_id uuid NOT NULL UNIQUE,lease_id uuid NOT NULL UNIQUE,
        secret_verifier bytea NOT NULL,upload_version bigint NOT NULL,required_profile integer NOT NULL,
        byte_length bigint NOT NULL,sha256 text NOT NULL,media_type text NOT NULL,
        claimed_at_us bigint NOT NULL,deadline_us bigint NOT NULL,quarantine_expires_us bigint NOT NULL,
        {_canonical('claim')},PRIMARY KEY(job_id,generation),{_scope_constraints('claim', 'worker_id', 'request_id', 'lease_id')},
        CONSTRAINT ck_media_scan_claim_identity CHECK({CHECKS['claim_identity']}),
        CONSTRAINT ck_media_scan_claim_time CHECK({CHECKS['claim_time']}))""",
    f"""CREATE TABLE public.media_scan_structural_results ({_scope()},generation smallint NOT NULL,
        fact_id uuid NOT NULL UNIQUE,kind text NOT NULL,code text NOT NULL,
        received_at_us bigint NOT NULL,request_sha256 text NOT NULL,policy text,outcome text,{_canonical('structural')},
        PRIMARY KEY(job_id,generation),UNIQUE(job_id,generation,fact_id),{_scope_constraints('structural', 'fact_id')},
        CONSTRAINT fk_media_scan_structural_claim FOREIGN KEY(job_id,generation)
            REFERENCES public.media_scan_claims(job_id,generation) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT ck_media_scan_structural_result CHECK({CHECKS['structural_result']}))""",
    f"""CREATE TABLE public.media_scan_antivirus_results ({_scope()},generation smallint NOT NULL,
        observation_id uuid NOT NULL UNIQUE,outcome text NOT NULL,code text NOT NULL,
        received_at_us bigint NOT NULL,request_sha256 text NOT NULL,{_canonical('antivirus')},
        PRIMARY KEY(job_id,generation),UNIQUE(job_id,generation,observation_id),{_scope_constraints('antivirus', 'observation_id')},
        CONSTRAINT fk_media_scan_antivirus_claim FOREIGN KEY(job_id,generation)
            REFERENCES public.media_scan_claims(job_id,generation) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT fk_media_scan_antivirus_structural FOREIGN KEY(job_id,generation,observation_id)
            REFERENCES public.media_scan_structural_results(job_id,generation,fact_id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT ck_media_scan_antivirus_result CHECK({CHECKS['antivirus_result']}))""",
    f"""CREATE TABLE public.media_scan_projections ({_scope()},generation smallint NOT NULL,
        observation_id uuid NOT NULL,projection_id uuid NOT NULL UNIQUE,disposition text NOT NULL,
        projected_at_us bigint NOT NULL,retry_not_before_us bigint,{_canonical('projection')},
        PRIMARY KEY(job_id,generation),{_scope_constraints('projection', 'observation_id', 'projection_id')},
        CONSTRAINT fk_media_scan_projection_antivirus FOREIGN KEY(job_id,generation,observation_id)
            REFERENCES public.media_scan_antivirus_results(job_id,generation,observation_id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT ck_media_scan_projection_result CHECK({CHECKS['projection_result']}))""",
    "CREATE INDEX ix_media_scan_control_unsettled ON public.media_scan_controls(tenant_id,account_id,job_id) WHERE unsettled",
    "CREATE INDEX ix_media_scan_control_projection ON public.media_scan_controls(tenant_id,account_id,job_id) WHERE projection_pending",
)

FUNCTIONS = []


def _function(name, arguments, body, *, result="jsonb", invoker=False):
    types = ",".join(item.strip().split(" ", 1)[1] for item in arguments.split(",") if item.strip())
    signature = f"public.{name}({types})"
    security = "INVOKER" if invoker else "DEFINER"
    FUNCTIONS.append((signature, f"CREATE FUNCTION public.{name}({arguments}) RETURNS {result} "
        f"LANGUAGE plpgsql SECURITY {security} SET search_path=pg_catalog AS $$\n"
        f"#variable_conflict use_variable\n{body}\n$$"))


_function("media_scan_require_rc", "", """
BEGIN
    IF current_setting('transaction_isolation') IS DISTINCT FROM 'read committed'
        OR (SELECT array_agg(version_num::text ORDER BY version_num) FROM public.alembic_version) IS DISTINCT FROM ARRAY['0031']::text[] THEN
        RAISE EXCEPTION 'media_scan_schema_or_isolation' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_scan_now_us", "", """
BEGIN RETURN floor(extract(epoch FROM clock_timestamp())*1000000)::bigint; END""", result="bigint")

_function("media_scan_digest", "source_body jsonb", """
BEGIN RETURN encode(sha256(convert_to(public.storage_canonical_json_v1(source_body),'UTF8')),'hex'); END""", result="text")

_function("media_scan_operational", "", """
DECLARE d public.media_process_domain; db_oid bigint;
BEGIN
    -- Every public RPC retained the domain row before taking parent locks.
    SELECT * INTO d FROM public.media_process_domain WHERE singleton;
    SELECT oid::bigint INTO db_oid FROM pg_catalog.pg_database WHERE datname=current_database();
    RETURN coalesce(d.active AND d.database_oid=db_oid AND d.database_name=current_database()
        AND d.domain_id IS NOT NULL AND d.activation_epoch>0,false);
END""", result="boolean")

_function("media_scan_account_lock", "tenant_uuid uuid,account_uuid uuid", rf"""
BEGIN
    PERFORM public.media_scan_require_rc();
    IF tenant_uuid IS NULL OR account_uuid IS NULL OR tenant_uuid='{NIL}'::uuid OR account_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_scan_scope_invalid' USING ERRCODE='42501'; END IF;
    PERFORM id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_scan_not_found' USING ERRCODE='P0002'; END IF;
    -- Account-first. No path holding this global mutex locks a second account.
    PERFORM pg_catalog.pg_advisory_xact_lock(1836280113,31);
    -- Frozen0030 recovery takes domain before account. Do not wait here behind
    -- a queued domain writer while an existing domain reader needs our account.
    -- Retain this lock for the whole RPC transaction, before all parent locks.
    BEGIN
        PERFORM singleton FROM public.media_process_domain WHERE singleton FOR SHARE NOWAIT;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_scan_domain_missing' USING ERRCODE='23514'; END IF;
    EXCEPTION WHEN lock_not_available THEN
        RAISE EXCEPTION 'media_scan_domain_busy' USING ERRCODE='55P03';
    END;
    RETURN NULL;
END""")

_function("media_scan_job_lock", "tenant_uuid uuid,account_uuid uuid,job_uuid uuid", rf"""
DECLARE j public.media_scan_jobs;
BEGIN
    IF job_uuid IS NULL OR job_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_scan_scope_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO j FROM public.media_scan_jobs WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND id=job_uuid;
    IF j.id IS NULL THEN RAISE EXCEPTION 'media_scan_not_found' USING ERRCODE='P0002'; END IF;
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,j.conversation_id,j.upload_id);
    PERFORM job_id FROM public.media_scan_controls WHERE job_id=job_uuid FOR UPDATE;
    -- Facts are INSERT-only. Account/common mutex + control serialize their
    -- producers; do not grant UPDATE merely to take unnecessary fact row locks.
    RETURN NULL;
END""")

_function("media_scan_live", "job_uuid uuid,at_us bigint", """
DECLARE valid boolean;
BEGIN
    SELECT a.status NOT IN('deleting','deleted') AND j.state='pending' AND j.terminal_at IS NULL
        AND j.required_profile=1 AND u.required_profile=1 AND u.state='quarantined' AND u.version=2
        AND u.terminal_at IS NULL AND u.deleted_at IS NULL AND b.purged_at IS NULL
        AND b.ciphertext IS NOT NULL AND b.wrapped_dek IS NOT NULL
        AND (extract(epoch FROM j.scan_expires_at)*1000000)::bigint>at_us
        AND (extract(epoch FROM u.payload_expires_at)*1000000)::bigint>at_us
        AND b.plaintext_bytes=u.declared_bytes AND b.plaintext_sha256=u.plaintext_sha256
        AND b.declared_mime=u.declared_mime AND u.blob_id=b.blob_id
        AND ROW(j.tenant_id,j.account_id,j.conversation_id,j.upload_id)
            =ROW(u.tenant_id,u.account_id,u.conversation_id,u.id)
        INTO valid FROM public.media_scan_jobs j JOIN public.media_uploads u ON u.id=j.upload_id
        JOIN public.media_blobs b ON b.upload_id=u.id
        JOIN public.messenger_accounts a ON a.tenant_id=u.tenant_id AND a.id=u.account_id WHERE j.id=job_uuid;
    RETURN coalesce(valid,false);
END""", result="boolean")

_function("media_scan_fence", "job_uuid uuid,lease_generation bigint,at_us bigint", """
DECLARE valid boolean;
BEGIN
    SELECT c.generation=r.last_generation AND r.unsettled AND at_us<c.deadline_us
        AND ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.blob_id)
            =ROW(u.tenant_id,u.account_id,u.conversation_id,u.id,b.blob_id)
        AND ROW(c.upload_version,c.required_profile,c.byte_length,c.sha256,c.media_type)
            =ROW(u.version,j.required_profile,b.plaintext_bytes,b.plaintext_sha256,b.declared_mime)
        INTO valid FROM public.media_scan_claims c JOIN public.media_scan_controls r ON r.job_id=c.job_id
        JOIN public.media_scan_jobs j ON j.id=c.job_id JOIN public.media_uploads u ON u.id=c.upload_id
        JOIN public.media_blobs b ON b.blob_id=c.blob_id
        WHERE c.job_id=job_uuid AND c.generation=lease_generation;
    RETURN coalesce(valid,false) AND public.media_scan_live(job_uuid,at_us);
END""", result="boolean")

_function("media_scan_auth", "tenant_uuid uuid,account_uuid uuid,job_uuid uuid,worker_uuid uuid,lease_uuid uuid,lease_secret bytea,lease_generation bigint", rf"""
DECLARE c public.media_scan_claims;
BEGIN
    IF worker_uuid IS NULL OR lease_uuid IS NULL OR worker_uuid='{NIL}'::uuid OR lease_uuid='{NIL}'::uuid
        OR lease_secret IS NULL OR octet_length(lease_secret)<>32 OR lease_generation IS NULL OR lease_generation NOT BETWEEN 1 AND 3 THEN
        RAISE EXCEPTION 'media_scan_claim_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    IF c.job_id IS NULL OR ROW(c.tenant_id,c.account_id,c.worker_id,c.lease_id,c.secret_verifier)
        IS DISTINCT FROM ROW(tenant_uuid,account_uuid,worker_uuid,lease_uuid,sha256(lease_secret)) THEN
        RAISE EXCEPTION 'media_scan_claim_invalid' USING ERRCODE='42501'; END IF;
    RETURN NULL;
END""")

_function("media_scan_envelope", "table_name text,source_row jsonb", """
DECLARE envelope_kind text; payload jsonb;
BEGIN
    CASE table_name WHEN 'media_scan_claims' THEN envelope_kind:='claim';
        WHEN 'media_scan_structural_results' THEN envelope_kind:='structural';
        WHEN 'media_scan_antivirus_results' THEN envelope_kind:='antivirus';
        WHEN 'media_scan_projections' THEN envelope_kind:='projection';
        ELSE RAISE EXCEPTION 'media_scan_source_scope' USING ERRCODE='23514'; END CASE;
    payload:=source_row-ARRAY['tenant_id','account_id','conversation_id','upload_id','job_id','blob_id','generation','envelope','canonical_bytes'];
    IF envelope_kind='claim' THEN
        payload:=jsonb_set(payload,'{secret_verifier}',to_jsonb(encode((source_row->>'secret_verifier')::bytea,'hex')));
    END IF;
    RETURN jsonb_build_object('format_version',1,'kind',envelope_kind,'tenant_id',source_row->'tenant_id',
        'account_id',source_row->'account_id','conversation_id',source_row->'conversation_id',
        'upload_id',source_row->'upload_id','job_id',source_row->'job_id','blob_id',source_row->'blob_id',
        'generation',source_row->'generation','data',payload);
END""")

_function("media_scan_state", "job_uuid uuid", """
DECLARE c public.media_scan_claims; s public.media_scan_structural_results; p public.media_scan_projections;
    retry_us bigint; terminal_value boolean;
BEGIN
    SELECT * INTO c FROM public.media_scan_claims WHERE job_id=job_uuid ORDER BY generation DESC LIMIT 1;
    IF c.job_id IS NULL THEN RETURN NULL; END IF;
    SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=c.generation;
    SELECT * INTO p FROM public.media_scan_projections WHERE job_id=job_uuid AND generation=c.generation;
    IF s.job_id IS NULL THEN
        RETURN jsonb_build_object('last_generation',c.generation,'unsettled',true,'projection_pending',false,'terminal',false,'retry_not_before_us',NULL);
    ELSIF s.kind='observation' AND p.job_id IS NULL THEN
        RETURN jsonb_build_object('last_generation',c.generation,'unsettled',false,'projection_pending',true,'terminal',false,'retry_not_before_us',NULL);
    ELSIF s.kind='observation' THEN
        RETURN jsonb_build_object('last_generation',c.generation,'unsettled',false,'projection_pending',false,
            'terminal',p.disposition<>'retry_wait','retry_not_before_us',p.retry_not_before_us);
    END IF;
    retry_us:=s.received_at_us+CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END;
    terminal_value:=c.generation=3 OR s.code='object_superseded' OR retry_us>=c.quarantine_expires_us;
    RETURN jsonb_build_object('last_generation',c.generation,'unsettled',false,'projection_pending',false,
        'terminal',terminal_value,'retry_not_before_us',CASE WHEN terminal_value THEN NULL ELSE retry_us END);
END""")

_function("media_scan_refresh", "job_uuid uuid", """
DECLARE c public.media_scan_claims; state jsonb;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid ORDER BY generation DESC LIMIT 1;
    state:=public.media_scan_state(job_uuid);
    INSERT INTO public.media_scan_controls(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,
        last_generation,unsettled,projection_pending,terminal,retry_not_before_us)
        VALUES(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,
            (state->>'last_generation')::smallint,(state->>'unsettled')::boolean,(state->>'projection_pending')::boolean,
            (state->>'terminal')::boolean,(state->>'retry_not_before_us')::bigint)
        ON CONFLICT(job_id) DO UPDATE SET last_generation=EXCLUDED.last_generation,unsettled=EXCLUDED.unsettled,
            projection_pending=EXCLUDED.projection_pending,terminal=EXCLUDED.terminal,retry_not_before_us=EXCLUDED.retry_not_before_us;
    RETURN NULL;
END""")

_function("media_scan_structural_input", "job_uuid uuid,lease_generation bigint", """
DECLARE c public.media_scan_claims; s public.media_scan_structural_results;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO STRICT s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    RETURN jsonb_build_object('policy',s.policy,'outcome',s.outcome,'code',s.code,'media_type',c.media_type,'byte_length',c.byte_length,'sha256',c.sha256);
END""")

_function("media_scan_av_input", "job_uuid uuid,lease_generation bigint", """
DECLARE c public.media_scan_claims; a public.media_scan_antivirus_results;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO STRICT a FROM public.media_scan_antivirus_results WHERE job_id=job_uuid AND generation=lease_generation;
    RETURN jsonb_build_object('outcome',a.outcome,'code',a.code,'byte_length',c.byte_length,'sha256',c.sha256);
END""")

_function("media_scan_request_digest", "job_uuid uuid,lease_generation bigint,fact_uuid uuid,request_kind text,structural_result jsonb,antivirus_result jsonb,completion_code text", """
DECLARE c public.media_scan_claims; body jsonb;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    body:=jsonb_build_object('format_version',1,'kind',request_kind,'claim_request_id',c.request_id,'lease_id',c.lease_id,
        'secret_verifier',encode(c.secret_verifier,'hex'),'generation',c.generation,'job_id',c.job_id);
    IF request_kind='capture' THEN body:=body||jsonb_build_object('observation_id',fact_uuid,'structural',structural_result,'antivirus',antivirus_result);
    ELSIF request_kind='finish' THEN body:=body||jsonb_build_object('finish_id',fact_uuid,'completion_code',completion_code);
    ELSE RAISE EXCEPTION 'media_scan_source_scope' USING ERRCODE='23514'; END IF;
    RETURN public.media_scan_digest(body);
END""", result="text")

_function("media_scan_projection_expected", "job_uuid uuid,lease_generation bigint,at_us bigint", """
DECLARE c public.media_scan_claims; s public.media_scan_structural_results; u public.media_uploads;
    b public.media_blobs; j public.media_scan_jobs; retry_us bigint;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO STRICT s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=c.upload_id;
    SELECT * INTO STRICT b FROM public.media_blobs WHERE blob_id=c.blob_id;
    SELECT * INTO STRICT j FROM public.media_scan_jobs WHERE id=job_uuid;
    IF s.kind<>'observation' OR at_us<s.received_at_us THEN
        RAISE EXCEPTION 'media_scan_projection_invalid' USING ERRCODE='23514'; END IF;
    IF at_us>=c.quarantine_expires_us
        OR (u.terminal_at IS NOT NULL AND (extract(epoch FROM u.terminal_at)*1000000)::bigint<=at_us)
        OR (j.terminal_at IS NOT NULL AND (extract(epoch FROM j.terminal_at)*1000000)::bigint<=at_us)
        OR (b.purged_at IS NOT NULL AND (extract(epoch FROM b.purged_at)*1000000)::bigint<=at_us) THEN
        RETURN jsonb_build_object('disposition','superseded','retry_not_before_us',NULL);
    ELSIF s.outcome='rejected' THEN
        RETURN jsonb_build_object('disposition','rejected_structure','retry_not_before_us',NULL);
    END IF;
    retry_us:=s.received_at_us+CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END;
    IF c.generation<3 AND retry_us<c.quarantine_expires_us THEN
        RETURN jsonb_build_object('disposition','retry_wait','retry_not_before_us',retry_us);
    END IF;
    RETURN jsonb_build_object('disposition','failed_unconfirmed','retry_not_before_us',NULL);
END""")

_function("media_scan_verify_job", "job_uuid uuid", """
DECLARE j public.media_scan_jobs; u public.media_uploads; b public.media_blobs;
    r public.media_scan_controls; c public.media_scan_claims; s public.media_scan_structural_results;
    a public.media_scan_antivirus_results; p public.media_scan_projections; expected jsonb; item record;
    count_claims bigint; generation_value integer:=0; scanner_bytes bigint:=0; m bigint;
    prior_state jsonb; prior_settled_at_us bigint; retry_us bigint;
BEGIN
    SELECT * INTO j FROM public.media_scan_jobs WHERE id=job_uuid;
    IF j.id IS NULL THEN RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=j.upload_id;
    SELECT * INTO STRICT b FROM public.media_blobs WHERE upload_id=u.id;
    PERFORM public.media_verify_object(u.id);
    SELECT * INTO r FROM public.media_scan_controls WHERE job_id=job_uuid;
    SELECT count(*) INTO count_claims FROM public.media_scan_claims WHERE job_id=job_uuid;
    IF count_claims NOT BETWEEN 1 AND 3 OR r.job_id IS NULL THEN
        RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
    FOR c IN SELECT * FROM public.media_scan_claims WHERE job_id=job_uuid ORDER BY generation LOOP
        generation_value:=generation_value+1;
        IF c.generation<>generation_value OR ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id)
            IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.id,j.id,b.blob_id)
            OR ROW(c.upload_version,c.required_profile,c.byte_length,c.sha256,c.media_type)
                IS DISTINCT FROM ROW(2::bigint,j.required_profile,b.plaintext_bytes,b.plaintext_sha256,b.declared_mime)
            OR c.claimed_at_us<(extract(epoch FROM j.created_at)*1000000)::bigint
            OR (u.terminal_at IS NOT NULL AND (extract(epoch FROM u.terminal_at)*1000000)::bigint<=c.claimed_at_us)
            OR (u.deleted_at IS NOT NULL AND (extract(epoch FROM u.deleted_at)*1000000)::bigint<=c.claimed_at_us)
            OR (j.terminal_at IS NOT NULL AND (extract(epoch FROM j.terminal_at)*1000000)::bigint<=c.claimed_at_us)
            OR (b.purged_at IS NOT NULL AND (extract(epoch FROM b.purged_at)*1000000)::bigint<=c.claimed_at_us)
            OR c.quarantine_expires_us<>least((extract(epoch FROM j.scan_expires_at)*1000000)::bigint,
                (extract(epoch FROM u.payload_expires_at)*1000000)::bigint)
            OR c.quarantine_expires_us-c.claimed_at_us<35000000 THEN
            RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
        SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=c.generation;
        SELECT * INTO a FROM public.media_scan_antivirus_results WHERE job_id=job_uuid AND generation=c.generation;
        SELECT * INTO p FROM public.media_scan_projections WHERE job_id=job_uuid AND generation=c.generation;
        IF c.generation>1 THEN
            IF prior_state IS NULL OR (prior_state->>'terminal')::boolean
                OR (prior_state->>'unsettled')::boolean OR (prior_state->>'projection_pending')::boolean
                OR (prior_state->>'retry_not_before_us') IS NULL
                OR c.claimed_at_us<(prior_state->>'retry_not_before_us')::bigint
                OR prior_settled_at_us IS NULL OR c.claimed_at_us<prior_settled_at_us THEN
                RAISE EXCEPTION 'media_scan_retry_integrity' USING ERRCODE='23514'; END IF;
        END IF;
        IF s.job_id IS NULL THEN
            IF a.job_id IS NOT NULL OR p.job_id IS NOT NULL OR c.generation<>count_claims THEN
                RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
            prior_state:=jsonb_build_object('terminal',false,'unsettled',true,'projection_pending',false,'retry_not_before_us',NULL);
            prior_settled_at_us:=NULL;
        ELSE
            IF ROW(s.tenant_id,s.account_id,s.conversation_id,s.upload_id,s.blob_id)
                IS DISTINCT FROM ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.blob_id)
                OR s.received_at_us<c.claimed_at_us THEN
                RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
            IF s.kind='cleanup_only' THEN
                IF a.job_id IS NOT NULL OR p.job_id IS NOT NULL OR s.request_sha256 IS DISTINCT FROM
                    public.media_scan_request_digest(job_uuid,c.generation,s.fact_id,'finish',NULL,NULL,s.code) THEN
                    RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
                retry_us:=s.received_at_us+CASE c.generation WHEN 1 THEN 30000000 ELSE 60000000 END;
                prior_state:=jsonb_build_object('terminal',c.generation=3 OR s.code='object_superseded' OR retry_us>=c.quarantine_expires_us,
                    'unsettled',false,'projection_pending',false,'retry_not_before_us',retry_us);
                prior_settled_at_us:=s.received_at_us;
            ELSE
                IF a.job_id IS NULL OR s.received_at_us>=c.deadline_us
                    OR ROW(a.tenant_id,a.account_id,a.conversation_id,a.upload_id,a.blob_id,a.observation_id,a.received_at_us,a.request_sha256)
                    IS DISTINCT FROM ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.blob_id,s.fact_id,s.received_at_us,s.request_sha256)
                    OR s.request_sha256 IS DISTINCT FROM public.media_scan_request_digest(job_uuid,c.generation,s.fact_id,'capture',
                        public.media_scan_structural_input(job_uuid,c.generation),public.media_scan_av_input(job_uuid,c.generation),NULL)
                    OR EXISTS(SELECT 1 FROM public.media_scan_projections x WHERE x.job_id=job_uuid AND x.generation=c.generation AND x.observation_id<>s.fact_id) THEN
                    RAISE EXCEPTION 'media_scan_source_integrity' USING ERRCODE='23514'; END IF;
                -- A later delete/purge does not invalidate a historically valid capture.
                IF (u.terminal_at IS NOT NULL AND (extract(epoch FROM u.terminal_at)*1000000)::bigint<=s.received_at_us)
                    OR (u.deleted_at IS NOT NULL AND (extract(epoch FROM u.deleted_at)*1000000)::bigint<=s.received_at_us)
                    OR (j.terminal_at IS NOT NULL AND (extract(epoch FROM j.terminal_at)*1000000)::bigint<=s.received_at_us)
                    OR (b.purged_at IS NOT NULL AND (extract(epoch FROM b.purged_at)*1000000)::bigint<=s.received_at_us) THEN
                    RAISE EXCEPTION 'media_scan_capture_integrity' USING ERRCODE='23514'; END IF;
                IF p.job_id IS NULL THEN
                    IF c.generation<>count_claims THEN RAISE EXCEPTION 'media_scan_retry_integrity' USING ERRCODE='23514'; END IF;
                    prior_state:=jsonb_build_object('terminal',false,'unsettled',false,'projection_pending',true,'retry_not_before_us',NULL);
                    prior_settled_at_us:=NULL;
                ELSE
                    expected:=public.media_scan_projection_expected(job_uuid,c.generation,p.projected_at_us);
                    IF ROW(p.tenant_id,p.account_id,p.conversation_id,p.upload_id,p.blob_id,p.observation_id)
                        IS DISTINCT FROM ROW(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.blob_id,s.fact_id)
                        OR p.disposition IS DISTINCT FROM expected->>'disposition'
                        OR p.retry_not_before_us IS DISTINCT FROM (expected->>'retry_not_before_us')::bigint THEN
                        RAISE EXCEPTION 'media_scan_projection_integrity' USING ERRCODE='23514'; END IF;
                    prior_state:=jsonb_build_object('terminal',p.disposition<>'retry_wait','unsettled',false,
                        'projection_pending',false,'retry_not_before_us',p.retry_not_before_us);
                    prior_settled_at_us:=p.projected_at_us;
                END IF;
            END IF;
        END IF;
    END LOOP;
    FOR item IN
        SELECT 'media_scan_claims'::text AS table_name,to_jsonb(x) AS source_row FROM public.media_scan_claims x WHERE x.job_id=job_uuid
        UNION ALL SELECT 'media_scan_structural_results',to_jsonb(x) FROM public.media_scan_structural_results x WHERE x.job_id=job_uuid
        UNION ALL SELECT 'media_scan_antivirus_results',to_jsonb(x) FROM public.media_scan_antivirus_results x WHERE x.job_id=job_uuid
        UNION ALL SELECT 'media_scan_projections',to_jsonb(x) FROM public.media_scan_projections x WHERE x.job_id=job_uuid
    LOOP
        expected:=public.media_scan_envelope(item.table_name,item.source_row);
        IF item.source_row->'envelope' IS DISTINCT FROM expected
            OR (item.source_row->>'canonical_bytes')::bigint IS DISTINCT FROM octet_length(public.storage_canonical_json_v1(expected))
            OR (item.source_row->>'canonical_bytes')::bigint NOT BETWEEN 1 AND 2048 THEN
            RAISE EXCEPTION 'media_scan_canonical_integrity' USING ERRCODE='23514'; END IF;
        scanner_bytes:=scanner_bytes+(item.source_row->>'canonical_bytes')::bigint;
    END LOOP;
    SELECT coalesce(sum(canonical_bytes),0) INTO m FROM public.media_metadata_slots WHERE upload_id=u.id;
    IF scanner_bytes>24576 OR m>16384 OR m+scanner_bytes>40960 OR 8*2048+12*2048>65536
        OR NOT EXISTS(SELECT 1 FROM public.media_storage_allocations WHERE upload_id=u.id AND metadata_reserved+metadata_retained=65536)
        OR NOT EXISTS(SELECT 1 FROM public.media_storage_measurements WHERE upload_id=u.id AND metadata_reserved+metadata_retained=65536) THEN
        RAISE EXCEPTION 'media_scan_prepaid_integrity' USING ERRCODE='23514'; END IF;
    expected:=public.media_scan_state(job_uuid);
    IF ROW(r.tenant_id,r.account_id,r.conversation_id,r.upload_id,r.blob_id)
        IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.id,b.blob_id)
        OR (to_jsonb(r)-ARRAY['tenant_id','account_id','conversation_id','upload_id','job_id','blob_id']) IS DISTINCT FROM expected
        OR (SELECT count(*) FROM public.media_scan_controls WHERE unsettled)>2
        OR (SELECT count(*) FROM public.media_scan_controls WHERE tenant_id=u.tenant_id AND account_id=u.account_id AND unsettled)>1 THEN
        RAISE EXCEPTION 'media_scan_control_integrity' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_scan_protected_guard", "", """
BEGIN
    IF current_user<>'messenger_media_storage_owner' OR TG_RELID NOT IN('public.media_scan_controls'::regclass,'public.media_scan_claims'::regclass,
        'public.media_scan_structural_results'::regclass,'public.media_scan_antivirus_results'::regclass,'public.media_scan_projections'::regclass) OR TG_OP='DELETE' THEN
        RAISE EXCEPTION 'media_scan_protected' USING ERRCODE='42501'; END IF;
    IF TG_OP='UPDATE' THEN
        IF TG_TABLE_NAME<>'media_scan_controls' OR ROW(NEW.tenant_id,NEW.account_id,NEW.conversation_id,NEW.upload_id,NEW.job_id,NEW.blob_id)
            IS DISTINCT FROM ROW(OLD.tenant_id,OLD.account_id,OLD.conversation_id,OLD.upload_id,OLD.job_id,OLD.blob_id) THEN
            RAISE EXCEPTION 'media_scan_immutable' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME<>'media_scan_controls' THEN
        NEW.envelope:=public.media_scan_envelope(TG_TABLE_NAME,to_jsonb(NEW));
        NEW.canonical_bytes:=octet_length(public.storage_canonical_json_v1(NEW.envelope));
        IF NEW.canonical_bytes>2048 THEN RAISE EXCEPTION 'media_scan_cell_bound' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END""", result="trigger", invoker=True)

_function("media_scan_equal_guard", "", """
BEGIN
    IF TG_RELID NOT IN('public.media_scan_controls'::regclass,'public.media_scan_claims'::regclass,'public.media_scan_structural_results'::regclass,
        'public.media_scan_antivirus_results'::regclass,'public.media_scan_projections'::regclass) THEN
        RAISE EXCEPTION 'media_scan_trigger_scope' USING ERRCODE='42501'; END IF;
    PERFORM public.media_scan_verify_job(NEW.job_id);
    RETURN NULL;
END""", result="trigger")

_function("media_scan_claim_receipt", "job_uuid uuid,lease_generation bigint,admissible_value boolean", """
DECLARE c public.media_scan_claims;
BEGIN
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    RETURN (to_jsonb(c)-ARRAY['secret_verifier','envelope','canonical_bytes'])||jsonb_build_object(
        'server_now_us',public.media_scan_now_us(),'admissible',admissible_value);
END""")

_function("media_scan_reference", "job_uuid uuid,lease_generation bigint", """
DECLARE s public.media_scan_structural_results;
BEGIN
    SELECT * INTO STRICT s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    IF s.kind<>'observation' THEN RAISE EXCEPTION 'media_scan_observation_absent' USING ERRCODE='P0002'; END IF;
    RETURN jsonb_build_object('tenant_id',s.tenant_id,'account_id',s.account_id,'job_id',s.job_id,
        'generation',s.generation,'observation_id',s.fact_id,'request_digest',s.request_sha256);
END""")

_function("media_scan_capture_receipt", "job_uuid uuid,lease_generation bigint,replay_value boolean", """
DECLARE s public.media_scan_structural_results;
BEGIN
    SELECT * INTO STRICT s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    RETURN jsonb_build_object('reference',public.media_scan_reference(job_uuid,lease_generation),
        'received_at_us',s.received_at_us,'replay',replay_value);
END""")

_function("media_scan_projection_receipt", "job_uuid uuid,lease_generation bigint,replay_value boolean", """
DECLARE p public.media_scan_projections;
BEGIN
    SELECT * INTO STRICT p FROM public.media_scan_projections WHERE job_id=job_uuid AND generation=lease_generation;
    RETURN jsonb_build_object('reference',public.media_scan_reference(job_uuid,lease_generation),
        'projection_id',p.projection_id,'disposition',p.disposition,'projected_at_us',p.projected_at_us,
        'retry_not_before_us',p.retry_not_before_us,'replay',replay_value);
END""")

_SCOPE = "tenant_uuid uuid,account_uuid uuid,job_uuid uuid"
_AUTH = _SCOPE + ",worker_uuid uuid,lease_uuid uuid,lease_secret bytea,lease_generation bigint"

_function("media_scan_discover", "tenant_uuid uuid,account_uuid uuid,purpose text,after_created_at timestamptz,after_job_uuid uuid,maximum integer", rf"""
DECLARE item record; now_us bigint;
BEGIN
    IF purpose IS NULL OR purpose NOT IN('claim','project') OR maximum IS DISTINCT FROM 1
        OR (after_created_at IS NULL)<>(after_job_uuid IS NULL)
        OR (after_created_at IS NOT NULL AND NOT isfinite(after_created_at))
        OR after_job_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_scan_cursor_invalid' USING ERRCODE='23514'; END IF;
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    IF purpose='project' THEN
        SELECT j.id,j.created_at,c.last_generation INTO item FROM public.media_scan_controls c
            JOIN public.media_scan_jobs j ON j.id=c.job_id
            WHERE c.tenant_id=tenant_uuid AND c.account_id=account_uuid AND c.projection_pending
                AND (after_job_uuid IS NULL OR (j.created_at,j.id)>(after_created_at,after_job_uuid))
            ORDER BY j.created_at,j.id LIMIT 1;
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN jsonb_build_object('created_at',item.created_at,'reference',public.media_scan_reference(item.id,item.last_generation));
    END IF;
    IF NOT public.media_scan_operational() THEN RETURN NULL; END IF;
    now_us:=public.media_scan_now_us();
    SELECT j.id,j.created_at INTO item FROM public.media_scan_jobs j
        LEFT JOIN public.media_scan_controls c ON c.job_id=j.id
        WHERE j.tenant_id=tenant_uuid AND j.account_id=account_uuid
            AND (after_job_uuid IS NULL OR (j.created_at,j.id)>(after_created_at,after_job_uuid))
            AND (c.job_id IS NULL OR (NOT c.unsettled AND NOT c.projection_pending AND NOT c.terminal
                AND c.last_generation<3 AND c.retry_not_before_us<=now_us))
            AND public.media_scan_live(j.id,now_us)
            AND (extract(epoch FROM j.scan_expires_at)*1000000)::bigint-now_us>=35000000
        ORDER BY j.created_at,j.id LIMIT 1;
    IF NOT FOUND THEN RETURN NULL; END IF;
    RETURN jsonb_build_object('job_id',item.id,'created_at',item.created_at);
END""")

_function("media_scan_claim", _SCOPE+",worker_uuid uuid,request_uuid uuid,lease_uuid uuid,lease_secret bytea,lookup_only boolean", rf"""
DECLARE c public.media_scan_claims; r public.media_scan_controls; j public.media_scan_jobs;
    u public.media_uploads; b public.media_blobs; now_us bigint; expiry_us bigint; next_generation smallint; can_use boolean;
BEGIN
    IF lookup_only IS NULL OR worker_uuid IS NULL OR request_uuid IS NULL OR lease_uuid IS NULL
        OR worker_uuid='{NIL}'::uuid OR request_uuid='{NIL}'::uuid OR lease_uuid='{NIL}'::uuid
        OR lease_secret IS NULL OR octet_length(lease_secret)<>32 THEN
        RAISE EXCEPTION 'media_scan_claim_invalid' USING ERRCODE='42501'; END IF;
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    SELECT * INTO c FROM public.media_scan_claims WHERE request_id=request_uuid;
    IF c.job_id IS NOT NULL THEN
        IF ROW(c.tenant_id,c.account_id,c.job_id,c.worker_id,c.lease_id,c.secret_verifier)
            IS DISTINCT FROM ROW(tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,sha256(lease_secret)) THEN
            RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
        can_use:=false;
        IF NOT lookup_only AND public.media_scan_operational() THEN
            now_us:=public.media_scan_now_us();
            can_use:=public.media_scan_fence(job_uuid,c.generation,now_us)
                AND NOT EXISTS(SELECT 1 FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=c.generation);
        END IF;
        RETURN public.media_scan_claim_receipt(job_uuid,c.generation,can_use);
    END IF;
    IF lookup_only THEN RETURN NULL; END IF;
    IF EXISTS(SELECT 1 FROM public.media_scan_claims WHERE lease_id=lease_uuid) THEN
        RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
    IF NOT public.media_scan_operational() THEN RAISE EXCEPTION 'media_scan_domain_unready' USING ERRCODE='23514'; END IF;
    now_us:=public.media_scan_now_us();
    IF NOT public.media_scan_live(job_uuid,now_us) THEN RAISE EXCEPTION 'media_scan_stale' USING ERRCODE='23514'; END IF;
    SELECT * INTO r FROM public.media_scan_controls WHERE job_id=job_uuid;
    IF r.job_id IS NOT NULL AND (r.unsettled OR r.projection_pending OR r.terminal OR r.last_generation>=3
        OR r.retry_not_before_us IS NULL OR r.retry_not_before_us>now_us) THEN RETURN NULL; END IF;
    IF r.job_id IS NOT NULL AND now_us<coalesce(
        (SELECT p.projected_at_us FROM public.media_scan_projections p WHERE p.job_id=job_uuid AND p.generation=r.last_generation),
        (SELECT s.received_at_us FROM public.media_scan_structural_results s WHERE s.job_id=job_uuid AND s.generation=r.last_generation)) THEN
        RETURN NULL; END IF;
    IF (SELECT count(*) FROM public.media_scan_controls WHERE unsettled)>=2
        OR EXISTS(SELECT 1 FROM public.media_scan_controls WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND unsettled) THEN
        RETURN NULL; END IF;
    SELECT * INTO STRICT j FROM public.media_scan_jobs WHERE id=job_uuid;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=j.upload_id;
    SELECT * INTO STRICT b FROM public.media_blobs WHERE upload_id=u.id;
    expiry_us:=least((extract(epoch FROM j.scan_expires_at)*1000000)::bigint,(extract(epoch FROM u.payload_expires_at)*1000000)::bigint);
    IF expiry_us-now_us<35000000 THEN RETURN NULL; END IF;
    next_generation:=coalesce(r.last_generation,0)+1;
    INSERT INTO public.media_scan_claims(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,generation,
        worker_id,request_id,lease_id,secret_verifier,upload_version,required_profile,byte_length,sha256,media_type,
        claimed_at_us,deadline_us,quarantine_expires_us,envelope,canonical_bytes)
        VALUES(tenant_uuid,account_uuid,u.conversation_id,u.id,j.id,b.blob_id,next_generation,worker_uuid,request_uuid,
            lease_uuid,sha256(lease_secret),u.version,j.required_profile,b.plaintext_bytes,b.plaintext_sha256,b.declared_mime,
            now_us,least(now_us+45000000,expiry_us),expiry_us,'{{}}'::jsonb,1);
    PERFORM public.media_scan_refresh(job_uuid);
    PERFORM public.media_scan_verify_job(job_uuid);
    RETURN public.media_scan_claim_receipt(job_uuid,next_generation,true);
END""")

_function("media_scan_read_envelope", _AUTH, """
DECLARE c public.media_scan_claims; b public.media_blobs; now_us bigint;
BEGIN
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    PERFORM public.media_scan_auth(tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation);
    IF NOT public.media_scan_operational() THEN RAISE EXCEPTION 'media_scan_domain_unready' USING ERRCODE='23514'; END IF;
    SELECT sc.* INTO STRICT c FROM public.media_scan_claims sc WHERE sc.job_id=job_uuid AND sc.generation=lease_generation;
    now_us:=public.media_scan_now_us();
    IF NOT public.media_scan_fence(job_uuid,lease_generation,now_us)
        OR EXISTS(SELECT 1 FROM public.media_scan_structural_results sr WHERE sr.job_id=job_uuid AND sr.generation=lease_generation) THEN
        RAISE EXCEPTION 'media_scan_stale' USING ERRCODE='23514'; END IF;
    SELECT sb.* INTO STRICT b FROM public.media_blobs sb WHERE sb.blob_id=c.blob_id;
    RETURN QUERY SELECT c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,
        c.upload_version,c.required_profile,c.byte_length,c.sha256,c.media_type,b.ciphertext,b.payload_nonce,
        b.wrapped_dek,b.wrap_nonce,b.key_id,b.aad_version,b.wrap_version,c.deadline_us,now_us;
END""", result="TABLE(tenant_id uuid,account_id uuid,conversation_id uuid,upload_id uuid,job_id uuid,blob_id uuid,upload_version bigint,required_profile integer,byte_length bigint,sha256 text,media_type text,ciphertext bytea,payload_nonce bytea,wrapped_dek bytea,wrap_nonce bytea,key_id text,aad_version integer,wrap_version bigint,deadline_us bigint,server_now_us bigint)")

_REF = _SCOPE+",lease_generation bigint,observation_uuid uuid,request_sha256 text"

_function("media_scan_validate_reference", "lease_generation bigint,observation_uuid uuid,request_sha256 text", rf"""
BEGIN
    IF lease_generation IS NULL OR lease_generation NOT BETWEEN 1 AND 3 OR observation_uuid IS NULL
        OR observation_uuid='{NIL}'::uuid OR request_sha256 IS NULL OR request_sha256 !~ '^[0-9a-f]{{64}}$' THEN
        RAISE EXCEPTION 'media_scan_reference_invalid' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_scan_find_observation", _REF, """
DECLARE s public.media_scan_structural_results; projection jsonb;
BEGIN
    PERFORM public.media_scan_validate_reference(lease_generation,observation_uuid,request_sha256);
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    IF s.job_id IS NULL OR s.kind='cleanup_only' THEN RETURN NULL; END IF;
    IF s.fact_id IS DISTINCT FROM observation_uuid OR s.request_sha256 IS DISTINCT FROM request_sha256 THEN
        RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
    IF EXISTS(SELECT 1 FROM public.media_scan_projections WHERE job_id=job_uuid AND generation=lease_generation) THEN
        projection:=public.media_scan_projection_receipt(job_uuid,lease_generation,true); END IF;
    RETURN public.media_scan_capture_receipt(job_uuid,lease_generation,true)||jsonb_build_object('projection',projection);
END""")

_function("media_scan_capture", _AUTH+",observation_uuid uuid,request_sha256 text,structural_result jsonb,antivirus_result jsonb", rf"""
DECLARE c public.media_scan_claims; s public.media_scan_structural_results; now_us bigint; digest_value text;
BEGIN
    IF observation_uuid IS NULL OR observation_uuid='{NIL}'::uuid OR request_sha256 IS NULL
        OR request_sha256 !~ '^[0-9a-f]{{64}}$' OR jsonb_typeof(structural_result) IS DISTINCT FROM 'object'
        OR jsonb_typeof(antivirus_result) IS DISTINCT FROM 'object'
        OR octet_length(structural_result::text)>2048 OR octet_length(antivirus_result::text)>2048
        OR ARRAY(SELECT jsonb_object_keys(structural_result) ORDER BY 1) IS DISTINCT FROM ARRAY['byte_length','code','media_type','outcome','policy','sha256']::text[]
        OR ARRAY(SELECT jsonb_object_keys(antivirus_result) ORDER BY 1) IS DISTINCT FROM ARRAY['byte_length','code','outcome','sha256']::text[] THEN
        RAISE EXCEPTION 'media_scan_observation_invalid' USING ERRCODE='23514'; END IF;
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    PERFORM public.media_scan_auth(tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation);
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    IF structural_result IS DISTINCT FROM jsonb_build_object('policy','m1-structural-v1','outcome',structural_result->>'outcome',
            'code',structural_result->>'code','media_type',c.media_type,'byte_length',c.byte_length,'sha256',c.sha256)
        OR antivirus_result IS DISTINCT FROM jsonb_build_object('outcome','not_run','code','av_gate_closed','byte_length',c.byte_length,'sha256',c.sha256) THEN
        RAISE EXCEPTION 'media_scan_observation_invalid' USING ERRCODE='23514'; END IF;
    digest_value:=public.media_scan_request_digest(job_uuid,lease_generation,observation_uuid,'capture',structural_result,antivirus_result,NULL);
    IF digest_value IS DISTINCT FROM request_sha256 THEN RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
    SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    IF s.job_id IS NOT NULL THEN
        IF s.kind<>'observation' OR s.fact_id<>observation_uuid OR s.request_sha256<>request_sha256
            OR structural_result IS DISTINCT FROM public.media_scan_structural_input(job_uuid,lease_generation)
            OR antivirus_result IS DISTINCT FROM public.media_scan_av_input(job_uuid,lease_generation) THEN
            RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
        RETURN public.media_scan_capture_receipt(job_uuid,lease_generation,true);
    END IF;
    IF NOT public.media_scan_operational() THEN RAISE EXCEPTION 'media_scan_domain_unready' USING ERRCODE='23514'; END IF;
    now_us:=public.media_scan_now_us();
    IF NOT public.media_scan_fence(job_uuid,lease_generation,now_us)
        OR NOT EXISTS(SELECT 1 FROM public.media_scan_controls WHERE job_id=job_uuid AND unsettled AND last_generation=lease_generation) THEN
        RAISE EXCEPTION 'media_scan_stale' USING ERRCODE='23514'; END IF;
    INSERT INTO public.media_scan_structural_results(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,generation,
        fact_id,kind,policy,outcome,code,received_at_us,request_sha256,envelope,canonical_bytes)
        VALUES(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,c.generation,observation_uuid,'observation',
            structural_result->>'policy',structural_result->>'outcome',structural_result->>'code',now_us,request_sha256,'{{}}'::jsonb,1);
    INSERT INTO public.media_scan_antivirus_results(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,generation,
        observation_id,outcome,code,received_at_us,request_sha256,envelope,canonical_bytes)
        VALUES(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,c.generation,observation_uuid,
            'not_run','av_gate_closed',now_us,request_sha256,'{{}}'::jsonb,1);
    PERFORM public.media_scan_refresh(job_uuid);
    PERFORM public.media_scan_verify_job(job_uuid);
    RETURN public.media_scan_capture_receipt(job_uuid,lease_generation,false);
END""")

_function("media_scan_finish", _AUTH+",finish_uuid uuid,completion_code text", rf"""
DECLARE c public.media_scan_claims; s public.media_scan_structural_results; now_us bigint; digest_value text;
BEGIN
    IF finish_uuid IS NULL OR finish_uuid='{NIL}'::uuid OR completion_code IS NULL OR completion_code NOT IN({_literals(CLEANUP_CODES)}) THEN
        RAISE EXCEPTION 'media_scan_finish_invalid' USING ERRCODE='23514'; END IF;
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    PERFORM public.media_scan_auth(tenant_uuid,account_uuid,job_uuid,worker_uuid,lease_uuid,lease_secret,lease_generation);
    SELECT * INTO STRICT c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    IF s.job_id IS NOT NULL THEN
        IF s.kind='observation' THEN RETURN jsonb_build_object('already_settled',true); END IF;
        IF s.fact_id IS DISTINCT FROM finish_uuid OR s.code IS DISTINCT FROM completion_code THEN
            RAISE EXCEPTION 'media_scan_request_conflict' USING ERRCODE='23514'; END IF;
        RETURN jsonb_build_object('finished',true,'finish_id',s.fact_id,'received_at_us',s.received_at_us,'replay',true);
    END IF;
    -- Trusted exact owner asserts its own I/O physically settled. No TTL/death inference.
    now_us:=public.media_scan_now_us();
    digest_value:=public.media_scan_request_digest(job_uuid,lease_generation,finish_uuid,'finish',NULL,NULL,completion_code);
    INSERT INTO public.media_scan_structural_results(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,generation,
        fact_id,kind,policy,outcome,code,received_at_us,request_sha256,envelope,canonical_bytes)
        VALUES(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,c.generation,finish_uuid,'cleanup_only',NULL,NULL,
            completion_code,now_us,digest_value,'{{}}'::jsonb,1);
    PERFORM public.media_scan_refresh(job_uuid);
    PERFORM public.media_scan_verify_job(job_uuid);
    RETURN jsonb_build_object('finished',true,'finish_id',finish_uuid,'received_at_us',now_us,'replay',false);
END""")

_function("media_scan_project", _REF, """
DECLARE c public.media_scan_claims; s public.media_scan_structural_results; expected jsonb; now_us bigint;
BEGIN
    PERFORM public.media_scan_validate_reference(lease_generation,observation_uuid,request_sha256);
    PERFORM public.media_scan_account_lock(tenant_uuid,account_uuid);
    PERFORM public.media_scan_job_lock(tenant_uuid,account_uuid,job_uuid);
    SELECT * INTO c FROM public.media_scan_claims WHERE job_id=job_uuid AND generation=lease_generation;
    SELECT * INTO s FROM public.media_scan_structural_results WHERE job_id=job_uuid AND generation=lease_generation;
    IF c.job_id IS NULL OR s.job_id IS NULL OR s.kind<>'observation' OR s.fact_id IS DISTINCT FROM observation_uuid
        OR s.request_sha256 IS DISTINCT FROM request_sha256 THEN
        RAISE EXCEPTION 'media_scan_observation_absent' USING ERRCODE='P0002'; END IF;
    IF EXISTS(SELECT 1 FROM public.media_scan_projections WHERE job_id=job_uuid AND generation=lease_generation) THEN
        RETURN public.media_scan_projection_receipt(job_uuid,lease_generation,true); END IF;
    now_us:=public.media_scan_now_us();
    expected:=public.media_scan_projection_expected(job_uuid,lease_generation,now_us);
    INSERT INTO public.media_scan_projections(tenant_id,account_id,conversation_id,upload_id,job_id,blob_id,generation,
        observation_id,projection_id,disposition,projected_at_us,retry_not_before_us,envelope,canonical_bytes)
        VALUES(c.tenant_id,c.account_id,c.conversation_id,c.upload_id,c.job_id,c.blob_id,c.generation,observation_uuid,
            pg_catalog.gen_random_uuid(),expected->>'disposition',now_us,(expected->>'retry_not_before_us')::bigint,'{}'::jsonb,1);
    PERFORM public.media_scan_refresh(job_uuid);
    PERFORM public.media_scan_verify_job(job_uuid);
    RETURN public.media_scan_projection_receipt(job_uuid,lease_generation,false);
END""")

SCANNER_NAMES = ("media_scan_discover", "media_scan_claim", "media_scan_read_envelope",
                 "media_scan_find_observation", "media_scan_capture", "media_scan_finish", "media_scan_project")
FUNCTION_SQL = tuple(statement for _, statement in FUNCTIONS)
FUNCTION_SIGNATURES = tuple(signature for signature, _ in FUNCTIONS)
SCANNER_SIGNATURES = tuple(signature for signature in FUNCTION_SIGNATURES
                           if signature.split("(", 1)[0].split(".")[-1] in SCANNER_NAMES)
TRIGGER_SQL = (
    *(f"CREATE TRIGGER media_scan_protected_guard BEFORE INSERT OR UPDATE OR DELETE ON public.{table} "
      "FOR EACH ROW EXECUTE FUNCTION public.media_scan_protected_guard()" for table in TABLES),
    *(f"CREATE CONSTRAINT TRIGGER media_scan_equal_guard AFTER INSERT OR UPDATE ON public.{table} "
      "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.media_scan_equal_guard()" for table in TABLES),
)

# Migration caller must independently establish a pristine role and pin the whole
# old/new catalogue. These are literal authority statements, not a migration.
ROLE_SQL = """CREATE ROLE messenger_media_scanner NOLOGIN NOINHERIT NOSUPERUSER
NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"""
REVISION_SECURITY_SQL = (
    # New additive0031 column capability for the definer's exact-head check.
    # Scanner receives no direct revision/table capability. The0031 catalogue
    # must explicitly pin this grant; no historical checker/pin is changed.
    "GRANT SELECT(version_num) ON public.alembic_version TO messenger_media_storage_owner",
)
TABLE_SECURITY_SQL = tuple(statement for table in TABLES for statement in (
    f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY",
    f"ALTER TABLE public.{table} FORCE ROW LEVEL SECURITY",
    f"REVOKE ALL ON public.{table} FROM PUBLIC,messenger_media_scanner,messenger_runtime,messenger_identity,"
    "messenger_billing_fake,messenger_billing_ingress,messenger_inbox_maintenance,messenger_inbox_realtime_maintenance,"
    "messenger_media_maintenance,messenger_media_supervisor,messenger_media_storage_owner",
    f"GRANT SELECT,INSERT{',UPDATE' if table == 'media_scan_controls' else ''} ON public.{table} TO messenger_media_storage_owner",
    f"CREATE POLICY media_scan_owner ON public.{table} TO messenger_media_storage_owner USING(true) WITH CHECK(true)",
))
FUNCTION_SECURITY_SQL = tuple(statement for signature in FUNCTION_SIGNATURES for statement in (
    f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC,messenger_media_scanner,messenger_runtime,messenger_identity,"
    "messenger_billing_fake,messenger_billing_ingress,messenger_inbox_maintenance,messenger_inbox_realtime_maintenance,"
    "messenger_media_maintenance,messenger_media_supervisor",
    f"ALTER FUNCTION {signature} OWNER TO messenger_media_storage_owner",
)) + tuple(f"GRANT EXECUTE ON FUNCTION {signature} TO messenger_media_scanner" for signature in SCANNER_SIGNATURES) + (
    "GRANT USAGE ON SCHEMA public TO messenger_media_scanner",
)
