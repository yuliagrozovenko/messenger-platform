"""Forward0030 process-ownership candidate; importing this file executes no DDL.

The immutable0029 functions are called, never replaced. SQL trusts only the
separate supervisor capability to attest an already observed physical death;
neither a PID nor a deadline is death evidence. This candidate is not enabled.
"""

OWNER_ROLE = "messenger_media_storage_owner"
SUPERVISOR_ROLE = "messenger_media_supervisor"
TABLES = ("media_process_domain", "media_process_owners", "media_receive_ownership")
UNBOUND_NAMES = ("media_receive_claim", "media_receive_release", "media_bytes_commit")
MAX_OWNERS = 4096
MAX_HOST_OWNERS = 256
MAX_OWNER_RECEIVES = 8
MAX_BATCH = 100
DRIVER = "windows-retained-v1"
NIL = "00000000-0000-0000-0000-000000000000"
CHECKS = {
    "domain": f"""singleton AND isfinite(created_at) AND (
        (NOT active AND domain_id IS NULL AND activation_epoch=0 AND activated_at IS NULL
            AND database_oid IS NULL AND database_name IS NULL)
        OR (active AND domain_id IS NOT NULL AND domain_id<>'{NIL}'::uuid AND activation_epoch>0
            AND activated_at IS NOT NULL AND isfinite(activated_at)
            AND database_oid IS NOT NULL AND database_name IS NOT NULL
            AND database_oid BETWEEN 1 AND 4294967295 AND octet_length(database_name) BETWEEN 1 AND 63))""",
    "owner": f"""domain_id<>'{NIL}'::uuid AND owner_id<>'{NIL}'::uuid
        AND supervisor_id<>'{NIL}'::uuid AND host_id<>'{NIL}'::uuid AND supervisor_epoch>0
        AND driver='windows-retained-v1' AND native_pid BETWEEN 1 AND 4294967295
        AND native_birth BETWEEN 1 AND 18446744073709551615 AND octet_length(secret_verifier)=32
        AND isfinite(registered_at) AND state IN('alive','dead') AND (
            (state='alive' AND dead_at IS NULL AND exit_code IS NULL)
            OR (state='dead' AND dead_at IS NOT NULL AND isfinite(dead_at) AND dead_at>=registered_at
                AND exit_code IS NOT NULL AND exit_code BETWEEN 0 AND 4294967295))""",
    "binding": f"""domain_id<>'{NIL}'::uuid AND owner_id<>'{NIL}'::uuid
        AND generation BETWEEN 1 AND 32 AND isfinite(bound_at)""",
}

