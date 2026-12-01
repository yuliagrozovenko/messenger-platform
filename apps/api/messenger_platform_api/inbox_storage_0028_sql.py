"""Immutable 0028 SQL snapshot. No runtime imports or automatic DDL execution.

The shadow is incrementally measured source, not a second charge. Only prepare
and charge are runtime capabilities. Proof rows use the server's top-level xid,
including when a source insert happens inside a SAVEPOINT. Logical occupancy
does not include these finite per-source proof rows or database overhead.
"""

OWNER_ROLE = "messenger_media_storage_owner"
PROTECTED_TABLES = ("media_resource_usage", "inbox_storage_births",
    "inbox_storage_receipt_charges", "storage_cleanup_transitions")
SOURCE_TABLES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions",
    "inbox_read_markers", "inbox_mention_receipts", "inbox_labels",
    "inbox_saved_replies", "inbox_saved_reply_revisions", "inbox_changes")
SOURCE_READ_TABLES = (*SOURCE_TABLES, "inbox_resource_usage", "billing_subscriptions", "billing_periods")
OWNER_POLICY_TABLES = (*PROTECTED_TABLES, *SOURCE_READ_TABLES)
RUNTIME_SIGNATURES = ("public.inbox_storage_prepare(uuid)",
    "public.inbox_storage_charge(uuid,bigint,bigint,bigint,bigint,bigint,bigint,bigint,bigint,uuid)")
TRIGGER_FUNCTIONS = ("inbox_storage_protected_guard", "inbox_storage_source_delta",
    "inbox_storage_equal_guard", "inbox_storage_parent_receipt_guard", "inbox_storage_receipt_guard",
    "inbox_storage_cleanup_guard")
FUNCTION_SIGNATURES = (*RUNTIME_SIGNATURES, *(f"public.{name}()" for name in TRIGGER_FUNCTIONS))

