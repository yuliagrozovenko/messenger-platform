"""Immutable0029 quarantine SQL snapshot; no DDL runs at import.

All mutation entry points are finite capabilities. There is deliberately no
ciphertext-read, ready, scanner-claim, verdict or download capability here.
"""

OWNER_ROLE = "messenger_media_storage_owner"
MAINTENANCE_ROLE = "messenger_media_maintenance"
TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots",
    "media_storage_admissions", "media_storage_allocations", "media_storage_measurements",
    "media_source_usage", "media_tenant_usage", "media_account_usage",
    "media_receive_controls", "media_receive_sessions")
SOURCE_TABLES = ("media_uploads", "media_blobs", "media_scan_jobs", "media_metadata_slots", "media_receive_controls")
DIMENSIONS = ("payload_reserved", "payload_retained", "metadata_reserved", "metadata_retained",
    "objects", "pending", "jobs", "receives")
PUBLIC_LOCK_TABLES = ("messenger_accounts", "conversations", "memberships")
SLOT_NUMBERS = (1, 2, 3, 4, 5, 21, 22, 23)
MEDIA_USAGE_CHECK = ("inbox_measured_bytes>=0 AND inbox_measured_notes>=0 AND inbox_measured_revisions>=0 "
    "AND inbox_measured_mentions>=0 AND inbox_measured_markers>=0 AND inbox_measured_labels>=0 "
    "AND inbox_measured_saved_replies>=0 AND inbox_measured_changes>=0 "
    "AND media_payload_reserved_bytes>=0 AND media_payload_retained_bytes>=0 "
    "AND media_metadata_reserved_bytes>=0 AND media_metadata_retained_bytes>=0 "
    "AND prepared_xid BETWEEN 0 AND 18446744073709551615 AND policy_version=1 AND isfinite(updated_at)")


def _scope():
    return "tenant_id uuid NOT NULL, account_id uuid NOT NULL, conversation_id uuid NOT NULL, upload_id uuid NOT NULL"


def _upload_fk(name):
    return (f"CONSTRAINT {name} FOREIGN KEY(tenant_id,account_id,conversation_id,upload_id) "
        "REFERENCES public.media_uploads(tenant_id,account_id,conversation_id,id) DEFERRABLE INITIALLY DEFERRED")


def _dimensions():
    return ",".join(f"{name} bigint NOT NULL DEFAULT 0" for name in DIMENSIONS)


def _dimension_check():
    return " AND ".join(f"{name}>=0" for name in DIMENSIONS)


SCHEMA_SQL = (
    """CREATE TABLE public.media_storage_admissions (
        tenant_id uuid NOT NULL REFERENCES public.workspaces(id),account_id uuid NOT NULL,conversation_id uuid NOT NULL,
        upload_id uuid PRIMARY KEY,declared_bytes bigint NOT NULL,metadata_budget bigint NOT NULL,
        admitted_xid numeric(20,0) NOT NULL,admitted_at timestamptz NOT NULL,
        subscription_id uuid NOT NULL,period_id uuid NOT NULL,cap_bytes bigint NOT NULL,occupied_before bigint NOT NULL,
        UNIQUE(tenant_id,account_id,conversation_id,upload_id),
        CONSTRAINT fk_media_admission_conversation FOREIGN KEY(tenant_id,account_id,conversation_id)
            REFERENCES public.conversations(tenant_id,account_id,id),
        CONSTRAINT fk_media_admission_subscription FOREIGN KEY(tenant_id,subscription_id)
            REFERENCES public.billing_subscriptions(tenant_id,id),
        CONSTRAINT fk_media_admission_period FOREIGN KEY(tenant_id,subscription_id,period_id)
            REFERENCES public.billing_periods(tenant_id,subscription_id,id),
        CONSTRAINT ck_media_admission CHECK(declared_bytes BETWEEN 1 AND 2097152 AND metadata_budget=65536
            AND admitted_xid BETWEEN 1 AND 18446744073709551615 AND isfinite(admitted_at)
            AND cap_bytes>=0 AND occupied_before>=0 AND occupied_before::numeric+declared_bytes+metadata_budget<=cap_bytes))""",
    """CREATE TABLE public.media_uploads (
        id uuid PRIMARY KEY,tenant_id uuid NOT NULL REFERENCES public.workspaces(id),account_id uuid NOT NULL,
        conversation_id uuid NOT NULL,blob_id uuid NOT NULL UNIQUE,ticket_id uuid NOT NULL UNIQUE,
        actor jsonb NOT NULL,uploader_user_id uuid NOT NULL,uploader_membership_id uuid NOT NULL,uploader_session_id uuid NOT NULL,
        idempotency_key text NOT NULL,request_hash text NOT NULL,declared_bytes bigint NOT NULL,
        plaintext_sha256 text NOT NULL,declared_mime text NOT NULL,display_filename text NOT NULL,
        required_profile integer NOT NULL DEFAULT 1,created_at timestamptz NOT NULL,intent_expires_at timestamptz NOT NULL,
        payload_expires_at timestamptz NOT NULL,state text NOT NULL DEFAULT 'reserved',version bigint NOT NULL DEFAULT 1,
        committed_at timestamptz,terminal_at timestamptz,terminal_reason text,terminal_version bigint,
        deleted_at timestamptz,delete_actor jsonb,delete_key text,delete_hash text,delete_version bigint,
        synthetic boolean NOT NULL,
        UNIQUE(tenant_id,account_id,conversation_id,id),
        UNIQUE(tenant_id,account_id,conversation_id,uploader_user_id,uploader_membership_id,uploader_session_id,idempotency_key),
        CONSTRAINT fk_media_upload_admission FOREIGN KEY(tenant_id,account_id,conversation_id,id)
            REFERENCES public.media_storage_admissions(tenant_id,account_id,conversation_id,upload_id),
        CONSTRAINT fk_media_upload_conversation FOREIGN KEY(tenant_id,account_id,conversation_id)
            REFERENCES public.conversations(tenant_id,account_id,id),
        CONSTRAINT fk_media_upload_actor FOREIGN KEY(tenant_id,uploader_membership_id,uploader_user_id)
            REFERENCES public.memberships(tenant_id,id,user_id),
        CONSTRAINT fk_media_upload_session FOREIGN KEY(uploader_user_id,uploader_session_id)
            REFERENCES public.user_sessions(user_id,id),
        CONSTRAINT ck_media_upload_identity CHECK(declared_bytes BETWEEN 1 AND 2097152
            AND plaintext_sha256 ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$'
            AND idempotency_key ~ '^[!-~]{1,64}$' AND declared_mime IN('image/png','text/plain')
            AND octet_length(display_filename) BETWEEN 1 AND 256 AND required_profile=1
            AND octet_length(actor::text)<=2048 AND jsonb_typeof(actor)='object'),
        CONSTRAINT ck_media_upload_time CHECK(isfinite(created_at) AND isfinite(intent_expires_at)
            AND isfinite(payload_expires_at) AND intent_expires_at=created_at+interval '5 minutes'
            AND payload_expires_at=created_at+interval '7 days' AND version>0
            AND (committed_at IS NULL OR (isfinite(committed_at) AND committed_at>=created_at AND committed_at<intent_expires_at))),
        CONSTRAINT ck_media_upload_terminal CHECK(state IN('reserved','quarantined','expired','deleted')
            AND ((terminal_at IS NULL AND terminal_reason IS NULL AND terminal_version IS NULL AND state IN('reserved','quarantined'))
                OR (terminal_at IS NOT NULL AND isfinite(terminal_at) AND terminal_reason IN('deleted','intent_expired','payload_expired','quarantine_expired')
                    AND terminal_version IS NOT NULL AND terminal_version>1 AND terminal_version<=version AND state IN('expired','deleted')))
            AND (state<>'reserved' OR committed_at IS NULL) AND (state<>'quarantined' OR committed_at IS NOT NULL)),
        CONSTRAINT ck_media_upload_delete CHECK(
            (deleted_at IS NULL AND delete_actor IS NULL AND delete_key IS NULL AND delete_hash IS NULL AND delete_version IS NULL AND state<>'deleted')
            OR (deleted_at IS NOT NULL AND isfinite(deleted_at) AND delete_actor IS NOT NULL
                AND octet_length(delete_actor::text)<=2048 AND jsonb_typeof(delete_actor)='object'
                AND delete_key IS NOT NULL AND delete_key ~ '^[!-~]{1,64}$' AND delete_hash IS NOT NULL
                AND delete_hash ~ '^[0-9a-f]{64}$' AND delete_version IS NOT NULL AND delete_version>1
                AND delete_version<=version AND state='deleted')))""",
    "ALTER TABLE public.media_storage_admissions ADD CONSTRAINT fk_media_admission_upload FOREIGN KEY(tenant_id,account_id,conversation_id,upload_id) REFERENCES public.media_uploads(tenant_id,account_id,conversation_id,id) DEFERRABLE INITIALLY DEFERRED",
    f"""CREATE TABLE public.media_blobs ({_scope()},blob_id uuid PRIMARY KEY,
        plaintext_bytes bigint NOT NULL,plaintext_sha256 text NOT NULL,declared_mime text NOT NULL,
        ciphertext bytea,payload_nonce bytea NOT NULL,wrapped_dek bytea,wrap_nonce bytea NOT NULL,
        key_id text NOT NULL,aad_version integer NOT NULL,wrap_version bigint NOT NULL,
        created_at timestamptz NOT NULL,purged_at timestamptz,
        UNIQUE(upload_id),UNIQUE(tenant_id,account_id,conversation_id,upload_id,blob_id),UNIQUE(key_id,wrap_nonce),
        {_upload_fk('fk_media_blob_upload')},
        CONSTRAINT ck_media_blob_identity CHECK(plaintext_bytes BETWEEN 1 AND 2097152 AND plaintext_sha256 ~ '^[0-9a-f]{{64}}$'
            AND declared_mime IN('image/png','text/plain') AND octet_length(payload_nonce)=12 AND octet_length(wrap_nonce)=12
            AND key_id ~ '^[a-z0-9][a-z0-9_-]{{0,31}}$' AND aad_version=1 AND wrap_version>0 AND isfinite(created_at)),
        CONSTRAINT ck_media_blob_payload CHECK((ciphertext IS NOT NULL AND octet_length(ciphertext)=plaintext_bytes+16
            AND wrapped_dek IS NOT NULL AND octet_length(wrapped_dek)=48 AND purged_at IS NULL)
            OR (ciphertext IS NULL AND wrapped_dek IS NULL AND purged_at IS NOT NULL AND isfinite(purged_at))))""",
    f"""CREATE TABLE public.media_scan_jobs ({_scope()},id uuid PRIMARY KEY,required_profile integer NOT NULL,
        created_at timestamptz NOT NULL,scan_expires_at timestamptz NOT NULL,state text NOT NULL DEFAULT 'pending',terminal_at timestamptz,
        UNIQUE(upload_id),{_upload_fk('fk_media_job_upload')},
        CONSTRAINT ck_media_job CHECK(required_profile=1 AND isfinite(created_at) AND isfinite(scan_expires_at)
            AND scan_expires_at>created_at AND scan_expires_at<=created_at+interval '1 hour'
            AND ((state='pending' AND terminal_at IS NULL) OR (state IN('canceled','expired') AND terminal_at IS NOT NULL AND isfinite(terminal_at)))))""",
    f"""CREATE TABLE public.media_metadata_slots ({_scope()},slot smallint NOT NULL,envelope jsonb NOT NULL,canonical_bytes bigint NOT NULL,
        PRIMARY KEY(upload_id,slot),{_upload_fk('fk_media_slot_upload')},
        CONSTRAINT ck_media_slot CHECK(slot IN(1,2,3,4,5,21,22,23) AND jsonb_typeof(envelope)='object'
            AND canonical_bytes BETWEEN 1 AND 2048 AND octet_length(envelope::text)<=8192))""",
    f"""CREATE TABLE public.media_storage_allocations ({_scope()},{_dimensions()},operation_xid numeric(20,0) NOT NULL,
        PRIMARY KEY(upload_id),{_upload_fk('fk_media_allocation_upload')},
        CONSTRAINT ck_media_allocation CHECK({_dimension_check()} AND payload_reserved+payload_retained<=2097152
            AND metadata_reserved+metadata_retained=65536 AND objects=1 AND pending<=1 AND jobs<=1 AND receives<=1
            AND operation_xid BETWEEN 1 AND 18446744073709551615))""",
    f"""CREATE TABLE public.media_storage_measurements ({_scope()},{_dimensions()},PRIMARY KEY(upload_id),
        {_upload_fk('fk_media_measurement_upload')},CONSTRAINT ck_media_measurement CHECK({_dimension_check()}
            AND payload_reserved+payload_retained<=2097152 AND metadata_reserved+metadata_retained=65536
            AND objects=1 AND pending<=1 AND jobs<=1 AND receives<=1))""",
    f"""CREATE TABLE public.media_source_usage (tenant_id uuid PRIMARY KEY REFERENCES public.workspaces(id),{_dimensions()},
        CONSTRAINT ck_media_source_usage CHECK({_dimension_check()} AND objects<=10000 AND pending<=100 AND jobs<=10000 AND receives<=100))""",
    """CREATE TABLE public.media_tenant_usage (tenant_id uuid PRIMARY KEY REFERENCES public.workspaces(id),
        objects bigint NOT NULL DEFAULT 0,pending bigint NOT NULL DEFAULT 0,jobs bigint NOT NULL DEFAULT 0,receives bigint NOT NULL DEFAULT 0,
        CONSTRAINT ck_media_tenant_usage CHECK(objects BETWEEN 0 AND 10000 AND pending BETWEEN 0 AND 100 AND jobs BETWEEN 0 AND 10000 AND receives BETWEEN 0 AND 100))""",
    """CREATE TABLE public.media_account_usage (tenant_id uuid NOT NULL,account_id uuid NOT NULL,
        pending bigint NOT NULL DEFAULT 0,measured_pending bigint NOT NULL DEFAULT 0,PRIMARY KEY(tenant_id,account_id),
        CONSTRAINT fk_media_account_usage FOREIGN KEY(tenant_id,account_id) REFERENCES public.messenger_accounts(tenant_id,id),
        CONSTRAINT ck_media_account_usage CHECK(pending BETWEEN 0 AND 20 AND measured_pending BETWEEN 0 AND 20))""",
    """CREATE TABLE public.media_receive_sessions (session_id uuid PRIMARY KEY,user_id uuid NOT NULL,
        held bigint NOT NULL DEFAULT 0,measured_held bigint NOT NULL DEFAULT 0,
        CONSTRAINT fk_media_receive_session FOREIGN KEY(user_id,session_id) REFERENCES public.user_sessions(user_id,id),
        CONSTRAINT ck_media_receive_sessions CHECK(held BETWEEN 0 AND 2 AND measured_held BETWEEN 0 AND 2))""",
    f"""CREATE TABLE public.media_receive_controls ({_scope()},PRIMARY KEY(upload_id),session_id uuid NOT NULL,
        generation bigint NOT NULL DEFAULT 0,lease_id uuid,state text NOT NULL DEFAULT 'idle',acquired_at timestamptz,deadline timestamptz,
        {_upload_fk('fk_media_receive_upload')},FOREIGN KEY(session_id) REFERENCES public.media_receive_sessions(session_id),
        CONSTRAINT ck_media_receive CHECK(generation BETWEEN 0 AND 32 AND state IN('idle','held','committed')
            AND ((generation=0 AND lease_id IS NULL AND state='idle' AND acquired_at IS NULL AND deadline IS NULL)
                OR (generation>0 AND lease_id IS NOT NULL AND acquired_at IS NOT NULL AND deadline IS NOT NULL
                    AND isfinite(acquired_at) AND isfinite(deadline) AND deadline>acquired_at AND deadline<=acquired_at+interval '15 seconds'))))""",
    "CREATE INDEX ix_media_upload_listing ON public.media_uploads(tenant_id,account_id,conversation_id,created_at DESC,id DESC)",
    "CREATE INDEX ix_media_upload_expiry ON public.media_uploads(tenant_id,account_id,state,intent_expires_at,id)",
    "CREATE INDEX ix_media_job_expiry ON public.media_scan_jobs(tenant_id,account_id,state,scan_expires_at,upload_id)",
    "CREATE INDEX ix_media_receive_held ON public.media_receive_controls(session_id,state,deadline,upload_id)",
)