SCHEMA_SQL = (
    f"""CREATE TABLE public.media_process_domain (
        singleton boolean PRIMARY KEY DEFAULT true,domain_id uuid UNIQUE,active boolean NOT NULL DEFAULT false,
        activation_epoch bigint NOT NULL DEFAULT 0,created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        activated_at timestamptz,database_oid bigint,database_name text,
        CONSTRAINT ck_media_process_domain CHECK({CHECKS['domain']}))""",
    f"""CREATE TABLE public.media_process_owners (
        owner_id uuid PRIMARY KEY,domain_id uuid NOT NULL,supervisor_id uuid NOT NULL,supervisor_epoch bigint NOT NULL,
        host_id uuid NOT NULL,driver text NOT NULL,native_pid bigint NOT NULL,native_birth numeric(20,0) NOT NULL,
        secret_verifier bytea NOT NULL,registered_at timestamptz NOT NULL,state text NOT NULL DEFAULT 'alive',
        dead_at timestamptz,exit_code bigint,UNIQUE(domain_id,owner_id),
        CONSTRAINT fk_media_process_domain FOREIGN KEY(domain_id) REFERENCES public.media_process_domain(domain_id),
        CONSTRAINT ck_media_process_owner CHECK({CHECKS['owner']}))""",
    f"""CREATE TABLE public.media_receive_ownership (
        upload_id uuid PRIMARY KEY,tenant_id uuid NOT NULL,account_id uuid NOT NULL,conversation_id uuid NOT NULL,
        user_id uuid NOT NULL,membership_id uuid NOT NULL,session_id uuid NOT NULL,
        domain_id uuid NOT NULL,owner_id uuid NOT NULL,lease_id uuid NOT NULL,generation bigint NOT NULL,
        bound_at timestamptz NOT NULL,
        CONSTRAINT fk_media_receive_owner FOREIGN KEY(domain_id,owner_id)
            REFERENCES public.media_process_owners(domain_id,owner_id),
        CONSTRAINT fk_media_receive_owner_upload FOREIGN KEY(tenant_id,account_id,conversation_id,upload_id)
            REFERENCES public.media_uploads(tenant_id,account_id,conversation_id,id) DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT fk_media_receive_owner_session FOREIGN KEY(user_id,session_id) REFERENCES public.user_sessions(user_id,id),
        CONSTRAINT ck_media_receive_ownership CHECK({CHECKS['binding']}))""",
    "CREATE INDEX ix_media_process_owner_host ON public.media_process_owners(host_id,registered_at,owner_id)",
    "CREATE INDEX ix_media_process_owner_prune ON public.media_process_owners(state,registered_at,owner_id)",
    "CREATE INDEX ix_media_receive_owner_discovery ON public.media_receive_ownership(domain_id,owner_id,upload_id)",
    "INSERT INTO public.media_process_domain(singleton) VALUES(true)",
)

FUNCTIONS = []


def _function(name, arguments, body, *, result="jsonb", invoker=False):
    types = ",".join(item.strip().split(" ", 1)[1] for item in arguments.split(",") if item.strip())
    signature = f"public.{name}({types})"
    security = "INVOKER" if invoker else "DEFINER"
    FUNCTIONS.append((signature, f"CREATE FUNCTION public.{name}({arguments}) RETURNS {result} LANGUAGE plpgsql "
        f"SECURITY {security} SET search_path=pg_catalog AS $$\n#variable_conflict use_variable\n{body}\n$$"))


_AUTH = "domain_uuid uuid,owner_uuid uuid,owner_secret text"
_SCOPE = "tenant_uuid uuid,account_uuid uuid,conversation_uuid uuid,actor jsonb,upload_uuid uuid"

_function("media_process_require_rc", "", """
BEGIN
    IF current_setting('transaction_isolation') IS DISTINCT FROM 'read committed' THEN
        RAISE EXCEPTION 'media_process_isolation' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END""")

_function("media_process_auth", _AUTH+",exclusive_owner boolean", rf"""
DECLARE d public.media_process_domain;o public.media_process_owners;db_oid bigint;
BEGIN
    IF exclusive_owner THEN PERFORM public.media_process_require_rc(); END IF;
    IF domain_uuid IS NULL OR domain_uuid='{NIL}'::uuid OR owner_uuid IS NULL OR owner_uuid='{NIL}'::uuid
        OR owner_secret IS NULL OR octet_length(owner_secret)<>64 OR owner_secret !~ '^[0-9a-f]{{64}}$' THEN
        RAISE EXCEPTION 'media_process_owner_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO d FROM public.media_process_domain WHERE singleton FOR SHARE;
    SELECT oid::bigint INTO db_oid FROM pg_database WHERE datname=current_database();
    IF NOT FOUND OR NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid
        OR d.database_oid IS DISTINCT FROM db_oid OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    IF exclusive_owner THEN
        SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR NO KEY UPDATE;
    ELSE
        SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR SHARE;
    END IF;
    IF o.owner_id IS NULL OR o.domain_id IS DISTINCT FROM domain_uuid OR o.state<>'alive'
        OR o.secret_verifier IS DISTINCT FROM sha256(decode(owner_secret,'hex')) THEN
        RAISE EXCEPTION 'media_process_owner_invalid' USING ERRCODE='42501'; END IF;
    RETURN NULL;
END""")