SCHEMA_SQL = (
    """CREATE TABLE public.media_resource_usage (
        tenant_id uuid PRIMARY KEY REFERENCES public.workspaces(id),
        inbox_measured_bytes bigint NOT NULL DEFAULT 0,
        inbox_measured_notes bigint NOT NULL DEFAULT 0,
        inbox_measured_revisions bigint NOT NULL DEFAULT 0,
        inbox_measured_mentions bigint NOT NULL DEFAULT 0,
        inbox_measured_markers bigint NOT NULL DEFAULT 0,
        inbox_measured_labels bigint NOT NULL DEFAULT 0,
        inbox_measured_saved_replies bigint NOT NULL DEFAULT 0,
        inbox_measured_changes bigint NOT NULL DEFAULT 0,
        media_payload_reserved_bytes bigint NOT NULL DEFAULT 0,
        media_payload_retained_bytes bigint NOT NULL DEFAULT 0,
        media_metadata_reserved_bytes bigint NOT NULL DEFAULT 0,
        media_metadata_retained_bytes bigint NOT NULL DEFAULT 0,
        prepared_xid numeric(20,0) NOT NULL DEFAULT 0,
        policy_version integer NOT NULL DEFAULT 1,
        updated_at timestamptz NOT NULL DEFAULT now(),
        CONSTRAINT ck_media_resource_bounds CHECK (inbox_measured_bytes>=0 AND inbox_measured_notes>=0
            AND inbox_measured_revisions>=0 AND inbox_measured_mentions>=0 AND inbox_measured_markers>=0
            AND inbox_measured_labels>=0 AND inbox_measured_saved_replies>=0 AND inbox_measured_changes>=0
            AND media_payload_reserved_bytes=0 AND media_payload_retained_bytes=0
            AND media_metadata_reserved_bytes=0 AND media_metadata_retained_bytes=0
            AND prepared_xid BETWEEN 0 AND 18446744073709551615 AND policy_version=1 AND isfinite(updated_at)))""",
    """CREATE TABLE public.inbox_storage_births (
        tenant_id uuid NOT NULL REFERENCES public.workspaces(id), account_id uuid NOT NULL,
        family text NOT NULL, object_id uuid NOT NULL, conversation_id uuid, note_id uuid, label_id uuid, saved_reply_id uuid,
        born_xid numeric(20,0) NOT NULL, born_at timestamptz NOT NULL,
        PRIMARY KEY(tenant_id,family,object_id),
        CONSTRAINT fk_inbox_storage_birth_note FOREIGN KEY(tenant_id,account_id,conversation_id,note_id)
            REFERENCES public.inbox_notes(tenant_id,account_id,conversation_id,id),
        CONSTRAINT fk_inbox_storage_birth_label FOREIGN KEY(tenant_id,account_id,label_id)
            REFERENCES public.inbox_labels(tenant_id,account_id,id),
        CONSTRAINT fk_inbox_storage_birth_reply FOREIGN KEY(tenant_id,account_id,saved_reply_id)
            REFERENCES public.inbox_saved_replies(tenant_id,account_id,id),
        CONSTRAINT ck_inbox_storage_birth_scope CHECK (
            (family='note' AND note_id=object_id AND conversation_id IS NOT NULL AND note_id IS NOT NULL AND label_id IS NULL AND saved_reply_id IS NULL)
            OR (family='label' AND label_id=object_id AND label_id IS NOT NULL AND conversation_id IS NULL AND note_id IS NULL AND saved_reply_id IS NULL)
            OR (family='saved_reply' AND saved_reply_id=object_id AND saved_reply_id IS NOT NULL AND conversation_id IS NULL AND note_id IS NULL AND label_id IS NULL)),
        CONSTRAINT ck_inbox_storage_birth_xid CHECK (born_xid BETWEEN 1 AND 18446744073709551615 AND isfinite(born_at)))""",
    """CREATE TABLE public.inbox_storage_receipt_charges (
        receipt_id uuid PRIMARY KEY REFERENCES public.inbox_changes(id),
        tenant_id uuid NOT NULL REFERENCES public.workspaces(id), account_id uuid NOT NULL,
        receipt_sequence bigint NOT NULL, inserted_xid numeric(20,0) NOT NULL,
        canonical_bytes bigint NOT NULL, charged boolean NOT NULL DEFAULT false,
        CONSTRAINT fk_inbox_storage_receipt_scope FOREIGN KEY(tenant_id,account_id,receipt_sequence)
            REFERENCES public.inbox_changes(tenant_id,account_id,sequence),
        CONSTRAINT ck_inbox_storage_receipt_bounds CHECK (inserted_xid BETWEEN 1 AND 18446744073709551615
            AND canonical_bytes BETWEEN 1 AND 32768 AND receipt_sequence>0))""",
    """CREATE TABLE public.storage_cleanup_transitions (
        tenant_id uuid NOT NULL REFERENCES public.workspaces(id), account_id uuid NOT NULL,
        family text NOT NULL, object_id uuid NOT NULL, conversation_id uuid, note_id uuid, label_id uuid, saved_reply_id uuid,
        terminal_version bigint NOT NULL, transition_xid numeric(20,0) NOT NULL,
        transitioned_at timestamptz NOT NULL, cleanup_exempt boolean NOT NULL,
        receipt_id uuid REFERENCES public.inbox_changes(id), receipt_sequence bigint,
        canonical_bytes bigint NOT NULL DEFAULT 0, bound_at timestamptz,
        PRIMARY KEY(tenant_id,family,object_id), CONSTRAINT uq_storage_cleanup_receipt UNIQUE(receipt_id),
        CONSTRAINT fk_storage_cleanup_note FOREIGN KEY(tenant_id,account_id,conversation_id,note_id)
            REFERENCES public.inbox_notes(tenant_id,account_id,conversation_id,id),
        CONSTRAINT fk_storage_cleanup_label FOREIGN KEY(tenant_id,account_id,label_id)
            REFERENCES public.inbox_labels(tenant_id,account_id,id),
        CONSTRAINT fk_storage_cleanup_reply FOREIGN KEY(tenant_id,account_id,saved_reply_id)
            REFERENCES public.inbox_saved_replies(tenant_id,account_id,id),
        CONSTRAINT fk_storage_cleanup_receipt_scope FOREIGN KEY(tenant_id,account_id,receipt_sequence)
            REFERENCES public.inbox_changes(tenant_id,account_id,sequence),
        CONSTRAINT ck_storage_cleanup_scope CHECK (
            (family='note' AND note_id=object_id AND conversation_id IS NOT NULL AND note_id IS NOT NULL AND label_id IS NULL AND saved_reply_id IS NULL)
            OR (family='label' AND label_id=object_id AND label_id IS NOT NULL AND conversation_id IS NULL AND note_id IS NULL AND saved_reply_id IS NULL)
            OR (family='saved_reply' AND saved_reply_id=object_id AND saved_reply_id IS NOT NULL AND conversation_id IS NULL AND note_id IS NULL AND label_id IS NULL)),
        CONSTRAINT ck_storage_cleanup_binding CHECK (terminal_version>1 AND transition_xid BETWEEN 1 AND 18446744073709551615
            AND isfinite(transitioned_at) AND ((receipt_id IS NULL AND receipt_sequence IS NULL AND canonical_bytes=0 AND bound_at IS NULL)
                OR (receipt_id IS NOT NULL AND receipt_sequence IS NOT NULL AND receipt_sequence>0
                    AND canonical_bytes BETWEEN 1 AND 16384 AND bound_at IS NOT NULL AND isfinite(bound_at)))))""",
    "CREATE UNIQUE INDEX uq_inbox_storage_note_receipt ON public.inbox_changes(tenant_id,account_id,note_id,object_version) WHERE note_id IS NOT NULL",
    "CREATE UNIQUE INDEX uq_inbox_storage_label_receipt ON public.inbox_changes(tenant_id,account_id,label_id,object_version) WHERE label_id IS NOT NULL",
    "CREATE UNIQUE INDEX uq_inbox_storage_reply_receipt ON public.inbox_changes(tenant_id,account_id,saved_reply_id,object_version) WHERE saved_reply_id IS NOT NULL",
)