FUNCTIONS = []


def _function(name, arguments, body, *, result="jsonb", invoker=False, attributes=""):
    signature = "public." + name + "(" + ",".join(item.strip().split(" ", 1)[1] for item in arguments.split(",") if item.strip()) + ")"
    security = "INVOKER" if invoker else "DEFINER"
    FUNCTIONS.append((signature, f"CREATE FUNCTION public.{name}({arguments}) RETURNS {result} LANGUAGE plpgsql SECURITY {security} SET search_path=pg_catalog {attributes} AS $$\n#variable_conflict use_variable\n{body}\n$$"))


_function("media_actor_validate", "actor jsonb", r"""
DECLARE k text; n numeric; clean jsonb;
BEGIN
    IF actor IS NULL OR jsonb_typeof(actor)<>'object' OR octet_length(actor::text)>2048 THEN
        RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
    END IF;
    IF ARRAY(SELECT jsonb_object_keys(actor) ORDER BY 1)<>ARRAY['authenticated_at_us','cookie_hash','membership_generation','membership_id','mfa_generation','recovery_generation','session_id','user_id'] THEN
        RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
    END IF;
    FOREACH k IN ARRAY ARRAY['user_id','membership_id','session_id'] LOOP
        IF jsonb_typeof(actor->k)<>'string' OR (actor->>k) !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
            RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
        END IF;
    END LOOP;
    FOREACH k IN ARRAY ARRAY['membership_generation','mfa_generation','recovery_generation','authenticated_at_us'] LOOP
        IF jsonb_typeof(actor->k)<>'number' OR (actor->>k) !~ '^(0|[1-9][0-9]{0,18})$' THEN
            RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
        END IF;
        n := (actor->>k)::numeric;
        IF n>9223372036854775807 OR (k='membership_generation' AND n<1)
            OR (k='authenticated_at_us' AND n>253402300799999999) THEN
            RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
        END IF;
    END LOOP;
    IF jsonb_typeof(actor->'cookie_hash')<>'string' OR (actor->>'cookie_hash') !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501';
    END IF;
    clean := actor-'cookie_hash'; RETURN clean;
END""")

_function("media_scope_lock", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb", r"""
DECLARE member public.memberships; account public.messenger_accounts;
BEGIN
    PERFORM public.media_actor_validate(actor);
    IF tenant_uuid IS NULL OR tenant_uuid::text IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'') THEN
        RAISE EXCEPTION 'media_scope' USING ERRCODE='42501';
    END IF;
    SELECT * INTO account FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND OR account.status IN('deleting','deleted') THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    PERFORM id FROM public.conversations WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND id=conversation_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    SELECT * INTO member FROM public.memberships WHERE tenant_id=tenant_uuid AND id=(actor->>'membership_id')::uuid FOR SHARE;
    IF NOT FOUND OR member.user_id<>(actor->>'user_id')::uuid OR member.revoked_at IS NOT NULL
        OR member.access_generation<>(actor->>'membership_generation')::bigint
        OR member.role NOT IN('owner','admin','supervisor','operator')
        OR (NOT member.all_accounts AND NOT account_uuid=ANY(member.account_ids)) THEN
        RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002';
    END IF;
    RETURN jsonb_build_object('role',member.role,'synthetic',account.connector_type='simulator');
END""")

_function("media_prepare_usage", "tenant_uuid uuid,account_uuid uuid,positive boolean", r"""
BEGIN
    IF positive THEN
        PERFORM public.inbox_storage_prepare(tenant_uuid);
    ELSE
        PERFORM tenant_id FROM public.inbox_resource_usage WHERE tenant_id=tenant_uuid FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
        PERFORM tenant_id FROM public.media_resource_usage WHERE tenant_id=tenant_uuid FOR UPDATE;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    INSERT INTO public.media_source_usage(tenant_id) VALUES(tenant_uuid) ON CONFLICT DO NOTHING;
    INSERT INTO public.media_tenant_usage(tenant_id) VALUES(tenant_uuid) ON CONFLICT DO NOTHING;
    INSERT INTO public.media_account_usage(tenant_id,account_id) VALUES(tenant_uuid,account_uuid) ON CONFLICT DO NOTHING;
    RETURN NULL;