_function("media_process_owner_verify", _AUTH, """
BEGIN
    PERFORM public.media_process_auth(domain_uuid,owner_uuid,owner_secret,false);
    RETURN jsonb_build_object('verified',true);
END""")

_function("media_process_owner_lock", _AUTH, """
BEGIN
    PERFORM public.media_process_auth(domain_uuid,owner_uuid,owner_secret,true);
    RETURN jsonb_build_object('verified',true);
END""")

_function("media_process_domain_activate", "expected_domain_uuid uuid,new_domain_uuid uuid", rf"""
DECLARE d public.media_process_domain;db_oid bigint;
BEGIN
    PERFORM public.media_process_require_rc();
    IF new_domain_uuid IS NULL OR new_domain_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_process_domain_invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR UPDATE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF d.active AND d.domain_id=new_domain_uuid AND d.database_oid=db_oid AND d.database_name=current_database() THEN
        RETURN jsonb_build_object('activated',false,'domain_id',d.domain_id); END IF;
    IF d.domain_id IS DISTINCT FROM expected_domain_uuid OR d.domain_id IS NOT DISTINCT FROM new_domain_uuid
        OR EXISTS(SELECT 1 FROM public.media_process_owners) OR EXISTS(SELECT 1 FROM public.media_receive_ownership)
        OR EXISTS(SELECT 1 FROM public.media_receive_controls WHERE state='held') THEN
        RAISE EXCEPTION 'media_process_domain_conflict' USING ERRCODE='23514'; END IF;
    UPDATE public.media_process_domain SET domain_id=new_domain_uuid,active=true,activation_epoch=activation_epoch+1,
        activated_at=clock_timestamp(),database_oid=db_oid,database_name=current_database() WHERE singleton;
    RETURN jsonb_build_object('activated',true,'domain_id',new_domain_uuid);
END""")

_REGISTER = ("domain_uuid uuid,owner_uuid uuid,owner_secret_verifier bytea,supervisor_uuid uuid,supervisor_epoch bigint,"
    "host_uuid uuid,driver text,native_pid bigint,native_birth numeric")
_function("media_process_owner_register", _REGISTER, rf"""
DECLARE d public.media_process_domain;o public.media_process_owners;db_oid bigint;given_host uuid:=host_uuid;
BEGIN
    PERFORM public.media_process_require_rc();
    IF owner_uuid IS NULL OR owner_uuid='{NIL}'::uuid OR supervisor_uuid IS NULL OR supervisor_uuid='{NIL}'::uuid
        OR host_uuid IS NULL OR host_uuid='{NIL}'::uuid OR supervisor_epoch IS NULL OR supervisor_epoch<=0
        OR owner_secret_verifier IS NULL OR octet_length(owner_secret_verifier)<>32
        OR driver IS DISTINCT FROM 'windows-retained-v1' OR native_pid IS NULL OR native_pid NOT BETWEEN 1 AND 4294967295
        OR native_birth IS NULL OR native_birth NOT BETWEEN 1 AND 18446744073709551615 OR native_birth<>trunc(native_birth) THEN
        RAISE EXCEPTION 'media_process_registration_invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR UPDATE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid OR d.database_oid IS DISTINCT FROM db_oid
        OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid;
    IF FOUND THEN
        IF o.state<>'alive' OR ROW(o.domain_id,o.supervisor_id,o.supervisor_epoch,o.host_id,o.driver,o.native_pid,o.native_birth,o.secret_verifier)
            IS DISTINCT FROM ROW(domain_uuid,supervisor_uuid,supervisor_epoch,host_uuid,driver,native_pid,native_birth,owner_secret_verifier) THEN
            RAISE EXCEPTION 'media_process_owner_conflict' USING ERRCODE='23514'; END IF;
        RETURN jsonb_build_object('registered',false); END IF;
    -- The domain mutex serializes bounded pruning, total-row caps and insert.
    DELETE FROM public.media_process_owners WHERE owner_id IN (
        SELECT p.owner_id FROM public.media_process_owners p WHERE p.state='dead'
            AND NOT EXISTS(SELECT 1 FROM public.media_receive_ownership b WHERE b.owner_id=p.owner_id)
        ORDER BY (p.host_id=given_host) DESC,p.registered_at,p.owner_id LIMIT 100);
    IF (SELECT count(*) FROM public.media_process_owners)>=4096
        OR (SELECT count(*) FROM public.media_process_owners WHERE host_id=given_host)>=256 THEN
        RAISE EXCEPTION 'media_process_registry_capacity' USING ERRCODE='23514'; END IF;
    INSERT INTO public.media_process_owners(owner_id,domain_id,supervisor_id,supervisor_epoch,host_id,driver,native_pid,native_birth,secret_verifier,registered_at)
        VALUES(owner_uuid,domain_uuid,supervisor_uuid,supervisor_epoch,host_uuid,driver,native_pid,native_birth,owner_secret_verifier,clock_timestamp());
    RETURN jsonb_build_object('registered',true);
END""")