# Full reconstruction belongs only to upgrade/audit/restore, never an RPC.
PREFLIGHT_SQL = """DO $$
DECLARE item record; receipt public.inbox_changes; usage public.inbox_resource_usage; measured record;
BEGIN
    FOR receipt IN SELECT change.* FROM public.inbox_changes change LOOP
        IF octet_length(public.inbox_change_metadata_v1(receipt))<>receipt.retained_metadata_bytes THEN
            RAISE EXCEPTION 'inbox_storage_canonical_preflight' USING ERRCODE='23514';
        END IF;
    END LOOP;
    FOR item IN SELECT id FROM public.workspaces LOOP
        SELECT * INTO usage FROM public.inbox_resource_usage WHERE tenant_id=item.id;
        SELECT
            (SELECT coalesce(sum(original_content_bytes),0) FROM public.inbox_note_revisions WHERE tenant_id=item.id AND body IS NOT NULL)
            +(SELECT coalesce(sum(original_content_bytes),0) FROM public.inbox_saved_reply_revisions WHERE tenant_id=item.id AND body IS NOT NULL)
            +(SELECT coalesce(sum(retained_metadata_bytes),0) FROM public.inbox_changes WHERE tenant_id=item.id) AS bytes,
            (SELECT count(*) FROM public.inbox_notes WHERE tenant_id=item.id) AS notes,
            (SELECT count(*) FROM public.inbox_note_revisions WHERE tenant_id=item.id)
                +(SELECT count(*) FROM public.inbox_saved_reply_revisions WHERE tenant_id=item.id) AS revisions,
            (SELECT count(*) FROM public.inbox_note_mentions WHERE tenant_id=item.id) AS mentions,
            (SELECT count(*) FROM public.inbox_read_markers WHERE tenant_id=item.id)
                +(SELECT count(*) FROM public.inbox_mention_receipts WHERE tenant_id=item.id) AS markers,
            (SELECT count(*) FROM public.inbox_labels WHERE tenant_id=item.id) AS labels,
            (SELECT count(*) FROM public.inbox_saved_replies WHERE tenant_id=item.id) AS saved_replies,
            (SELECT count(*) FROM public.inbox_changes WHERE tenant_id=item.id) AS changes INTO measured;
        IF (usage.tenant_id IS NULL AND ROW(measured.bytes,measured.notes,measured.revisions,measured.mentions,
                measured.markers,measured.labels,measured.saved_replies,measured.changes) IS DISTINCT FROM ROW(0,0,0,0,0,0,0,0))
            OR (usage.tenant_id IS NOT NULL AND ROW(usage.retained_content_bytes,usage.notes,usage.revisions,usage.mentions,
                usage.markers,usage.labels,usage.saved_replies,usage.changes) IS DISTINCT FROM
                ROW(measured.bytes,measured.notes,measured.revisions,measured.mentions,measured.markers,measured.labels,measured.saved_replies,measured.changes)) THEN
            RAISE EXCEPTION 'inbox_storage_meter_preflight' USING ERRCODE='23514';
        END IF;
    END LOOP;
END $$"""
BACKFILL_SQL = """INSERT INTO public.media_resource_usage(tenant_id,inbox_measured_bytes,inbox_measured_notes,
    inbox_measured_revisions,inbox_measured_mentions,inbox_measured_markers,inbox_measured_labels,
    inbox_measured_saved_replies,inbox_measured_changes,updated_at)
SELECT tenant_id,retained_content_bytes,notes,revisions,mentions,markers,labels,saved_replies,changes,updated_at
FROM public.inbox_resource_usage"""

PREPARE_SQL = """CREATE FUNCTION public.inbox_storage_prepare(tenant_uuid uuid)
RETURNS public.inbox_resource_usage LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE subscription public.billing_subscriptions; usage public.inbox_resource_usage;
BEGIN
    IF tenant_uuid IS NULL OR tenant_uuid::text IS DISTINCT FROM nullif(current_setting('app.tenant_id',true),'') THEN
        RAISE EXCEPTION 'inbox_storage_scope' USING ERRCODE='42501';
    END IF;
    SELECT * INTO subscription FROM public.billing_subscriptions WHERE tenant_id=tenant_uuid FOR NO KEY UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'billing_not_initialized' USING ERRCODE='23514'; END IF;
    PERFORM id FROM public.billing_periods WHERE tenant_id=tenant_uuid AND subscription_id=subscription.id
        AND id=subscription.current_period_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'inbox_storage_period' USING ERRCODE='23514'; END IF;
    INSERT INTO public.inbox_resource_usage(tenant_id) VALUES(tenant_uuid) ON CONFLICT(tenant_id) DO NOTHING;
    SELECT * INTO STRICT usage FROM public.inbox_resource_usage WHERE tenant_id=tenant_uuid FOR UPDATE;
    INSERT INTO public.media_resource_usage(tenant_id) VALUES(tenant_uuid) ON CONFLICT(tenant_id) DO NOTHING;
    UPDATE public.media_resource_usage SET prepared_xid=pg_current_xact_id()::text::numeric,
        updated_at=clock_timestamp() WHERE tenant_id=tenant_uuid;
    RETURN usage;
END $$"""