END""")

_function("media_object_lock", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,upload_uuid uuid", r"""
DECLARE u public.media_uploads;
BEGIN
    SELECT * INTO u FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid
        AND conversation_id=conversation_uuid AND id=upload_uuid FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    PERFORM blob_id FROM public.media_blobs WHERE upload_id=u.id FOR UPDATE;
    PERFORM id FROM public.media_scan_jobs WHERE upload_id=u.id FOR UPDATE;
    PERFORM upload_id FROM public.media_receive_controls WHERE upload_id=u.id FOR UPDATE;
    PERFORM session_id FROM public.media_receive_sessions WHERE session_id=u.uploader_session_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_delete_response", "upload_uuid uuid", r"""
DECLARE u public.media_uploads;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    IF u.deleted_at IS NULL THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    RETURN jsonb_build_object('upload_id',u.id,'state','deleted','version',u.delete_version,
        'deleted_at',to_char(u.deleted_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'payload_expires_at',to_char(u.payload_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
END""")

_function("media_delete_replay", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,expected_version bigint,idempotency_key text,request_hash text", r"""
DECLARE u public.media_uploads;scope_info jsonb;given_key text:=idempotency_key;given_hash text:=request_hash;
BEGIN
    scope_info:=public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    SELECT * INTO u FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid AND id=upload_uuid;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    IF NOT(u.uploader_user_id=(actor->>'user_id')::uuid AND u.uploader_membership_id=(actor->>'membership_id')::uuid)
        AND (scope_info->>'role') NOT IN('owner','admin','supervisor') THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    IF u.deleted_at IS NULL THEN RETURN NULL; END IF;
    IF u.delete_actor IS DISTINCT FROM actor OR u.delete_key IS DISTINCT FROM given_key OR u.delete_hash IS DISTINCT FROM given_hash
        OR u.delete_version-1 IS DISTINCT FROM expected_version THEN RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
    RETURN public.media_delete_response(u.id);
END""")

_function("media_delete", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,expected_version bigint,idempotency_key text,request_hash text", r"""
DECLARE u public.media_uploads;scope_info jsonb;now_at timestamptz;given_key text:=idempotency_key;given_hash text:=request_hash;
BEGIN
    scope_info:=public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,conversation_uuid,upload_uuid);
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    IF NOT(u.uploader_user_id=(actor->>'user_id')::uuid AND u.uploader_membership_id=(actor->>'membership_id')::uuid)
        AND (scope_info->>'role') NOT IN('owner','admin','supervisor') THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    IF u.deleted_at IS NOT NULL THEN
        IF u.delete_actor IS DISTINCT FROM actor OR u.delete_key IS DISTINCT FROM given_key OR u.delete_hash IS DISTINCT FROM given_hash
            OR u.delete_version-1 IS DISTINCT FROM expected_version THEN RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
        RETURN public.media_delete_response(u.id);
    END IF;
    IF expected_version IS NULL OR expected_version<1 OR expected_version<>u.version THEN RAISE EXCEPTION 'media_version_conflict' USING ERRCODE='23514'; END IF;
    IF given_key IS NULL OR given_key !~ '^[!-~]{1,64}$' OR given_hash IS NULL OR given_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);PERFORM public.media_mark_operation(u.id);
    now_at:=clock_timestamp();
    UPDATE public.media_uploads SET state='deleted',version=version+1,deleted_at=now_at,delete_actor=actor,
        delete_key=given_key,delete_hash=given_hash,delete_version=version+1,
        terminal_at=coalesce(terminal_at,now_at),terminal_reason=coalesce(terminal_reason,'deleted'),terminal_version=coalesce(terminal_version,version+1)
        WHERE id=u.id;
    -- Terminal visibility fences commit; it does not prove a receiver physically stopped.
    -- Its held counter remains until exact controller release after real completion.
    IF u.terminal_at IS NULL THEN
        IF u.committed_at IS NULL THEN
            UPDATE public.media_storage_allocations SET payload_reserved=payload_reserved-u.declared_bytes,pending=pending-1 WHERE upload_id=u.id;
        ELSE
            UPDATE public.media_scan_jobs SET state='canceled',terminal_at=now_at WHERE upload_id=u.id AND state='pending';
        END IF;
        PERFORM public.media_slot_insert(u.id,21);
    END IF;
    PERFORM public.media_slot_insert(u.id,22);
    RETURN public.media_delete_response(u.id);
END""")

_function("media_expire_one", "upload_uuid uuid,now_at timestamptz", r"""
DECLARE u public.media_uploads;j public.media_scan_jobs;reason text;expired boolean:=false;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO j FROM public.media_scan_jobs WHERE upload_id=u.id;
    PERFORM public.media_mark_operation(u.id);
    IF u.terminal_at IS NULL THEN
        IF u.committed_at IS NULL AND now_at>=u.intent_expires_at THEN reason:='intent_expired';
        ELSIF u.committed_at IS NOT NULL AND now_at>=u.payload_expires_at THEN reason:='payload_expired';
        ELSIF u.committed_at IS NOT NULL AND now_at>=j.scan_expires_at THEN reason:='quarantine_expired'; END IF;
    END IF;
    -- Clock expiry is not physical cleanup evidence. Never reclaim a held receiver here.
    IF reason IS NOT NULL THEN
        UPDATE public.media_uploads SET state='expired',version=version+1,terminal_at=now_at,terminal_reason=reason,terminal_version=version+1 WHERE id=u.id;
        IF u.committed_at IS NULL THEN
            UPDATE public.media_storage_allocations SET payload_reserved=payload_reserved-u.declared_bytes,pending=pending-1 WHERE upload_id=u.id;
        ELSE
            UPDATE public.media_scan_jobs SET state='expired',terminal_at=now_at WHERE upload_id=u.id AND state='pending';
        END IF;
        PERFORM public.media_slot_insert(u.id,21);expired:=true;
    END IF;
    RETURN jsonb_build_object('upload_id',u.id,'conversation_id',u.conversation_id,'expired',expired,'receive_released',false);
END""")

_function("media_bulk_lock", "tenant_uuid uuid,account_uuid uuid,upload_uuids uuid[]", r"""
BEGIN
    IF cardinality(upload_uuids)>100 THEN RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    PERFORM id FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND id=ANY(upload_uuids) ORDER BY id FOR UPDATE;
    PERFORM blob_id FROM public.media_blobs WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND upload_id=ANY(upload_uuids) ORDER BY upload_id FOR UPDATE;
    PERFORM id FROM public.media_scan_jobs WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND upload_id=ANY(upload_uuids) ORDER BY upload_id FOR UPDATE;
    PERFORM upload_id FROM public.media_receive_controls WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND upload_id=ANY(upload_uuids) ORDER BY upload_id FOR UPDATE;
    PERFORM session_id FROM public.media_receive_sessions WHERE session_id IN(SELECT uploader_session_id FROM public.media_uploads
        WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND id=ANY(upload_uuids)) ORDER BY session_id FOR UPDATE;
    RETURN NULL;
END""")

_function("media_expire_account", "tenant_uuid uuid,account_uuid uuid,maximum integer", r"""
DECLARE targets uuid[];target uuid;now_at timestamptz;results jsonb:='[]'::jsonb;
BEGIN
    IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 100 THEN RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    PERFORM id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('items',results); END IF;
    now_at:=clock_timestamp();
    SELECT coalesce(array_agg(candidates.id ORDER BY candidates.id),'{}'::uuid[]) INTO targets FROM(
        SELECT candidate_upload.id FROM public.media_uploads candidate_upload
            WHERE candidate_upload.tenant_id=tenant_uuid AND candidate_upload.account_id=account_uuid
            AND candidate_upload.terminal_at IS NULL
            AND ((candidate_upload.committed_at IS NULL AND candidate_upload.intent_expires_at<=now_at)
                OR (candidate_upload.committed_at IS NOT NULL AND (candidate_upload.payload_expires_at<=now_at
                    OR EXISTS(SELECT 1 FROM public.media_scan_jobs candidate_job
                        WHERE candidate_job.upload_id=candidate_upload.id AND candidate_job.scan_expires_at<=now_at))))
            ORDER BY candidate_upload.id LIMIT maximum FOR UPDATE OF candidate_upload SKIP LOCKED) candidates;
    IF cardinality(targets)=0 THEN RETURN jsonb_build_object('items',results); END IF;
    PERFORM public.media_bulk_lock(tenant_uuid,account_uuid,targets);
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);
    FOREACH target IN ARRAY targets LOOP results:=results||jsonb_build_array(public.media_expire_one(target,clock_timestamp())); END LOOP;
    RETURN jsonb_build_object('items',results);
END""")

_function("media_purge_account", "tenant_uuid uuid,account_uuid uuid,maximum integer", r"""
DECLARE targets uuid[];target uuid;u public.media_uploads;b public.media_blobs;results jsonb:='[]'::jsonb;now_at timestamptz;
BEGIN
    IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 100 THEN RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    PERFORM id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('items',results); END IF;
    -- Distinct SQL alias: local record u is intentionally populated only inside the loop.
    -- Under use_variable, alias u here would resolve to that NULL record and select no rows.
    SELECT coalesce(array_agg(candidates.id ORDER BY candidates.id),'{}'::uuid[]) INTO targets FROM(
        SELECT candidate_upload.id FROM public.media_uploads candidate_upload
            WHERE candidate_upload.tenant_id=tenant_uuid AND candidate_upload.account_id=account_uuid
            AND candidate_upload.terminal_at IS NOT NULL
            AND EXISTS(SELECT 1 FROM public.media_blobs candidate_blob
                WHERE candidate_blob.upload_id=candidate_upload.id AND candidate_blob.ciphertext IS NOT NULL)
            ORDER BY candidate_upload.id LIMIT maximum FOR UPDATE OF candidate_upload SKIP LOCKED) candidates;
    IF cardinality(targets)=0 THEN RETURN jsonb_build_object('items',results); END IF;
    PERFORM public.media_bulk_lock(tenant_uuid,account_uuid,targets);
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);
    FOREACH target IN ARRAY targets LOOP
        SELECT * INTO STRICT u FROM public.media_uploads WHERE id=target;
        SELECT * INTO STRICT b FROM public.media_blobs WHERE upload_id=target;
        IF u.terminal_at IS NOT NULL AND b.ciphertext IS NOT NULL THEN
            PERFORM public.media_mark_operation(target);now_at:=clock_timestamp();
            UPDATE public.media_blobs SET ciphertext=NULL,wrapped_dek=NULL,purged_at=now_at WHERE upload_id=target;
            UPDATE public.media_storage_allocations SET payload_retained=payload_retained-u.declared_bytes WHERE upload_id=target;
            PERFORM public.media_slot_insert(target,23);
            results:=results||jsonb_build_array(jsonb_build_object('upload_id',target,'conversation_id',u.conversation_id,'removed_bytes',u.declared_bytes));
        END IF;
    END LOOP;
    RETURN jsonb_build_object('items',results);