_function("media_process_owner_mark_dead", "domain_uuid uuid,owner_uuid uuid,supervisor_uuid uuid,supervisor_epoch bigint,"
    "host_uuid uuid,driver text,native_pid bigint,native_birth numeric,exit_code bigint", """
DECLARE d public.media_process_domain;o public.media_process_owners;db_oid bigint;given_exit bigint:=exit_code;
BEGIN
    PERFORM public.media_process_require_rc();
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR SHARE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid OR d.database_oid IS DISTINCT FROM db_oid
        OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR UPDATE;
    IF o.owner_id IS NULL OR ROW(o.domain_id,o.supervisor_id,o.supervisor_epoch,o.host_id,o.driver,o.native_pid,o.native_birth)
        IS DISTINCT FROM ROW(domain_uuid,supervisor_uuid,supervisor_epoch,host_uuid,driver,native_pid,native_birth)
        OR exit_code IS NULL OR exit_code NOT BETWEEN 0 AND 4294967295 THEN
        RAISE EXCEPTION 'media_process_death_scope' USING ERRCODE='42501'; END IF;
    -- This capability trusts the controller's retained-handle observation.
    -- SQL never infers death from PID, birth, elapsed time or this exit code.
    IF o.state='dead' THEN
        IF o.exit_code IS DISTINCT FROM exit_code THEN RAISE EXCEPTION 'media_process_death_conflict' USING ERRCODE='23514'; END IF;
        RETURN jsonb_build_object('marked',false); END IF;
    UPDATE public.media_process_owners SET state='dead',dead_at=clock_timestamp(),exit_code=given_exit
        WHERE owner_id=owner_uuid;
    RETURN jsonb_build_object('marked',true);
END""")

_function("media_process_owner_discover", "domain_uuid uuid,owner_uuid uuid,after_upload_uuid uuid,maximum integer", rf"""
DECLARE d public.media_process_domain;o public.media_process_owners;items jsonb;db_oid bigint;
BEGIN
    IF owner_uuid IS NULL OR owner_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_process_owner_invalid' USING ERRCODE='42501'; END IF;
    IF maximum IS NULL OR maximum NOT BETWEEN 1 AND 100 THEN
        RAISE EXCEPTION 'media_process_batch_invalid' USING ERRCODE='23514'; END IF;
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR SHARE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid OR d.database_oid IS DISTINCT FROM db_oid
        OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR SHARE;
    IF o.owner_id IS NULL THEN RETURN jsonb_build_object('items','[]'::jsonb); END IF;
    IF o.domain_id IS DISTINCT FROM domain_uuid OR o.state<>'dead' THEN
        RAISE EXCEPTION 'media_process_not_dead' USING ERRCODE='42501'; END IF;
    SELECT coalesce(jsonb_agg(jsonb_build_object('upload_id',p.upload_id,'lease_id',p.lease_id,'generation',p.generation) ORDER BY p.upload_id),'[]'::jsonb)
        INTO items FROM (SELECT b.upload_id,b.lease_id,b.generation FROM public.media_receive_ownership b
            WHERE b.domain_id=domain_uuid AND b.owner_id=owner_uuid AND (after_upload_uuid IS NULL OR b.upload_id>after_upload_uuid)
            ORDER BY b.upload_id LIMIT maximum) p;
    RETURN jsonb_build_object('items',items);
END""")