CHARGE_SQL = """CREATE FUNCTION public.inbox_storage_charge(tenant_uuid uuid,bytes_delta bigint,
    notes_delta bigint DEFAULT 0,revisions_delta bigint DEFAULT 0,mentions_delta bigint DEFAULT 0,
    markers_delta bigint DEFAULT 0,labels_delta bigint DEFAULT 0,saved_replies_delta bigint DEFAULT 0,
    changes_delta bigint DEFAULT 0,receipt_uuid uuid DEFAULT NULL)
RETURNS public.inbox_resource_usage LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE usage public.inbox_resource_usage; measured public.media_resource_usage; cap bigint;
    receipt public.inbox_changes; proof public.inbox_storage_receipt_charges;
    transition public.storage_cleanup_transitions; family_name text; target_id uuid;
    exempt boolean := false; current_xid numeric := pg_current_xact_id()::text::numeric;
BEGIN
    usage := public.inbox_storage_prepare(tenant_uuid);
    IF bytes_delta IS NULL OR notes_delta IS NULL OR revisions_delta IS NULL OR mentions_delta IS NULL
        OR markers_delta IS NULL OR labels_delta IS NULL OR saved_replies_delta IS NULL OR changes_delta IS NULL
        OR least(bytes_delta,notes_delta,revisions_delta,mentions_delta,markers_delta,labels_delta,saved_replies_delta,changes_delta)<0 THEN
        RAISE EXCEPTION 'inbox_storage_charge_invalid' USING ERRCODE='23514';
    END IF;
    IF usage.notes::numeric+notes_delta>100000 OR usage.revisions::numeric+revisions_delta>500000
        OR usage.mentions::numeric+mentions_delta>1000000 OR usage.markers::numeric+markers_delta>200000
        OR usage.changes::numeric+changes_delta>1000000
        OR usage.labels::numeric+labels_delta>9223372036854775807
        OR usage.saved_replies::numeric+saved_replies_delta>9223372036854775807
        OR usage.retained_content_bytes::numeric+bytes_delta>9223372036854775807 THEN
        RAISE EXCEPTION 'inbox_resource_limit' USING ERRCODE='23514';
    END IF;
    IF receipt_uuid IS NOT NULL THEN
        SELECT * INTO receipt FROM public.inbox_changes WHERE tenant_id=tenant_uuid AND id=receipt_uuid;
        SELECT * INTO proof FROM public.inbox_storage_receipt_charges WHERE tenant_id=tenant_uuid AND receipt_id=receipt_uuid FOR UPDATE;
        IF receipt.id IS NULL OR proof.receipt_id IS NULL OR proof.inserted_xid<>current_xid OR proof.charged
            OR proof.account_id<>receipt.account_id OR proof.receipt_sequence<>receipt.sequence
            OR proof.canonical_bytes<>bytes_delta OR bytes_delta<>receipt.retained_metadata_bytes
            OR bytes_delta<>octet_length(public.inbox_change_metadata_v1(receipt)) OR changes_delta<>1
            OR notes_delta<>0 OR revisions_delta<>0 OR mentions_delta<>0 OR markers_delta<>0
            OR labels_delta<>0 OR saved_replies_delta<>0 THEN
            RAISE EXCEPTION 'inbox_storage_charge_invalid' USING ERRCODE='23514';
        END IF;
        IF receipt.action IN ('note_redact','label_archive','saved_reply_archive') THEN
            IF bytes_delta>16384 THEN
                RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514';
            END IF;
            family_name := CASE receipt.action WHEN 'note_redact' THEN 'note' WHEN 'label_archive' THEN 'label' ELSE 'saved_reply' END;
            target_id := CASE family_name WHEN 'note' THEN receipt.note_id WHEN 'label' THEN receipt.label_id ELSE receipt.saved_reply_id END;
            SELECT * INTO transition FROM public.storage_cleanup_transitions WHERE tenant_id=tenant_uuid
                AND family=family_name AND object_id=target_id FOR UPDATE;
            IF transition.object_id IS NULL OR transition.account_id<>receipt.account_id
                OR transition.transition_xid<>current_xid OR transition.terminal_version<>receipt.object_version
                OR transition.receipt_id IS NOT NULL OR transition.conversation_id IS DISTINCT FROM receipt.conversation_id
                OR transition.note_id IS DISTINCT FROM receipt.note_id OR transition.label_id IS DISTINCT FROM receipt.label_id
                OR transition.saved_reply_id IS DISTINCT FROM receipt.saved_reply_id OR receipt.resource_metadata<>'{}'::jsonb THEN
                RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514';
            END IF;
            exempt := transition.cleanup_exempt;
            UPDATE public.storage_cleanup_transitions SET receipt_id=receipt.id,receipt_sequence=receipt.sequence,
                canonical_bytes=bytes_delta,bound_at=clock_timestamp()
                WHERE tenant_id=tenant_uuid AND family=family_name AND object_id=target_id;
        END IF;
    ELSIF changes_delta<>0 THEN
        RAISE EXCEPTION 'inbox_storage_charge_invalid' USING ERRCODE='23514';
    END IF;
    SELECT * INTO STRICT measured FROM public.media_resource_usage WHERE tenant_id=tenant_uuid;
    SELECT storage_bytes_limit INTO STRICT cap FROM public.billing_subscriptions WHERE tenant_id=tenant_uuid;
    IF bytes_delta>0 AND NOT exempt AND usage.retained_content_bytes::numeric+bytes_delta
        +measured.media_payload_reserved_bytes+measured.media_payload_retained_bytes
        +measured.media_metadata_reserved_bytes+measured.media_metadata_retained_bytes>cap THEN
        RAISE EXCEPTION 'inbox_storage_limit' USING ERRCODE='23514';
    END IF;
    UPDATE public.inbox_resource_usage SET retained_content_bytes=retained_content_bytes+bytes_delta,
        notes=notes+notes_delta,revisions=revisions+revisions_delta,mentions=mentions+mentions_delta,
        markers=markers+markers_delta,labels=labels+labels_delta,saved_replies=saved_replies+saved_replies_delta,
        changes=changes+changes_delta,updated_at=clock_timestamp() WHERE tenant_id=tenant_uuid RETURNING * INTO usage;
    IF receipt_uuid IS NOT NULL THEN
        UPDATE public.inbox_storage_receipt_charges SET charged=true WHERE receipt_id=receipt_uuid AND tenant_id=tenant_uuid;
    END IF;
    RETURN usage;
END $$"""