END""")

RUNTIME_NAMES = ("media_scope_resolve", "media_intent_replay", "media_intent_create", "media_commit_replay",
    "media_receive_claim", "media_receive_release", "media_bytes_commit", "media_metadata_get", "media_metadata_list",
    "media_delete_replay", "media_delete")
MAINTENANCE_NAMES = ("media_expire_account", "media_purge_account")


_function("media_mark_operation", "upload_uuid uuid", r"""
BEGIN
    UPDATE public.media_storage_allocations SET operation_xid=pg_current_xact_id()::text::numeric WHERE upload_id=upload_uuid;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_dimensions", "upload_uuid uuid", r"""
DECLARE u public.media_uploads; retained bigint; stored boolean; held boolean; job_present boolean;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT coalesce(sum(canonical_bytes),0)::bigint INTO retained FROM public.media_metadata_slots WHERE upload_id=u.id;
    SELECT EXISTS(SELECT 1 FROM public.media_blobs WHERE upload_id=u.id AND ciphertext IS NOT NULL) INTO stored;
    SELECT EXISTS(SELECT 1 FROM public.media_scan_jobs WHERE upload_id=u.id) INTO job_present;
    SELECT EXISTS(SELECT 1 FROM public.media_receive_controls WHERE upload_id=u.id AND state='held') INTO held;
    IF retained>65536 THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    RETURN jsonb_build_array(CASE WHEN u.committed_at IS NULL AND u.terminal_at IS NULL THEN u.declared_bytes ELSE 0 END,
        CASE WHEN stored THEN u.declared_bytes ELSE 0 END,65536-retained,retained,1,
        CASE WHEN u.committed_at IS NULL AND u.terminal_at IS NULL THEN 1 ELSE 0 END,
        CASE WHEN job_present THEN 1 ELSE 0 END,CASE WHEN held THEN 1 ELSE 0 END);