_function("media_process_owner_retire", "domain_uuid uuid,owner_uuid uuid", rf"""
DECLARE d public.media_process_domain;o public.media_process_owners;db_oid bigint;
BEGIN
    PERFORM public.media_process_require_rc();
    IF owner_uuid IS NULL OR owner_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_process_owner_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR UPDATE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid OR d.database_oid IS DISTINCT FROM db_oid
        OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR UPDATE;
    IF NOT FOUND THEN RETURN jsonb_build_object('retired',false); END IF;
    IF o.domain_id IS DISTINCT FROM domain_uuid OR o.state<>'dead' THEN RAISE EXCEPTION 'media_process_not_dead' USING ERRCODE='42501'; END IF;
    IF EXISTS(SELECT 1 FROM public.media_receive_ownership WHERE owner_id=owner_uuid) THEN RETURN jsonb_build_object('retired',false); END IF;
    DELETE FROM public.media_process_owners WHERE owner_id=owner_uuid;
    RETURN jsonb_build_object('retired',true);
END""")

_function("media_process_receive_claim", _AUTH+","+_SCOPE+",ticket_uuid uuid,lease_uuid uuid", """
DECLARE result jsonb;r public.media_receive_controls;u public.media_uploads;b public.media_receive_ownership;
BEGIN
    PERFORM public.media_process_auth(domain_uuid,owner_uuid,owner_secret,true);
    -- Owner exclusivity makes this count and insert atomic across scopes.
    IF NOT EXISTS(SELECT 1 FROM public.media_receive_ownership WHERE upload_id=upload_uuid)
        AND (SELECT count(*) FROM public.media_receive_ownership WHERE owner_id=owner_uuid)>=8 THEN
        RAISE EXCEPTION 'media_process_receive_capacity' USING ERRCODE='23514'; END IF;
    result:=public.media_receive_claim(tenant_uuid,account_uuid,conversation_uuid,actor,upload_uuid,ticket_uuid,lease_uuid);
    SELECT * INTO STRICT r FROM public.media_receive_controls WHERE upload_id=upload_uuid;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    SELECT * INTO b FROM public.media_receive_ownership WHERE upload_id=upload_uuid;
    IF FOUND THEN
        IF ROW(b.domain_id,b.owner_id,b.tenant_id,b.account_id,b.conversation_id,b.session_id,b.lease_id,b.generation)
            IS DISTINCT FROM ROW(domain_uuid,owner_uuid,tenant_uuid,account_uuid,conversation_uuid,r.session_id,r.lease_id,r.generation) THEN
            RAISE EXCEPTION 'media_process_binding_conflict' USING ERRCODE='23514'; END IF;
    ELSE
        INSERT INTO public.media_receive_ownership(upload_id,tenant_id,account_id,conversation_id,user_id,membership_id,session_id,
            domain_id,owner_id,lease_id,generation,bound_at) VALUES(upload_uuid,tenant_uuid,account_uuid,conversation_uuid,
            u.uploader_user_id,u.uploader_membership_id,u.uploader_session_id,domain_uuid,owner_uuid,r.lease_id,r.generation,clock_timestamp());
    END IF;
    RETURN result;
END""")