PROTECTED_GUARD_SQL = """CREATE FUNCTION public.inbox_storage_protected_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path=pg_catalog AS $$
BEGIN
    IF TG_RELID NOT IN ('public.media_resource_usage'::regclass,'public.inbox_storage_births'::regclass,
        'public.inbox_storage_receipt_charges'::regclass,'public.storage_cleanup_transitions'::regclass) THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    IF current_user<>'messenger_media_storage_owner' OR TG_OP='DELETE' THEN
        RAISE EXCEPTION 'inbox_storage_protected' USING ERRCODE='42501';
    END IF;
    IF TG_OP='UPDATE' THEN
        IF TG_TABLE_NAME='inbox_storage_births' THEN
            RAISE EXCEPTION 'inbox_storage_protected' USING ERRCODE='23514';
        ELSIF TG_TABLE_NAME='inbox_storage_receipt_charges' THEN
            IF OLD.charged OR NOT NEW.charged OR (to_jsonb(OLD)-'charged') IS DISTINCT FROM (to_jsonb(NEW)-'charged') THEN
                RAISE EXCEPTION 'inbox_storage_charge_invalid' USING ERRCODE='23514';
            END IF;
        ELSIF TG_TABLE_NAME='storage_cleanup_transitions' THEN
            IF OLD.receipt_id IS NOT NULL OR NEW.receipt_id IS NULL OR
                (to_jsonb(OLD)-'receipt_id'-'receipt_sequence'-'canonical_bytes'-'bound_at') IS DISTINCT FROM
                (to_jsonb(NEW)-'receipt_id'-'receipt_sequence'-'canonical_bytes'-'bound_at') THEN
                RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514';
            END IF;
        ELSIF NEW.tenant_id<>OLD.tenant_id OR NEW.policy_version<>OLD.policy_version THEN
            RAISE EXCEPTION 'inbox_storage_protected' USING ERRCODE='23514';
        END IF;
    END IF;
    RETURN NEW;
END $$"""