END""")

_function("media_safe_metadata", "upload_uuid uuid,actor jsonb", r"""
DECLARE u public.media_uploads; effective text; now_at timestamptz := clock_timestamp();scan_deadline timestamptz;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    effective:=u.state;
    SELECT scan_expires_at INTO scan_deadline FROM public.media_scan_jobs WHERE upload_id=u.id;
    IF u.state='reserved' AND now_at>=u.intent_expires_at THEN effective:='expired'; END IF;
    IF u.state='quarantined' AND (now_at>=u.payload_expires_at OR EXISTS(SELECT 1 FROM public.media_scan_jobs WHERE upload_id=u.id AND scan_expires_at<=now_at)) THEN effective:='expired'; END IF;
    RETURN jsonb_build_object('upload_id',u.id,'tenant_id',u.tenant_id,'account_id',u.account_id,'conversation_id',u.conversation_id,
        'declared_bytes',u.declared_bytes,'plaintext_sha256',u.plaintext_sha256,'declared_mime',u.declared_mime,
        'display_filename',u.display_filename,'state',effective,'version',u.version,
        'created_at',to_char(u.created_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'intent_expires_at',to_char(u.intent_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'payload_expires_at',to_char(u.payload_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'committed_at',to_char(u.committed_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'terminal_reason',u.terminal_reason,'deleted_at',to_char(u.deleted_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'scan_expires_at',to_char(scan_deadline AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00','synthetic',u.synthetic,
        'original_uploader',u.uploader_user_id=(actor->>'user_id')::uuid AND u.uploader_membership_id=(actor->>'membership_id')::uuid);
END""")

_function("media_command_response", "upload_uuid uuid,committed boolean", r"""
DECLARE u public.media_uploads; job public.media_scan_jobs;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    IF committed THEN SELECT * INTO STRICT job FROM public.media_scan_jobs WHERE upload_id=u.id; END IF;
    RETURN jsonb_build_object('upload_id',u.id,'blob_id',u.blob_id,'ticket_id',u.ticket_id,
        'tenant_id',u.tenant_id,'account_id',u.account_id,'conversation_id',u.conversation_id,
        'declared_bytes',u.declared_bytes,'plaintext_sha256',u.plaintext_sha256,'declared_mime',u.declared_mime,
        'display_filename',u.display_filename,
        'created_at',to_char(u.created_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'intent_expires_at',to_char(u.intent_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'payload_expires_at',to_char(u.payload_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00',
        'state',CASE WHEN committed THEN 'quarantined' ELSE 'reserved' END,
        'version',CASE WHEN committed THEN 2 ELSE 1 END,'committed_at',CASE WHEN committed THEN to_char(u.committed_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' ELSE NULL END,
        'scan_job_id',CASE WHEN committed THEN job.id ELSE NULL END,
        'scan_expires_at',CASE WHEN committed THEN to_char(job.scan_expires_at AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00' ELSE NULL END,'synthetic',u.synthetic);
END""")

_function("media_slot_envelope", "upload_uuid uuid,slot_number integer", r"""
DECLARE u public.media_uploads; b public.media_blobs; j public.media_scan_jobs; r public.media_receive_controls;
    data jsonb; kind text; happened timestamptz; envelope jsonb; encoded text;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    IF slot_number=1 THEN
        kind:='upload_descriptor'; happened:=u.created_at;
        data:=jsonb_build_object('actor',public.media_actor_validate(u.actor),'blob_id',u.blob_id,
            'declared_bytes',u.declared_bytes,'sha256',u.plaintext_sha256,'mime',u.declared_mime,'filename',u.display_filename,
            'intent_expires_us',(extract(epoch FROM u.intent_expires_at)*1000000)::bigint,
            'payload_expires_us',(extract(epoch FROM u.payload_expires_at)*1000000)::bigint,
            'idempotency_key',u.idempotency_key,'request_hash',u.request_hash);
    ELSIF slot_number=4 THEN
        kind:='intent_receipt'; happened:=u.created_at;
        data:=jsonb_build_object('action','intent','request_hash',u.request_hash,'version',1,'state','reserved');
    ELSIF slot_number IN(2,3,5) THEN
        IF u.committed_at IS NULL THEN RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
        happened:=u.committed_at;
        SELECT * INTO STRICT b FROM public.media_blobs WHERE upload_id=u.id;
        SELECT * INTO STRICT j FROM public.media_scan_jobs WHERE upload_id=u.id;
        SELECT * INTO STRICT r FROM public.media_receive_controls WHERE upload_id=u.id;
        IF slot_number=2 THEN
            kind:='blob_descriptor';data:=jsonb_build_object('blob_id',b.blob_id,'declared_bytes',b.plaintext_bytes,
                'sha256',b.plaintext_sha256,'mime',b.declared_mime,'aad_version',b.aad_version,'cipher','aes256_gcm_dek_v1');
        ELSIF slot_number=3 THEN
            kind:='scan_job_descriptor';data:=jsonb_build_object('job_id',j.id,'required_profile',j.required_profile,
                'scan_expires_us',(extract(epoch FROM j.scan_expires_at)*1000000)::bigint,'maximum_claims',3);
        ELSE
            kind:='byte_commit_receipt';data:=jsonb_build_object('action','bytes_commit','lease_id',r.lease_id,
                'lease_generation',r.generation,'declared_bytes',u.declared_bytes,'sha256',u.plaintext_sha256,'version',2);
        END IF;
    ELSIF slot_number=21 THEN
        IF u.terminal_at IS NULL THEN RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
        kind:='terminal_fact';happened:=u.terminal_at;
        data:=jsonb_build_object('reason',u.terminal_reason,'version',u.terminal_version);
    ELSIF slot_number=22 THEN
        IF u.deleted_at IS NULL THEN RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
        kind:='delete_receipt';happened:=u.deleted_at;
        data:=jsonb_build_object('actor',public.media_actor_validate(u.delete_actor),'idempotency_key',u.delete_key,
            'request_hash',u.delete_hash,'version',u.delete_version);
    ELSIF slot_number=23 THEN
        SELECT * INTO STRICT b FROM public.media_blobs WHERE upload_id=u.id;
        IF b.purged_at IS NULL THEN RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
        kind:='physical_purge';happened:=b.purged_at;
        data:=jsonb_build_object('blob_id',b.blob_id,'removed_bytes',b.plaintext_bytes,'sha256',b.plaintext_sha256);
    ELSE RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514';
    END IF;
    envelope:=jsonb_build_object('account_id',u.account_id,'at_us',(extract(epoch FROM happened)*1000000)::bigint,
        'conversation_id',u.conversation_id,'data',data,'kind',kind,'policy',1,'slot',slot_number,
        'tenant_id',u.tenant_id,'upload_id',u.id);
    encoded:=public.storage_canonical_json_v1(envelope);
    IF octet_length(encoded)>2048 THEN RAISE EXCEPTION 'media_metadata_limit' USING ERRCODE='23514'; END IF;
    RETURN envelope;
END""")

_function("media_slot_insert", "upload_uuid uuid,slot_number integer", r"""
DECLARE u public.media_uploads; envelope jsonb; amount bigint;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    envelope:=public.media_slot_envelope(u.id,slot_number);
    amount:=octet_length(public.storage_canonical_json_v1(envelope));
    INSERT INTO public.media_metadata_slots(tenant_id,account_id,conversation_id,upload_id,slot,envelope,canonical_bytes)
        VALUES(u.tenant_id,u.account_id,u.conversation_id,u.id,slot_number,envelope,amount);
    UPDATE public.media_storage_allocations SET metadata_reserved=metadata_reserved-amount,metadata_retained=metadata_retained+amount
        WHERE upload_id=u.id;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_protected_guard", "", r"""
DECLARE proof public.media_storage_admissions; operation numeric; valid boolean;
BEGIN
    IF TG_RELID NOT IN ('public.media_uploads'::regclass,'public.media_blobs'::regclass,'public.media_scan_jobs'::regclass,
        'public.media_metadata_slots'::regclass,'public.media_storage_admissions'::regclass,'public.media_storage_allocations'::regclass,
        'public.media_storage_measurements'::regclass,'public.media_source_usage'::regclass,'public.media_tenant_usage'::regclass,
        'public.media_account_usage'::regclass,'public.media_receive_controls'::regclass,'public.media_receive_sessions'::regclass) THEN
        RAISE EXCEPTION 'media_trigger_scope' USING ERRCODE='42501';
    END IF;
    IF current_user<>'messenger_media_storage_owner' OR TG_OP='DELETE' THEN
        RAISE EXCEPTION 'media_protected' USING ERRCODE='42501';
    END IF;
    IF TG_OP='UPDATE' AND TG_TABLE_NAME IN('media_storage_admissions','media_metadata_slots') THEN
        RAISE EXCEPTION 'media_immutable' USING ERRCODE='23514';
    END IF;
    IF TG_TABLE_NAME='media_uploads' THEN
        PERFORM public.media_actor_validate(NEW.actor);
        IF NEW.uploader_user_id<>(NEW.actor->>'user_id')::uuid OR NEW.uploader_membership_id<>(NEW.actor->>'membership_id')::uuid
            OR NEW.uploader_session_id<>(NEW.actor->>'session_id')::uuid THEN RAISE EXCEPTION 'media_scope' USING ERRCODE='23514'; END IF;
        IF EXISTS(SELECT 1 FROM generate_series(1,char_length(NEW.display_filename)) p WHERE ascii(substr(NEW.display_filename,p,1)) BETWEEN 1 AND 31
            OR ascii(substr(NEW.display_filename,p,1)) BETWEEN 127 AND 159 OR substr(NEW.display_filename,p,1) IN('/',chr(92))) THEN
            RAISE EXCEPTION 'media_filename_invalid' USING ERRCODE='23514';
        END IF;
        IF TG_OP='INSERT' THEN
            SELECT * INTO proof FROM public.media_storage_admissions WHERE upload_id=NEW.id;
            IF proof.upload_id IS NULL OR proof.tenant_id<>NEW.tenant_id OR proof.account_id<>NEW.account_id
                OR proof.conversation_id<>NEW.conversation_id OR proof.declared_bytes<>NEW.declared_bytes
                OR proof.admitted_xid<>pg_current_xact_id()::text::numeric OR proof.admitted_at<>NEW.created_at
                OR NEW.state<>'reserved' OR NEW.version<>1 OR NEW.committed_at IS NOT NULL OR NEW.terminal_at IS NOT NULL
                OR NEW.deleted_at IS NOT NULL THEN RAISE EXCEPTION 'media_admission_invalid' USING ERRCODE='23514'; END IF;
        ELSE
            IF (to_jsonb(NEW)-ARRAY['state','version','committed_at','terminal_at','terminal_reason','terminal_version','deleted_at','delete_actor','delete_key','delete_hash','delete_version'])
                IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','version','committed_at','terminal_at','terminal_reason','terminal_version','deleted_at','delete_actor','delete_key','delete_hash','delete_version'])
                OR NEW.version<>OLD.version+1 OR OLD.state='deleted'
                OR (OLD.state='expired' AND NEW.state<>'deleted')
                OR (OLD.state='quarantined' AND NEW.state NOT IN('expired','deleted'))
                OR (OLD.state='reserved' AND NEW.state NOT IN('quarantined','expired','deleted'))
                OR (OLD.committed_at IS NOT NULL AND NEW.committed_at IS DISTINCT FROM OLD.committed_at)
                OR (NEW.committed_at IS DISTINCT FROM OLD.committed_at AND NOT(OLD.state='reserved' AND NEW.state='quarantined'))
                OR (OLD.terminal_at IS NOT NULL AND ROW(NEW.terminal_at,NEW.terminal_reason,NEW.terminal_version)
                    IS DISTINCT FROM ROW(OLD.terminal_at,OLD.terminal_reason,OLD.terminal_version))
                OR (OLD.deleted_at IS NOT NULL AND ROW(NEW.deleted_at,NEW.delete_actor,NEW.delete_key,NEW.delete_hash,NEW.delete_version)
                    IS DISTINCT FROM ROW(OLD.deleted_at,OLD.delete_actor,OLD.delete_key,OLD.delete_hash,OLD.delete_version)) THEN
                RAISE EXCEPTION 'media_transition_invalid' USING ERRCODE='23514';
            END IF;
            IF NEW.delete_actor IS NOT NULL THEN PERFORM public.media_actor_validate(NEW.delete_actor); END IF;
        END IF;
    ELSIF TG_TABLE_NAME='media_blobs' AND TG_OP='UPDATE' THEN
        IF ROW(NEW.tenant_id,NEW.account_id,NEW.conversation_id,NEW.upload_id,NEW.blob_id,NEW.plaintext_bytes,NEW.plaintext_sha256,
            NEW.declared_mime,NEW.payload_nonce,NEW.wrap_nonce,NEW.key_id,NEW.aad_version,NEW.wrap_version,NEW.created_at)
            IS DISTINCT FROM ROW(OLD.tenant_id,OLD.account_id,OLD.conversation_id,OLD.upload_id,OLD.blob_id,OLD.plaintext_bytes,OLD.plaintext_sha256,
            OLD.declared_mime,OLD.payload_nonce,OLD.wrap_nonce,OLD.key_id,OLD.aad_version,OLD.wrap_version,OLD.created_at)
            OR OLD.ciphertext IS NULL OR OLD.purged_at IS NOT NULL OR NEW.ciphertext IS NOT NULL OR NEW.wrapped_dek IS NOT NULL
            OR NEW.purged_at IS NULL OR NOT EXISTS(SELECT 1 FROM public.media_uploads WHERE id=NEW.upload_id AND terminal_at IS NOT NULL) THEN
            RAISE EXCEPTION 'media_transition_invalid' USING ERRCODE='23514';
        END IF;
    ELSIF TG_TABLE_NAME='media_scan_jobs' AND TG_OP='UPDATE' THEN
        IF (to_jsonb(NEW)-ARRAY['state','terminal_at']) IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','terminal_at'])
            OR OLD.state<>'pending' OR NEW.state NOT IN('expired','canceled') OR NEW.terminal_at IS NULL THEN
            RAISE EXCEPTION 'media_transition_invalid' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='media_receive_controls' AND TG_OP='UPDATE' THEN
        IF ROW(NEW.tenant_id,NEW.account_id,NEW.conversation_id,NEW.upload_id,NEW.session_id)
            IS DISTINCT FROM ROW(OLD.tenant_id,OLD.account_id,OLD.conversation_id,OLD.upload_id,OLD.session_id)
            OR OLD.state='committed' OR NOT(
                (NEW.generation=OLD.generation+1 AND OLD.state='idle' AND NEW.state='held' AND NEW.lease_id IS NOT NULL)
                OR (NEW.generation=OLD.generation AND ROW(NEW.lease_id,NEW.acquired_at,NEW.deadline)
                    IS NOT DISTINCT FROM ROW(OLD.lease_id,OLD.acquired_at,OLD.deadline)
                    AND OLD.state='held' AND NEW.state IN('idle','committed'))) THEN
            RAISE EXCEPTION 'media_transition_invalid' USING ERRCODE='23514'; END IF;
    ELSIF TG_OP='UPDATE' AND TG_TABLE_NAME='media_receive_sessions' THEN
        IF ROW(NEW.session_id,NEW.user_id) IS DISTINCT FROM ROW(OLD.session_id,OLD.user_id) THEN
            RAISE EXCEPTION 'media_immutable' USING ERRCODE='23514'; END IF;
    ELSIF TG_OP='UPDATE' AND TG_TABLE_NAME IN('media_source_usage','media_tenant_usage','media_account_usage') THEN
        IF NEW.tenant_id<>OLD.tenant_id THEN RAISE EXCEPTION 'media_immutable' USING ERRCODE='23514'; END IF;
        IF TG_TABLE_NAME='media_account_usage' THEN
            IF NEW.account_id<>OLD.account_id THEN RAISE EXCEPTION 'media_immutable' USING ERRCODE='23514'; END IF;
        END IF;
    ELSIF TG_OP='UPDATE' AND TG_TABLE_NAME IN('media_storage_allocations','media_storage_measurements') THEN
        IF ROW(NEW.tenant_id,NEW.account_id,NEW.conversation_id,NEW.upload_id) IS DISTINCT FROM
            ROW(OLD.tenant_id,OLD.account_id,OLD.conversation_id,OLD.upload_id) THEN RAISE EXCEPTION 'media_immutable' USING ERRCODE='23514'; END IF;
    END IF;
    IF TG_TABLE_NAME IN('media_uploads','media_blobs','media_scan_jobs','media_metadata_slots','media_receive_controls') THEN
        IF TG_TABLE_NAME='media_uploads' THEN SELECT operation_xid INTO operation FROM public.media_storage_allocations WHERE upload_id=NEW.id;
        ELSE SELECT operation_xid INTO operation FROM public.media_storage_allocations WHERE upload_id=NEW.upload_id; END IF;
        IF operation IS DISTINCT FROM pg_current_xact_id()::text::numeric THEN
            IF TG_TABLE_NAME='media_uploads' THEN SELECT EXISTS(SELECT 1 FROM public.media_storage_admissions WHERE upload_id=NEW.id AND admitted_xid=pg_current_xact_id()::text::numeric) INTO valid;
            ELSE SELECT EXISTS(SELECT 1 FROM public.media_storage_admissions WHERE upload_id=NEW.upload_id AND admitted_xid=pg_current_xact_id()::text::numeric) INTO valid; END IF;
            IF NOT valid THEN RAISE EXCEPTION 'media_operation_not_prepared' USING ERRCODE='23514'; END IF;
        END IF;
    END IF;
    IF TG_TABLE_NAME='media_metadata_slots' THEN
        IF NEW.envelope IS DISTINCT FROM public.media_slot_envelope(NEW.upload_id,NEW.slot)
            OR NEW.canonical_bytes<>octet_length(public.storage_canonical_json_v1(NEW.envelope)) THEN
            RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END""", result="trigger", invoker=True)

_dimension_columns = ",".join(DIMENSIONS)
_dimension_values = ",".join(f"(expected->>{index})::bigint" for index in range(len(DIMENSIONS)))
_source_assignments = ",".join(f"{name}={name}+delta[{index+1}]" for index, name in enumerate(DIMENSIONS))
_measurement_assignments = ",".join(f"{name}=EXCLUDED.{name}" for name in DIMENSIONS)
_delta_values = ",".join(f"(expected->>{index})::bigint-coalesce(prior.{name},0)" for index, name in enumerate(DIMENSIONS))
_allocation_deltas = ",".join(f"NEW.{name}-CASE WHEN TG_OP='INSERT' THEN 0 ELSE OLD.{name} END" for name in DIMENSIONS)
_allocation_array = ",".join(f"allocation.{name}" for name in DIMENSIONS)
_measurement_array = ",".join(f"measured.{name}" for name in DIMENSIONS)

_function("media_source_delta", "", f"""
DECLARE u public.media_uploads; prior public.media_storage_measurements; expected jsonb; delta bigint[]; target uuid;
BEGIN
    IF TG_RELID NOT IN ('public.media_uploads'::regclass,'public.media_blobs'::regclass,'public.media_scan_jobs'::regclass,
        'public.media_metadata_slots'::regclass,'public.media_receive_controls'::regclass) THEN
        RAISE EXCEPTION 'media_trigger_scope' USING ERRCODE='42501'; END IF;
    IF TG_TABLE_NAME='media_uploads' THEN target:=NEW.id; ELSE target:=NEW.upload_id; END IF;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=target;
    expected:=public.media_dimensions(u.id);
    SELECT * INTO prior FROM public.media_storage_measurements WHERE upload_id=u.id;
    delta:=ARRAY[{_delta_values}];
    INSERT INTO public.media_storage_measurements(tenant_id,account_id,conversation_id,upload_id,{_dimension_columns})
        VALUES(u.tenant_id,u.account_id,u.conversation_id,u.id,{_dimension_values})
        ON CONFLICT(upload_id) DO UPDATE SET {_measurement_assignments};
    UPDATE public.media_source_usage SET {_source_assignments} WHERE tenant_id=u.tenant_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    IF delta[6]<>0 THEN
        UPDATE public.media_account_usage SET measured_pending=measured_pending+delta[6]
            WHERE tenant_id=u.tenant_id AND account_id=u.account_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    IF delta[8]<>0 THEN
        UPDATE public.media_receive_sessions SET measured_held=measured_held+delta[8] WHERE session_id=u.uploader_session_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END""", result="trigger")

_function("media_scope_resolve", "tenant_uuid uuid,actor jsonb,upload_uuid uuid", r"""
DECLARE result jsonb;
BEGIN
    PERFORM public.media_actor_validate(actor);
    IF tenant_uuid IS NULL OR tenant_uuid::text IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'') THEN
        RAISE EXCEPTION 'media_scope' USING ERRCODE='42501'; END IF;
    SELECT jsonb_build_object('account_id',u.account_id,'conversation_id',u.conversation_id) INTO result
        FROM public.media_uploads u JOIN public.messenger_accounts a ON a.tenant_id=u.tenant_id AND a.id=u.account_id
        JOIN public.memberships member ON member.tenant_id=u.tenant_id AND member.id=(actor->>'membership_id')::uuid
        WHERE u.tenant_id=tenant_uuid AND u.id=upload_uuid AND a.status NOT IN('deleting','deleted')
        AND member.user_id=(actor->>'user_id')::uuid AND member.revoked_at IS NULL
        AND member.access_generation=(actor->>'membership_generation')::bigint
        AND member.role IN('owner','admin','supervisor','operator') AND (member.all_accounts OR u.account_id=ANY(member.account_ids));
    RETURN result;
END""")

_function("media_intent_replay", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,idempotency_key text,request_hash text", r"""
DECLARE u public.media_uploads; given_key text:=idempotency_key; given_hash text:=request_hash;
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    SELECT * INTO u FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid
        AND uploader_user_id=(actor->>'user_id')::uuid AND uploader_membership_id=(actor->>'membership_id')::uuid
        AND uploader_session_id=(actor->>'session_id')::uuid AND media_uploads.idempotency_key=given_key;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF u.actor IS DISTINCT FROM actor OR u.request_hash IS DISTINCT FROM given_hash THEN
        RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
    RETURN public.media_command_response(u.id,false);
END""")

_function("media_intent_create", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,blob_uuid uuid,ticket_uuid uuid,idempotency_key text,request_hash text,declared_bytes bigint,plaintext_sha256 text,declared_mime text,display_filename text", r"""
DECLARE scope_info jsonb;u public.media_uploads;subscription public.billing_subscriptions;period public.billing_periods;
    usage public.inbox_resource_usage;media public.media_resource_usage;tenant_usage public.media_tenant_usage;account_usage public.media_account_usage;
    now_at timestamptz;occupied numeric;given_key text:=idempotency_key;given_hash text:=request_hash;
    given_bytes bigint:=declared_bytes;given_sha text:=plaintext_sha256;given_mime text:=declared_mime;given_name text:=display_filename;
BEGIN
    scope_info:=public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    IF upload_uuid IS NULL OR blob_uuid IS NULL OR ticket_uuid IS NULL OR given_key IS NULL OR given_key !~ '^[!-~]{1,64}$'
        OR given_hash IS NULL OR given_hash !~ '^[0-9a-f]{64}$' OR given_bytes IS NULL OR given_bytes NOT BETWEEN 1 AND 2097152
        OR given_sha IS NULL OR given_sha !~ '^[0-9a-f]{64}$' OR given_mime IS NULL OR given_mime NOT IN('image/png','text/plain')
        OR given_name IS NULL OR octet_length(given_name) NOT BETWEEN 1 AND 256 THEN
        RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO u FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid
        AND uploader_user_id=(actor->>'user_id')::uuid AND uploader_membership_id=(actor->>'membership_id')::uuid
        AND uploader_session_id=(actor->>'session_id')::uuid AND media_uploads.idempotency_key=given_key;
    IF FOUND THEN
        IF u.actor IS DISTINCT FROM actor OR u.request_hash IS DISTINCT FROM given_hash
            OR ROW(u.declared_bytes,u.plaintext_sha256,u.declared_mime,u.display_filename)
                IS DISTINCT FROM ROW(given_bytes,given_sha,given_mime,given_name) THEN
            RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
        RETURN public.media_command_response(u.id,false);
    END IF;
    INSERT INTO public.media_receive_sessions(session_id,user_id) VALUES((actor->>'session_id')::uuid,(actor->>'user_id')::uuid) ON CONFLICT DO NOTHING;
    PERFORM session_id FROM public.media_receive_sessions WHERE session_id=(actor->>'session_id')::uuid AND user_id=(actor->>'user_id')::uuid FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_actor_invalid' USING ERRCODE='42501'; END IF;
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,true);
    SELECT * INTO STRICT subscription FROM public.billing_subscriptions WHERE tenant_id=tenant_uuid;
    SELECT * INTO STRICT period FROM public.billing_periods WHERE tenant_id=tenant_uuid AND id=subscription.current_period_id AND subscription_id=subscription.id;
    now_at:=clock_timestamp();
    IF subscription.state NOT IN('active','trialing') OR now_at<period.begins_at OR now_at>=period.ends_at
        OR NOT isfinite(period.begins_at) OR NOT isfinite(period.ends_at) THEN
        RAISE EXCEPTION 'media_billing_suspended' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT usage FROM public.inbox_resource_usage WHERE tenant_id=tenant_uuid;
    SELECT * INTO STRICT media FROM public.media_resource_usage WHERE tenant_id=tenant_uuid;
    occupied:=usage.retained_content_bytes::numeric+media.media_payload_reserved_bytes+media.media_payload_retained_bytes
        +media.media_metadata_reserved_bytes+media.media_metadata_retained_bytes;
    IF occupied+given_bytes+65536>subscription.storage_bytes_limit THEN RAISE EXCEPTION 'media_storage_limit' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT tenant_usage FROM public.media_tenant_usage WHERE tenant_id=tenant_uuid;
    SELECT * INTO STRICT account_usage FROM public.media_account_usage WHERE tenant_id=tenant_uuid AND account_id=account_uuid;
    IF tenant_usage.objects>=10000 OR tenant_usage.pending>=100 OR account_usage.pending>=20 THEN
        RAISE EXCEPTION 'media_resource_limit' USING ERRCODE='23514'; END IF;
    INSERT INTO public.media_storage_admissions(tenant_id,account_id,conversation_id,upload_id,declared_bytes,metadata_budget,
        admitted_xid,admitted_at,subscription_id,period_id,cap_bytes,occupied_before)
        VALUES(tenant_uuid,account_uuid,conversation_uuid,upload_uuid,given_bytes,65536,pg_current_xact_id()::text::numeric,
            now_at,subscription.id,period.id,subscription.storage_bytes_limit,occupied::bigint);
    INSERT INTO public.media_uploads(id,tenant_id,account_id,conversation_id,blob_id,ticket_id,actor,uploader_user_id,uploader_membership_id,
        uploader_session_id,idempotency_key,request_hash,declared_bytes,plaintext_sha256,declared_mime,display_filename,
        created_at,intent_expires_at,payload_expires_at,synthetic)
        VALUES(upload_uuid,tenant_uuid,account_uuid,conversation_uuid,blob_uuid,ticket_uuid,actor,(actor->>'user_id')::uuid,
            (actor->>'membership_id')::uuid,(actor->>'session_id')::uuid,given_key,given_hash,given_bytes,given_sha,given_mime,given_name,
            now_at,now_at+interval '5 minutes',now_at+interval '7 days',(scope_info->>'synthetic')::boolean);
    INSERT INTO public.media_storage_allocations(tenant_id,account_id,conversation_id,upload_id,payload_reserved,metadata_reserved,objects,pending,operation_xid)
        VALUES(tenant_uuid,account_uuid,conversation_uuid,upload_uuid,given_bytes,65536,1,1,pg_current_xact_id()::text::numeric);
    INSERT INTO public.media_receive_controls(tenant_id,account_id,conversation_id,upload_id,session_id)
        VALUES(tenant_uuid,account_uuid,conversation_uuid,upload_uuid,(actor->>'session_id')::uuid);
    PERFORM public.media_slot_insert(upload_uuid,1);PERFORM public.media_slot_insert(upload_uuid,4);
    RETURN public.media_command_response(upload_uuid,false);
END""")

_function("media_commit_replay", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,plaintext_bytes bigint,plaintext_sha256 text", r"""
DECLARE u public.media_uploads;
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    SELECT * INTO u FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid AND id=upload_uuid;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    IF u.actor IS DISTINCT FROM actor OR u.declared_bytes IS DISTINCT FROM plaintext_bytes OR u.plaintext_sha256 IS DISTINCT FROM plaintext_sha256 THEN
        RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
    IF u.committed_at IS NULL THEN RETURN NULL; END IF;
    RETURN public.media_command_response(u.id,true);
END""")

_function("media_receive_claim", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,ticket_uuid uuid,lease_uuid uuid", r"""
DECLARE u public.media_uploads;r public.media_receive_controls;now_at timestamptz;deadline_at timestamptz;held_count bigint;
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,conversation_uuid,upload_uuid);
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO STRICT r FROM public.media_receive_controls WHERE upload_id=u.id;
    IF u.actor IS DISTINCT FROM actor OR u.ticket_id IS DISTINCT FROM ticket_uuid THEN RAISE EXCEPTION 'media_ticket_invalid' USING ERRCODE='42501'; END IF;
    IF lease_uuid IS NULL THEN RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    now_at:=clock_timestamp();
    IF u.committed_at IS NOT NULL THEN RAISE EXCEPTION 'media_already_committed' USING ERRCODE='23514'; END IF;
    IF u.terminal_at IS NOT NULL OR now_at>=u.intent_expires_at THEN RAISE EXCEPTION 'media_upload_expired' USING ERRCODE='23514'; END IF;
    IF r.state='held' THEN
        IF r.lease_id<>lease_uuid OR r.deadline<=now_at THEN RAISE EXCEPTION 'media_receive_conflict' USING ERRCODE='23514'; END IF;
        RETURN public.media_command_response(u.id,false)||jsonb_build_object('lease_id',r.lease_id,'lease_generation',r.generation,
            'lease_deadline',to_char(r.deadline AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
    END IF;
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);PERFORM public.media_mark_operation(u.id);
    SELECT held INTO STRICT held_count FROM public.media_receive_sessions WHERE session_id=u.uploader_session_id;
    IF held_count>=2 OR r.generation>=32 OR EXISTS(SELECT 1 FROM public.media_tenant_usage WHERE tenant_id=tenant_uuid AND receives>=100) THEN
        RAISE EXCEPTION 'media_receive_limit' USING ERRCODE='23514'; END IF;
    now_at:=clock_timestamp();deadline_at:=least(now_at+interval '15 seconds',u.intent_expires_at);
    IF now_at>=deadline_at THEN RAISE EXCEPTION 'media_upload_expired' USING ERRCODE='23514'; END IF;
    UPDATE public.media_receive_controls SET generation=generation+1,lease_id=lease_uuid,state='held',acquired_at=now_at,deadline=deadline_at
        WHERE upload_id=u.id RETURNING * INTO r;
    UPDATE public.media_storage_allocations SET receives=receives+1 WHERE upload_id=u.id;
    RETURN public.media_command_response(u.id,false)||jsonb_build_object('lease_id',r.lease_id,'lease_generation',r.generation,
        'lease_deadline',to_char(r.deadline AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
END""")

_function("media_receive_release", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,lease_uuid uuid,lease_generation bigint", r"""
DECLARE u public.media_uploads;r public.media_receive_controls;
BEGIN
    PERFORM public.media_actor_validate(actor);
    IF tenant_uuid IS NULL OR tenant_uuid::text IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'') THEN
        RAISE EXCEPTION 'media_scope' USING ERRCODE='42501'; END IF;
    PERFORM id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,conversation_uuid,upload_uuid);
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO STRICT r FROM public.media_receive_controls WHERE upload_id=u.id;
    IF u.actor IS DISTINCT FROM actor THEN RAISE EXCEPTION 'media_ticket_invalid' USING ERRCODE='42501'; END IF;
    -- A stale controller cannot release a later generation. Its repeated cleanup is a no-op.
    IF r.lease_id IS DISTINCT FROM lease_uuid OR r.generation IS DISTINCT FROM lease_generation THEN RETURN jsonb_build_object('released',false); END IF;
    IF r.state<>'held' THEN RETURN jsonb_build_object('released',false); END IF;
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);PERFORM public.media_mark_operation(u.id);
    UPDATE public.media_receive_controls SET state='idle' WHERE upload_id=u.id;
    UPDATE public.media_storage_allocations SET receives=receives-1 WHERE upload_id=u.id;
    RETURN jsonb_build_object('released',true);
END""")

_function("media_bytes_commit", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid,lease_uuid uuid,lease_generation bigint,plaintext_bytes bigint,plaintext_sha256 text,ciphertext bytea,payload_nonce bytea,wrapped_dek bytea,wrap_nonce bytea,key_id text,aad_version integer,wrap_version bigint", r"""
DECLARE u public.media_uploads;r public.media_receive_controls;now_at timestamptz;given_sha text:=plaintext_sha256;
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,conversation_uuid,upload_uuid);
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO STRICT r FROM public.media_receive_controls WHERE upload_id=u.id;
    IF u.actor IS DISTINCT FROM actor OR u.declared_bytes IS DISTINCT FROM plaintext_bytes OR u.plaintext_sha256 IS DISTINCT FROM given_sha
        OR r.lease_id IS DISTINCT FROM lease_uuid OR r.generation IS DISTINCT FROM lease_generation THEN
        RAISE EXCEPTION 'media_idempotency_conflict' USING ERRCODE='23514'; END IF;
    IF u.committed_at IS NOT NULL THEN RETURN public.media_command_response(u.id,true); END IF;
    IF ciphertext IS NULL OR octet_length(ciphertext)<>u.declared_bytes+16 OR payload_nonce IS NULL OR octet_length(payload_nonce)<>12
        OR wrapped_dek IS NULL OR octet_length(wrapped_dek)<>48 OR wrap_nonce IS NULL OR octet_length(wrap_nonce)<>12
        OR key_id IS NULL OR key_id !~ '^[a-z0-9][a-z0-9_-]{0,31}$' OR aad_version IS DISTINCT FROM 1
        OR wrap_version IS NULL OR wrap_version<=0 THEN RAISE EXCEPTION 'media_envelope_invalid' USING ERRCODE='23514'; END IF;
    PERFORM public.media_prepare_usage(tenant_uuid,account_uuid,false);
    now_at:=clock_timestamp();
    IF u.state<>'reserved' OR u.terminal_at IS NOT NULL OR now_at>=u.intent_expires_at OR r.state<>'held' OR now_at>=r.deadline THEN
        RAISE EXCEPTION 'media_upload_expired' USING ERRCODE='23514'; END IF;
    PERFORM public.media_mark_operation(u.id);
    UPDATE public.media_uploads SET state='quarantined',version=version+1,committed_at=now_at WHERE id=u.id;
    INSERT INTO public.media_blobs(tenant_id,account_id,conversation_id,upload_id,blob_id,plaintext_bytes,plaintext_sha256,declared_mime,
        ciphertext,payload_nonce,wrapped_dek,wrap_nonce,key_id,aad_version,wrap_version,created_at)
        VALUES(tenant_uuid,account_uuid,conversation_uuid,u.id,u.blob_id,u.declared_bytes,u.plaintext_sha256,u.declared_mime,
            ciphertext,payload_nonce,wrapped_dek,wrap_nonce,key_id,aad_version,wrap_version,now_at);
    INSERT INTO public.media_scan_jobs(tenant_id,account_id,conversation_id,upload_id,id,required_profile,created_at,scan_expires_at)
        VALUES(tenant_uuid,account_uuid,conversation_uuid,u.id,gen_random_uuid(),1,now_at,least(now_at+interval '1 hour',u.payload_expires_at));
    UPDATE public.media_receive_controls SET state='committed' WHERE upload_id=u.id;
    UPDATE public.media_storage_allocations SET payload_reserved=payload_reserved-u.declared_bytes,payload_retained=payload_retained+u.declared_bytes,
        pending=pending-1,jobs=jobs+1,receives=receives-1 WHERE upload_id=u.id;
    PERFORM public.media_slot_insert(u.id,2);PERFORM public.media_slot_insert(u.id,3);PERFORM public.media_slot_insert(u.id,5);
    RETURN public.media_command_response(u.id,true);
END""")

_function("media_metadata_get", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid", r"""
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    PERFORM id FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid AND id=upload_uuid;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    RETURN public.media_safe_metadata(upload_uuid,actor);
END""")

_function("media_metadata_list", "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,before_created_at timestamptz,before_upload_uuid uuid,maximum integer", r"""
DECLARE items jsonb;
BEGIN
    PERFORM public.media_scope_lock(tenant_uuid,account_uuid,conversation_uuid,actor);
    IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 100 OR (before_created_at IS NULL)<>(before_upload_uuid IS NULL)
        OR (before_created_at IS NOT NULL AND NOT isfinite(before_created_at)) THEN
        RAISE EXCEPTION 'media_request_invalid' USING ERRCODE='23514'; END IF;
    SELECT coalesce(jsonb_agg(public.media_safe_metadata(page.id,actor) ORDER BY page.created_at DESC,page.id DESC),'[]'::jsonb) INTO items
        FROM (SELECT id,created_at FROM public.media_uploads WHERE tenant_id=tenant_uuid AND account_id=account_uuid AND conversation_id=conversation_uuid
            AND (before_created_at IS NULL OR (created_at,id)<(before_created_at,before_upload_uuid)) ORDER BY created_at DESC,id DESC LIMIT maximum) page;
    RETURN jsonb_build_object('items',items);
END""")


_function("media_allocation_delta", "", f"""
DECLARE delta bigint[]; session_uuid uuid;
BEGIN
    IF TG_RELID<>'public.media_storage_allocations'::regclass THEN RAISE EXCEPTION 'media_trigger_scope' USING ERRCODE='42501'; END IF;
    delta:=ARRAY[{_allocation_deltas}];
    UPDATE public.media_resource_usage SET media_payload_reserved_bytes=media_payload_reserved_bytes+delta[1],
        media_payload_retained_bytes=media_payload_retained_bytes+delta[2],
        media_metadata_reserved_bytes=media_metadata_reserved_bytes+delta[3],
        media_metadata_retained_bytes=media_metadata_retained_bytes+delta[4],updated_at=clock_timestamp() WHERE tenant_id=NEW.tenant_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    UPDATE public.media_tenant_usage SET objects=objects+delta[5],pending=pending+delta[6],jobs=jobs+delta[7],receives=receives+delta[8]
        WHERE tenant_id=NEW.tenant_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    IF delta[6]<>0 THEN
        UPDATE public.media_account_usage SET pending=pending+delta[6] WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    IF delta[8]<>0 THEN
        SELECT uploader_session_id INTO STRICT session_uuid FROM public.media_uploads WHERE id=NEW.upload_id;
        UPDATE public.media_receive_sessions SET held=held+delta[8] WHERE session_id=session_uuid;
        IF NOT FOUND THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END""", result="trigger")

_function("media_verify_object", "upload_uuid uuid", f"""
DECLARE u public.media_uploads; allocation public.media_storage_allocations; measured public.media_storage_measurements;
    b public.media_blobs;j public.media_scan_jobs;r public.media_receive_controls;p public.media_storage_admissions;
    expected jsonb;required_slots integer[]:=ARRAY[1,4]; actual_slots integer[]; slot_row record;
BEGIN
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO allocation FROM public.media_storage_allocations WHERE upload_id=u.id;
    SELECT * INTO measured FROM public.media_storage_measurements WHERE upload_id=u.id;
    SELECT * INTO r FROM public.media_receive_controls WHERE upload_id=u.id;
    SELECT * INTO p FROM public.media_storage_admissions WHERE upload_id=u.id;
    expected:=public.media_dimensions(u.id);
    IF allocation.upload_id IS NULL OR measured.upload_id IS NULL OR r.upload_id IS NULL OR p.upload_id IS NULL
        OR ROW(allocation.tenant_id,allocation.account_id,allocation.conversation_id) IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id)
        OR ROW(measured.tenant_id,measured.account_id,measured.conversation_id) IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id)
        OR ROW(r.tenant_id,r.account_id,r.conversation_id,r.session_id) IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.uploader_session_id)
        OR ROW(p.tenant_id,p.account_id,p.conversation_id,p.declared_bytes,p.metadata_budget) IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.declared_bytes,65536::bigint)
        OR to_jsonb(ARRAY[{_allocation_array}]) IS DISTINCT FROM expected
        OR to_jsonb(ARRAY[{_measurement_array}]) IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    SELECT * INTO b FROM public.media_blobs WHERE upload_id=u.id;
    SELECT * INTO j FROM public.media_scan_jobs WHERE upload_id=u.id;
    IF u.committed_at IS NULL THEN
        IF b.blob_id IS NOT NULL OR j.id IS NOT NULL OR r.state='committed' THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    ELSE
        IF b.blob_id IS NULL OR j.id IS NULL OR r.state<>'committed'
            OR ROW(b.tenant_id,b.account_id,b.conversation_id,b.blob_id,b.plaintext_bytes,b.plaintext_sha256,b.declared_mime,b.created_at)
                IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.blob_id,u.declared_bytes,u.plaintext_sha256,u.declared_mime,u.committed_at)
            OR ROW(j.tenant_id,j.account_id,j.conversation_id,j.required_profile,j.created_at)
                IS DISTINCT FROM ROW(u.tenant_id,u.account_id,u.conversation_id,u.required_profile,u.committed_at)
            OR j.scan_expires_at<>least(u.payload_expires_at,u.committed_at+interval '1 hour') THEN
            RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
        required_slots:=required_slots||ARRAY[2,3,5];
        IF b.ciphertext IS NULL THEN
            IF b.purged_at IS NULL OR u.terminal_at IS NULL THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
            required_slots:=required_slots||ARRAY[23];
        END IF;
        IF u.terminal_at IS NULL AND j.state<>'pending' THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
        IF u.terminal_at IS NOT NULL AND (j.state='pending' OR j.terminal_at<>u.terminal_at) THEN RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    IF u.terminal_at IS NOT NULL THEN required_slots:=required_slots||ARRAY[21]; END IF;
    IF u.deleted_at IS NOT NULL THEN required_slots:=required_slots||ARRAY[22]; END IF;
    SELECT array_agg(value ORDER BY value) INTO required_slots FROM unnest(required_slots) value;
    SELECT array_agg(slot::integer ORDER BY slot) INTO actual_slots FROM public.media_metadata_slots WHERE upload_id=u.id;
    IF actual_slots IS DISTINCT FROM required_slots THEN RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
    FOR slot_row IN SELECT slot,envelope,canonical_bytes FROM public.media_metadata_slots WHERE upload_id=u.id LOOP
        IF slot_row.envelope IS DISTINCT FROM public.media_slot_envelope(u.id,slot_row.slot)
            OR slot_row.canonical_bytes<>octet_length(public.storage_canonical_json_v1(slot_row.envelope)) THEN
            RAISE EXCEPTION 'media_slot_invalid' USING ERRCODE='23514'; END IF;
    END LOOP;
    RETURN NULL;
END""")

_function("media_equal_guard", "", r"""
DECLARE tenant_uuid uuid; upload_uuid uuid; s public.media_source_usage;t public.media_tenant_usage;m public.media_resource_usage;
BEGIN
    IF TG_RELID NOT IN ('public.media_uploads'::regclass,'public.media_blobs'::regclass,'public.media_scan_jobs'::regclass,
        'public.media_metadata_slots'::regclass,'public.media_storage_admissions'::regclass,'public.media_storage_allocations'::regclass,
        'public.media_storage_measurements'::regclass,'public.media_source_usage'::regclass,'public.media_tenant_usage'::regclass,
        'public.media_account_usage'::regclass,'public.media_receive_controls'::regclass,'public.media_receive_sessions'::regclass,
        'public.media_resource_usage'::regclass) THEN RAISE EXCEPTION 'media_trigger_scope' USING ERRCODE='42501'; END IF;
    IF TG_TABLE_NAME='media_receive_sessions' THEN
        IF NOT EXISTS(SELECT 1 FROM public.media_receive_sessions WHERE session_id=NEW.session_id AND held=measured_held) THEN
            RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
        RETURN NEW;
    END IF;
    tenant_uuid:=NEW.tenant_id;
    IF TG_TABLE_NAME='media_account_usage' THEN
        IF NOT EXISTS(SELECT 1 FROM public.media_account_usage WHERE tenant_id=tenant_uuid AND account_id=NEW.account_id AND pending=measured_pending) THEN
            RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    END IF;
    IF TG_TABLE_NAME='media_uploads' THEN upload_uuid:=NEW.id;
    ELSIF TG_TABLE_NAME IN('media_blobs','media_scan_jobs','media_metadata_slots','media_storage_admissions','media_storage_allocations','media_storage_measurements','media_receive_controls') THEN upload_uuid:=NEW.upload_id;
    END IF;
    IF upload_uuid IS NOT NULL THEN PERFORM public.media_verify_object(upload_uuid); END IF;
    SELECT * INTO s FROM public.media_source_usage WHERE tenant_id=tenant_uuid;
    SELECT * INTO t FROM public.media_tenant_usage WHERE tenant_id=tenant_uuid;
    SELECT * INTO m FROM public.media_resource_usage WHERE tenant_id=tenant_uuid;
    IF s.tenant_id IS NULL AND t.tenant_id IS NULL THEN
        IF EXISTS(SELECT 1 FROM public.media_uploads WHERE tenant_id=tenant_uuid) OR m.tenant_id IS NULL
            OR ROW(m.media_payload_reserved_bytes,m.media_payload_retained_bytes,m.media_metadata_reserved_bytes,m.media_metadata_retained_bytes)
                IS DISTINCT FROM ROW(0::bigint,0::bigint,0::bigint,0::bigint) THEN
            RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514'; END IF;
    ELSIF s.tenant_id IS NULL OR t.tenant_id IS NULL OR m.tenant_id IS NULL
        OR ROW(s.payload_reserved,s.payload_retained,s.metadata_reserved,s.metadata_retained,s.objects,s.pending,s.jobs,s.receives)
            IS DISTINCT FROM ROW(m.media_payload_reserved_bytes,m.media_payload_retained_bytes,m.media_metadata_reserved_bytes,m.media_metadata_retained_bytes,t.objects,t.pending,t.jobs,t.receives) THEN
        RAISE EXCEPTION 'media_integrity' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END""", result="trigger")

FUNCTION_SQL = tuple(statement for _, statement in FUNCTIONS)
FUNCTION_SIGNATURES = tuple(signature for signature, _ in FUNCTIONS)
RUNTIME_SIGNATURES = tuple(signature for signature, _ in FUNCTIONS if signature.split("(", 1)[0].split(".")[-1] in RUNTIME_NAMES)
MAINTENANCE_SIGNATURES = tuple(signature for signature, _ in FUNCTIONS if signature.split("(", 1)[0].split(".")[-1] in MAINTENANCE_NAMES)
TRIGGER_SQL = (
    *(f"CREATE TRIGGER media_protected_guard BEFORE INSERT OR UPDATE OR DELETE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.media_protected_guard()" for table in TABLES),
    *(f"CREATE TRIGGER media_source_delta AFTER INSERT OR UPDATE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.media_source_delta()" for table in SOURCE_TABLES),
    "CREATE TRIGGER media_allocation_delta AFTER INSERT OR UPDATE ON public.media_storage_allocations FOR EACH ROW EXECUTE FUNCTION public.media_allocation_delta()",
    *(f"CREATE CONSTRAINT TRIGGER media_equal_guard AFTER INSERT OR UPDATE ON public.{table} DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.media_equal_guard()" for table in (*TABLES, "media_resource_usage")),
)