_function("media_process_receive_release", _AUTH+","+_SCOPE+",lease_uuid uuid,lease_generation bigint", """
DECLARE b public.media_receive_ownership;u public.media_uploads;result jsonb;
BEGIN
    PERFORM public.media_process_auth(domain_uuid,owner_uuid,owner_secret,true);
    PERFORM public.media_actor_validate(actor);
    IF tenant_uuid IS NULL OR tenant_uuid::text IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'') THEN
        RAISE EXCEPTION 'media_scope' USING ERRCODE='42501'; END IF;
    PERFORM id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=account_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'media_not_found' USING ERRCODE='P0002'; END IF;
    PERFORM public.media_object_lock(tenant_uuid,account_uuid,conversation_uuid,upload_uuid);
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=upload_uuid;
    IF u.actor IS DISTINCT FROM actor THEN RAISE EXCEPTION 'media_ticket_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO b FROM public.media_receive_ownership WHERE upload_id=upload_uuid;
    IF b.upload_id IS NULL OR ROW(b.domain_id,b.owner_id,b.tenant_id,b.account_id,b.conversation_id,b.lease_id,b.generation)
        IS DISTINCT FROM ROW(domain_uuid,owner_uuid,tenant_uuid,account_uuid,conversation_uuid,lease_uuid,lease_generation) THEN
        RETURN jsonb_build_object('released',false); END IF;
    result:=public.media_receive_release(tenant_uuid,account_uuid,conversation_uuid,actor,upload_uuid,lease_uuid,lease_generation);
    IF result->'released'='true'::jsonb THEN DELETE FROM public.media_receive_ownership WHERE upload_id=upload_uuid; END IF;
    RETURN result;
END""")

_COMMIT = (",lease_uuid uuid,lease_generation bigint,plaintext_bytes bigint,plaintext_sha256 text,ciphertext bytea,"
    "payload_nonce bytea,wrapped_dek bytea,wrap_nonce bytea,key_id text,aad_version integer,wrap_version bigint")
_function("media_process_bytes_commit", _AUTH+","+_SCOPE+_COMMIT, """
DECLARE b public.media_receive_ownership;r public.media_receive_controls;result jsonb;
BEGIN
    PERFORM public.media_process_auth(domain_uuid,owner_uuid,owner_secret,true);
    SELECT * INTO r FROM public.media_receive_controls WHERE upload_id=upload_uuid;
    SELECT * INTO b FROM public.media_receive_ownership WHERE upload_id=upload_uuid;
    IF r.state='held' AND (b.upload_id IS NULL
        OR ROW(b.domain_id,b.owner_id,b.tenant_id,b.account_id,b.conversation_id,b.lease_id,b.generation)
            IS DISTINCT FROM ROW(domain_uuid,owner_uuid,tenant_uuid,account_uuid,conversation_uuid,lease_uuid,lease_generation)) THEN
        RAISE EXCEPTION 'media_process_binding_conflict' USING ERRCODE='23514'; END IF;
    -- Old committed replay remains immutable; it cannot recreate a binding.
    result:=public.media_bytes_commit(tenant_uuid,account_uuid,conversation_uuid,actor,upload_uuid,lease_uuid,lease_generation,
        plaintext_bytes,plaintext_sha256,ciphertext,payload_nonce,wrapped_dek,wrap_nonce,key_id,aad_version,wrap_version);
    DELETE FROM public.media_receive_ownership WHERE upload_id=upload_uuid AND domain_id=domain_uuid AND owner_id=owner_uuid
        AND lease_id=lease_uuid AND generation=lease_generation;
    RETURN result;
END""")