SOURCE_DELTA_SQL = """CREATE FUNCTION public.inbox_storage_source_delta() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE delta_bytes bigint := 0; delta_notes bigint := 0; delta_revisions bigint := 0;
    delta_mentions bigint := 0; delta_markers bigint := 0; delta_labels bigint := 0;
    delta_replies bigint := 0; delta_changes bigint := 0; physical_purge boolean := false;
    current_xid numeric := pg_current_xact_id()::text::numeric; prepared numeric;
    family_name text; conversation_uuid uuid; note_uuid uuid; label_uuid uuid; reply_uuid uuid;
    terminal boolean := false; birth numeric;
BEGIN
    IF TG_RELID NOT IN ('public.inbox_notes'::regclass,'public.inbox_note_revisions'::regclass,
        'public.inbox_note_mentions'::regclass,'public.inbox_read_markers'::regclass,'public.inbox_mention_receipts'::regclass,
        'public.inbox_labels'::regclass,'public.inbox_saved_replies'::regclass,'public.inbox_saved_reply_revisions'::regclass,
        'public.inbox_changes'::regclass) THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    IF TG_OP='DELETE' THEN RAISE EXCEPTION 'inbox_storage_source_immutable' USING ERRCODE='23514'; END IF;
    IF TG_TABLE_NAME IN ('inbox_note_revisions','inbox_saved_reply_revisions') AND TG_OP='UPDATE' THEN
        -- The unchanged old BEFORE revision guard authenticates the purge owner
        -- and exact physical NULL transition. Do not acquire billing locks here.
        IF OLD.body IS NOT NULL AND NEW.body IS NULL THEN
            physical_purge := true; delta_bytes := -OLD.original_content_bytes;
        ELSE RAISE EXCEPTION 'inbox_storage_source_immutable' USING ERRCODE='23514'; END IF;
    END IF;
    SELECT prepared_xid INTO prepared FROM public.media_resource_usage WHERE tenant_id=NEW.tenant_id;
    IF NOT physical_purge AND prepared IS DISTINCT FROM current_xid THEN
        RAISE EXCEPTION 'inbox_storage_prepare_required' USING ERRCODE='23514';
    END IF;
    PERFORM tenant_id FROM public.inbox_resource_usage WHERE tenant_id=NEW.tenant_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'inbox_storage_meter_missing' USING ERRCODE='23514'; END IF;
    IF TG_OP='INSERT' THEN
        CASE TG_TABLE_NAME
            WHEN 'inbox_notes' THEN delta_notes := 1;
            WHEN 'inbox_note_revisions','inbox_saved_reply_revisions' THEN
                delta_revisions := 1;
                IF NEW.body IS NOT NULL THEN delta_bytes := NEW.original_content_bytes; END IF;
            WHEN 'inbox_note_mentions' THEN delta_mentions := 1;
            WHEN 'inbox_read_markers','inbox_mention_receipts' THEN delta_markers := 1;
            WHEN 'inbox_labels' THEN delta_labels := 1;
            WHEN 'inbox_saved_replies' THEN delta_replies := 1;
            WHEN 'inbox_changes' THEN
                SELECT octet_length(public.inbox_change_metadata_v1(change)) INTO STRICT delta_bytes
                    FROM public.inbox_changes change WHERE change.id=NEW.id;
                delta_changes := 1;
                IF delta_bytes<>NEW.retained_metadata_bytes THEN
                    RAISE EXCEPTION 'inbox_storage_metadata_mismatch' USING ERRCODE='23514';
                END IF;
                INSERT INTO public.inbox_storage_receipt_charges(receipt_id,tenant_id,account_id,receipt_sequence,
                    inserted_xid,canonical_bytes) VALUES(NEW.id,NEW.tenant_id,NEW.account_id,NEW.sequence,current_xid,delta_bytes);
            ELSE RAISE EXCEPTION 'inbox_storage_source_unknown' USING ERRCODE='23514';
        END CASE;
    END IF;
    UPDATE public.media_resource_usage SET inbox_measured_bytes=inbox_measured_bytes+delta_bytes,
        inbox_measured_notes=inbox_measured_notes+delta_notes,inbox_measured_revisions=inbox_measured_revisions+delta_revisions,
        inbox_measured_mentions=inbox_measured_mentions+delta_mentions,inbox_measured_markers=inbox_measured_markers+delta_markers,
        inbox_measured_labels=inbox_measured_labels+delta_labels,inbox_measured_saved_replies=inbox_measured_saved_replies+delta_replies,
        inbox_measured_changes=inbox_measured_changes+delta_changes,updated_at=clock_timestamp() WHERE tenant_id=NEW.tenant_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'inbox_storage_meter_missing' USING ERRCODE='23514'; END IF;
    IF TG_TABLE_NAME IN ('inbox_notes','inbox_labels','inbox_saved_replies') THEN
        IF TG_TABLE_NAME='inbox_notes' THEN
            family_name := 'note'; conversation_uuid := NEW.conversation_id; note_uuid := NEW.id;
            IF TG_OP='UPDATE' THEN terminal := OLD.redacted_at IS NULL AND NEW.redacted_at IS NOT NULL; END IF;
        ELSIF TG_TABLE_NAME='inbox_labels' THEN
            family_name := 'label'; label_uuid := NEW.id;
            IF TG_OP='UPDATE' THEN
                terminal := OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL;
                IF terminal AND ROW(NEW.name,NEW.name_key,NEW.color) IS DISTINCT FROM ROW(OLD.name,OLD.name_key,OLD.color) THEN
                    RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514';
                END IF;
            END IF;
        ELSE
            family_name := 'saved_reply'; reply_uuid := NEW.id;
            IF TG_OP='UPDATE' THEN terminal := OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL; END IF;
        END IF;
        IF TG_OP='INSERT' THEN
            INSERT INTO public.inbox_storage_births(tenant_id,account_id,family,object_id,conversation_id,note_id,label_id,saved_reply_id,born_xid,born_at)
                VALUES(NEW.tenant_id,NEW.account_id,family_name,NEW.id,conversation_uuid,note_uuid,label_uuid,reply_uuid,current_xid,clock_timestamp());
        ELSIF terminal THEN
            SELECT born_xid INTO birth FROM public.inbox_storage_births WHERE tenant_id=NEW.tenant_id AND family=family_name AND object_id=NEW.id;
            INSERT INTO public.storage_cleanup_transitions(tenant_id,account_id,family,object_id,conversation_id,note_id,label_id,
                saved_reply_id,terminal_version,transition_xid,transitioned_at,cleanup_exempt)
                VALUES(NEW.tenant_id,NEW.account_id,family_name,NEW.id,conversation_uuid,note_uuid,label_uuid,reply_uuid,
                    NEW.version,current_xid,clock_timestamp(),birth IS DISTINCT FROM current_xid);
        END IF;
    END IF;
    RETURN NEW;
END $$"""

EQUAL_GUARD_SQL = """CREATE FUNCTION public.inbox_storage_equal_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE usage public.inbox_resource_usage; measured public.media_resource_usage;
BEGIN
    IF TG_RELID NOT IN ('public.inbox_notes'::regclass,'public.inbox_note_revisions'::regclass,
        'public.inbox_note_mentions'::regclass,'public.inbox_read_markers'::regclass,'public.inbox_mention_receipts'::regclass,
        'public.inbox_labels'::regclass,'public.inbox_saved_replies'::regclass,'public.inbox_saved_reply_revisions'::regclass,
        'public.inbox_changes'::regclass,'public.inbox_resource_usage'::regclass,'public.media_resource_usage'::regclass) THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    SELECT * INTO usage FROM public.inbox_resource_usage WHERE tenant_id=NEW.tenant_id;
    SELECT * INTO measured FROM public.media_resource_usage WHERE tenant_id=NEW.tenant_id;
    IF usage.tenant_id IS NULL OR measured.tenant_id IS NULL OR
        ROW(usage.retained_content_bytes,usage.notes,usage.revisions,usage.mentions,usage.markers,usage.labels,usage.saved_replies,usage.changes)
        IS DISTINCT FROM ROW(measured.inbox_measured_bytes,measured.inbox_measured_notes,measured.inbox_measured_revisions,
            measured.inbox_measured_mentions,measured.inbox_measured_markers,measured.inbox_measured_labels,
            measured.inbox_measured_saved_replies,measured.inbox_measured_changes) THEN
        RAISE EXCEPTION 'inbox_storage_meter_mismatch' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$"""

PARENT_RECEIPT_GUARD_SQL = """CREATE FUNCTION public.inbox_storage_parent_receipt_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE receipt public.inbox_changes; proof public.inbox_storage_receipt_charges; expected_action text; current_xid numeric := pg_current_xact_id()::text::numeric;
BEGIN
    IF TG_RELID NOT IN ('public.inbox_notes'::regclass,'public.inbox_labels'::regclass,'public.inbox_saved_replies'::regclass) THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    IF TG_TABLE_NAME='inbox_notes' THEN
        expected_action := CASE WHEN TG_OP='INSERT' THEN 'note_create' WHEN NEW.redacted_at IS NOT NULL THEN 'note_redact' ELSE 'note_edit' END;
        SELECT * INTO receipt FROM public.inbox_changes WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id
            AND note_id=NEW.id AND object_version=NEW.version;
    ELSIF TG_TABLE_NAME='inbox_labels' THEN
        expected_action := CASE WHEN TG_OP='INSERT' THEN 'label_create' WHEN NEW.archived_at IS NOT NULL THEN 'label_archive' ELSE 'label_edit' END;
        SELECT * INTO receipt FROM public.inbox_changes WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id
            AND label_id=NEW.id AND object_version=NEW.version;
        IF receipt.id IS NOT NULL AND expected_action<>'label_archive' AND receipt.resource_metadata IS DISTINCT FROM
            jsonb_build_object('label_name',NEW.name,'color',NEW.color) THEN
            RAISE EXCEPTION 'inbox_storage_parent_receipt' USING ERRCODE='23514';
        END IF;
    ELSE
        expected_action := CASE WHEN TG_OP='INSERT' THEN 'saved_reply_create' WHEN NEW.archived_at IS NOT NULL THEN 'saved_reply_archive' ELSE 'saved_reply_edit' END;
        SELECT * INTO receipt FROM public.inbox_changes WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id
            AND saved_reply_id=NEW.id AND object_version=NEW.version;
    END IF;
    SELECT * INTO proof FROM public.inbox_storage_receipt_charges WHERE receipt_id=receipt.id;
    IF receipt.id IS NULL OR receipt.action<>expected_action OR proof.receipt_id IS NULL
        OR NOT proof.charged OR proof.inserted_xid<>current_xid THEN
        RAISE EXCEPTION 'inbox_storage_parent_receipt' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$"""

RECEIPT_GUARD_SQL = """CREATE FUNCTION public.inbox_storage_receipt_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE proof public.inbox_storage_receipt_charges; receipt public.inbox_changes;
BEGIN
    IF TG_RELID<>'public.inbox_storage_receipt_charges'::regclass THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    SELECT * INTO proof FROM public.inbox_storage_receipt_charges WHERE receipt_id=NEW.receipt_id;
    SELECT * INTO receipt FROM public.inbox_changes WHERE id=NEW.receipt_id;
    IF proof.receipt_id IS NULL OR NOT proof.charged OR receipt.id IS NULL OR proof.tenant_id<>receipt.tenant_id
        OR proof.account_id<>receipt.account_id OR proof.receipt_sequence<>receipt.sequence
        OR proof.canonical_bytes<>receipt.retained_metadata_bytes
        OR proof.inserted_xid<>pg_current_xact_id()::text::numeric THEN
        RAISE EXCEPTION 'inbox_storage_receipt_unpaid' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$"""