_function("media_process_receive_reap", "domain_uuid uuid,owner_uuid uuid,upload_uuid uuid,lease_uuid uuid,lease_generation bigint", rf"""
DECLARE d public.media_process_domain;o public.media_process_owners;b public.media_receive_ownership;u public.media_uploads;result jsonb;db_oid bigint;
BEGIN
    PERFORM public.media_process_require_rc();
    IF owner_uuid IS NULL OR owner_uuid='{NIL}'::uuid THEN
        RAISE EXCEPTION 'media_process_owner_invalid' USING ERRCODE='42501'; END IF;
    SELECT * INTO STRICT d FROM public.media_process_domain WHERE singleton FOR SHARE;
    SELECT oid::bigint INTO STRICT db_oid FROM pg_database WHERE datname=current_database();
    IF NOT d.active OR d.domain_id IS DISTINCT FROM domain_uuid OR d.database_oid IS DISTINCT FROM db_oid
        OR d.database_name IS DISTINCT FROM current_database() THEN
        RAISE EXCEPTION 'media_process_domain_inactive' USING ERRCODE='23514'; END IF;
    SELECT * INTO o FROM public.media_process_owners WHERE owner_id=owner_uuid FOR NO KEY UPDATE;
    IF o.owner_id IS NULL THEN RETURN jsonb_build_object('released',false); END IF;
    IF o.domain_id IS DISTINCT FROM domain_uuid OR o.state<>'dead' THEN
        RAISE EXCEPTION 'media_process_not_dead' USING ERRCODE='42501'; END IF;
    SELECT * INTO b FROM public.media_receive_ownership WHERE upload_id=upload_uuid;
    IF b.upload_id IS NULL OR ROW(b.domain_id,b.owner_id,b.lease_id,b.generation)
        IS DISTINCT FROM ROW(domain_uuid,owner_uuid,lease_uuid,lease_generation) THEN RETURN jsonb_build_object('released',false); END IF;
    SELECT * INTO STRICT u FROM public.media_uploads WHERE id=b.upload_id;
    -- One object per caller transaction. Derive original private actor inside
    -- the definer, without granting supervisor old RPC or ciphertext access.
    PERFORM set_config('app.tenant_id',b.tenant_id::text,true);
    result:=public.media_receive_release(b.tenant_id,b.account_id,b.conversation_id,u.actor,b.upload_id,b.lease_id,b.generation);
    IF result->'released'='true'::jsonb THEN DELETE FROM public.media_receive_ownership WHERE upload_id=b.upload_id; END IF;
    RETURN result;
END""")

_function("media_process_verify_binding", "upload_uuid uuid", """
DECLARE r public.media_receive_controls;b public.media_receive_ownership;u public.media_uploads;
BEGIN
    SELECT * INTO r FROM public.media_receive_controls WHERE upload_id=upload_uuid;
    SELECT * INTO b FROM public.media_receive_ownership WHERE upload_id=upload_uuid;
    IF r.state='held' THEN
        SELECT * INTO u FROM public.media_uploads WHERE id=upload_uuid;
        IF b.upload_id IS NULL OR u.id IS NULL
            OR ROW(b.tenant_id,b.account_id,b.conversation_id,b.upload_id,b.session_id,b.lease_id,b.generation,b.user_id,b.membership_id)
                IS DISTINCT FROM ROW(r.tenant_id,r.account_id,r.conversation_id,r.upload_id,r.session_id,r.lease_id,r.generation,u.uploader_user_id,u.uploader_membership_id)
            OR NOT EXISTS(SELECT 1 FROM public.media_process_owners o WHERE o.domain_id=b.domain_id AND o.owner_id=b.owner_id)
            OR b.session_id IS DISTINCT FROM u.uploader_session_id THEN
            RAISE EXCEPTION 'media_process_binding_integrity' USING ERRCODE='23514'; END IF;
    ELSIF b.upload_id IS NOT NULL THEN
        RAISE EXCEPTION 'media_process_binding_integrity' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END""")

_function("media_process_equal_guard", "", """
DECLARE target uuid;
BEGIN
    IF TG_TABLE_NAME NOT IN('media_receive_controls','media_receive_ownership') THEN
        RAISE EXCEPTION 'media_process_trigger_scope' USING ERRCODE='42501'; END IF;
    IF TG_OP='DELETE' THEN target:=OLD.upload_id; ELSE target:=NEW.upload_id; END IF;
    -- Re-read final rows, never validate a queued intermediate NEW image.
    PERFORM public.media_process_verify_binding(target);
    RETURN NULL;
END""", result="trigger")