CLEANUP_GUARD_SQL = """CREATE FUNCTION public.inbox_storage_cleanup_guard() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE transition public.storage_cleanup_transitions; receipt public.inbox_changes; proof public.inbox_storage_receipt_charges; valid_revision boolean;
BEGIN
    IF TG_RELID<>'public.storage_cleanup_transitions'::regclass THEN
        RAISE EXCEPTION 'inbox_storage_trigger_scope' USING ERRCODE='42501';
    END IF;
    SELECT * INTO transition FROM public.storage_cleanup_transitions WHERE tenant_id=NEW.tenant_id AND family=NEW.family AND object_id=NEW.object_id;
    SELECT * INTO receipt FROM public.inbox_changes WHERE id=transition.receipt_id;
    SELECT * INTO proof FROM public.inbox_storage_receipt_charges WHERE receipt_id=transition.receipt_id;
    IF transition.receipt_id IS NULL OR receipt.id IS NULL OR proof.receipt_id IS NULL OR NOT proof.charged
        OR transition.transition_xid<>pg_current_xact_id()::text::numeric OR proof.inserted_xid<>transition.transition_xid
        OR receipt.tenant_id<>transition.tenant_id OR receipt.account_id<>transition.account_id
        OR receipt.sequence IS DISTINCT FROM transition.receipt_sequence OR receipt.object_version<>transition.terminal_version
        OR receipt.retained_metadata_bytes<>transition.canonical_bytes OR proof.canonical_bytes<>transition.canonical_bytes
        OR receipt.conversation_id IS DISTINCT FROM transition.conversation_id OR receipt.note_id IS DISTINCT FROM transition.note_id
        OR receipt.label_id IS DISTINCT FROM transition.label_id OR receipt.saved_reply_id IS DISTINCT FROM transition.saved_reply_id
        OR receipt.resource_metadata<>'{}'::jsonb OR receipt.action IS DISTINCT FROM (CASE transition.family WHEN 'note' THEN 'note_redact'
            WHEN 'label' THEN 'label_archive' ELSE 'saved_reply_archive' END) THEN
        RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514';
    END IF;
    IF transition.family='note' THEN
        SELECT EXISTS(SELECT 1 FROM public.inbox_note_revisions WHERE tenant_id=transition.tenant_id
            AND account_id=transition.account_id AND conversation_id=transition.conversation_id
            AND note_id=transition.object_id AND version=transition.terminal_version AND action='redact'
            AND body IS NULL AND original_content_bytes=0) INTO valid_revision;
    ELSIF transition.family='saved_reply' THEN
        SELECT EXISTS(SELECT 1 FROM public.inbox_saved_reply_revisions WHERE tenant_id=transition.tenant_id
            AND account_id=transition.account_id AND saved_reply_id=transition.object_id AND version=transition.terminal_version
            AND action='archive' AND title IS NULL AND body IS NULL AND original_content_bytes=0) INTO valid_revision;
    ELSE valid_revision := true;
    END IF;
    IF NOT valid_revision THEN RAISE EXCEPTION 'inbox_storage_cleanup_invalid' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$"""

FUNCTION_SQL = (PREPARE_SQL, CHARGE_SQL, PROTECTED_GUARD_SQL, SOURCE_DELTA_SQL,
    EQUAL_GUARD_SQL, PARENT_RECEIPT_GUARD_SQL, RECEIPT_GUARD_SQL, CLEANUP_GUARD_SQL)
TRIGGER_SQL = (
    *(f"CREATE TRIGGER inbox_storage_protected_guard BEFORE INSERT OR UPDATE OR DELETE ON public.{table} "
        "FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_protected_guard()" for table in PROTECTED_TABLES),
    *(f"CREATE TRIGGER inbox_storage_source_delta AFTER INSERT OR UPDATE OR DELETE ON public.{table} "
        "FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_source_delta()" for table in SOURCE_TABLES),
    *(f"CREATE CONSTRAINT TRIGGER inbox_storage_equal_guard AFTER INSERT OR UPDATE ON public.{table} "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_equal_guard()"
        for table in (*SOURCE_TABLES, "inbox_resource_usage", "media_resource_usage")),
    *(f"CREATE CONSTRAINT TRIGGER inbox_storage_parent_receipt_guard AFTER INSERT OR UPDATE ON public.{table} "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_parent_receipt_guard()"
        for table in ("inbox_notes", "inbox_labels", "inbox_saved_replies")),
    "CREATE CONSTRAINT TRIGGER inbox_storage_receipt_guard AFTER INSERT OR UPDATE ON public.inbox_storage_receipt_charges DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_receipt_guard()",
    "CREATE CONSTRAINT TRIGGER inbox_storage_cleanup_guard AFTER INSERT OR UPDATE ON public.storage_cleanup_transitions DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_storage_cleanup_guard()",
)