_function("media_process_protected_guard", "", """
BEGIN
    IF TG_TABLE_NAME NOT IN('media_process_domain','media_process_owners','media_receive_ownership')
        OR current_user<>'messenger_media_storage_owner' THEN
        RAISE EXCEPTION 'media_process_protected' USING ERRCODE='42501'; END IF;
    IF TG_TABLE_NAME='media_process_domain' THEN
        IF TG_OP<>'UPDATE' OR NEW.singleton IS DISTINCT FROM OLD.singleton OR NEW.created_at IS DISTINCT FROM OLD.created_at
            OR NEW.activation_epoch<>OLD.activation_epoch+1 OR NOT NEW.active
            OR EXISTS(SELECT 1 FROM public.media_process_owners) OR EXISTS(SELECT 1 FROM public.media_receive_ownership) THEN
            RAISE EXCEPTION 'media_process_domain_conflict' USING ERRCODE='23514'; END IF;
    ELSIF TG_TABLE_NAME='media_process_owners' THEN
        IF TG_OP='DELETE' THEN
            IF OLD.state<>'dead' OR EXISTS(SELECT 1 FROM public.media_receive_ownership WHERE owner_id=OLD.owner_id) THEN
                RAISE EXCEPTION 'media_process_not_dead' USING ERRCODE='42501'; END IF;
        ELSIF TG_OP='UPDATE' THEN
            IF OLD.state<>'alive' OR NEW.state<>'dead'
                OR (to_jsonb(NEW)-ARRAY['state','dead_at','exit_code']) IS DISTINCT FROM (to_jsonb(OLD)-ARRAY['state','dead_at','exit_code']) THEN
                RAISE EXCEPTION 'media_process_owner_immutable' USING ERRCODE='23514'; END IF;
        ELSIF NEW.state<>'alive' THEN RAISE EXCEPTION 'media_process_registration_invalid' USING ERRCODE='23514';
        END IF;
    ELSIF TG_OP='UPDATE' THEN
        RAISE EXCEPTION 'media_process_binding_immutable' USING ERRCODE='23514';
    END IF;
    IF TG_OP='DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END""", result="trigger", invoker=True)

RUNTIME_NAMES = ("media_process_owner_verify", "media_process_owner_lock", "media_process_receive_claim",
    "media_process_receive_release", "media_process_bytes_commit")
SUPERVISOR_NAMES = ("media_process_domain_activate", "media_process_owner_register", "media_process_owner_mark_dead",
    "media_process_owner_discover", "media_process_receive_reap", "media_process_owner_retire")
FUNCTION_SQL = tuple(statement for _, statement in FUNCTIONS)
FUNCTION_SIGNATURES = tuple(signature for signature, _ in FUNCTIONS)
RUNTIME_SIGNATURES = tuple(signature for signature in FUNCTION_SIGNATURES if signature.split("(", 1)[0].split(".")[-1] in RUNTIME_NAMES)
SUPERVISOR_SIGNATURES = tuple(signature for signature in FUNCTION_SIGNATURES if signature.split("(", 1)[0].split(".")[-1] in SUPERVISOR_NAMES)
TRIGGER_SQL = (
    *(f"CREATE TRIGGER media_process_protected_guard BEFORE INSERT OR UPDATE OR DELETE ON public.{table} "
        "FOR EACH ROW EXECUTE FUNCTION public.media_process_protected_guard()" for table in TABLES),
    *(f"CREATE CONSTRAINT TRIGGER media_process_equal_guard AFTER INSERT OR UPDATE OR DELETE ON public.{table} "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.media_process_equal_guard()"
        for table in ("media_receive_controls", "media_receive_ownership")),
)
