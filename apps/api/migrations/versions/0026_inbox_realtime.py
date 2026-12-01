"""Static metadata-only Inbox refresh, connection/presence leases and scoped cleanup."""
import re

from alembic import context, op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None

MAINTENANCE_ROLE = "messenger_inbox_realtime_maintenance"
TENANT_TABLES = ("inbox_refresh_streams", "inbox_refresh_events", "inbox_realtime_budgets",
    "inbox_stream_connections", "inbox_presence")
SCHEMA_SQL = (
    "CREATE TABLE inbox_refresh_streams (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tkind TEXT NOT NULL, \n\tmembership_id UUID, \n\tuser_id UUID, \n\tmembership_generation BIGINT, \n\tnext_sequence BIGINT DEFAULT '0' NOT NULL, \n\tretained_floor BIGINT DEFAULT '0' NOT NULL, \n\tevent_rows BIGINT DEFAULT '0' NOT NULL, \n\tretained_bytes BIGINT DEFAULT '0' NOT NULL, \n\tis_counted BOOLEAN DEFAULT false NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_refresh_stream_scope UNIQUE (tenant_id, account_id, id), \n\tCONSTRAINT uq_inbox_refresh_stream_actor UNIQUE (tenant_id, account_id, id, membership_id, user_id, membership_generation), \n\tCONSTRAINT fk_inbox_refresh_stream_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id), \n\tCONSTRAINT fk_inbox_refresh_stream_actor FOREIGN KEY(tenant_id, membership_id, user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_refresh_stream_kind CHECK ((kind='shared' AND membership_id IS NULL AND user_id IS NULL AND membership_generation IS NULL) OR (kind='personal' AND membership_id IS NOT NULL AND user_id IS NOT NULL AND membership_generation IS NOT NULL AND membership_generation>0)), \n\tCONSTRAINT ck_inbox_refresh_stream_bounds CHECK (next_sequence>=0 AND retained_floor>=0 AND retained_floor<=next_sequence AND event_rows BETWEEN 0 AND 100000 AND event_rows=next_sequence-retained_floor AND retained_bytes=event_rows*128 AND isfinite(created_at) AND isfinite(updated_at)), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    "CREATE UNIQUE INDEX uq_inbox_refresh_personal ON inbox_refresh_streams (tenant_id, account_id, membership_id, membership_generation) WHERE kind='personal'",
    "CREATE UNIQUE INDEX uq_inbox_refresh_shared ON inbox_refresh_streams (tenant_id, account_id) WHERE kind='shared'",
    "CREATE TABLE inbox_refresh_events (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tstream_id UUID NOT NULL, \n\tsequence BIGINT NOT NULL, \n\treload_mask SMALLINT NOT NULL, \n\tmetadata_bytes SMALLINT DEFAULT '128' NOT NULL, \n\toccurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_refresh_event_sequence UNIQUE (tenant_id, account_id, stream_id, sequence), \n\tCONSTRAINT fk_inbox_refresh_event_stream FOREIGN KEY(tenant_id, account_id, stream_id) REFERENCES inbox_refresh_streams (tenant_id, account_id, id), \n\tCONSTRAINT ck_inbox_refresh_event_metadata CHECK (sequence>0 AND reload_mask BETWEEN 1 AND 127 AND metadata_bytes=128 AND isfinite(occurred_at) AND isfinite(created_at)), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_refresh_account_expiry ON inbox_refresh_events (tenant_id, account_id, occurred_at, id)',
    'CREATE INDEX ix_inbox_refresh_expiry ON inbox_refresh_events (tenant_id, occurred_at, id)',
    "CREATE TABLE inbox_realtime_budgets (\n\ttenant_id UUID NOT NULL, \n\tevent_rows BIGINT DEFAULT '0' NOT NULL, \n\tretained_bytes BIGINT DEFAULT '0' NOT NULL, \n\tstream_rows BIGINT DEFAULT '0' NOT NULL, \n\tconnection_rows BIGINT DEFAULT '0' NOT NULL, \n\tpresence_rows BIGINT DEFAULT '0' NOT NULL, \n\tpolicy_version INTEGER DEFAULT '1' NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tpolicy_sequence BIGINT DEFAULT '0' NOT NULL, \n\tPRIMARY KEY (tenant_id), \n\tCONSTRAINT ck_inbox_realtime_budget_bounds CHECK (event_rows BETWEEN 0 AND 1000000 AND retained_bytes=event_rows*128 AND retained_bytes BETWEEN 0 AND 134217728 AND stream_rows BETWEEN 0 AND 10000 AND connection_rows BETWEEN 0 AND 1000 AND presence_rows BETWEEN 0 AND 1000 AND policy_version=1 AND policy_sequence>=0 AND isfinite(updated_at)), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    "CREATE TABLE inbox_stream_connections (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tmembership_id UUID NOT NULL, \n\tuser_id UUID NOT NULL, \n\tmembership_generation BIGINT NOT NULL, \n\tsession_id UUID NOT NULL, \n\tmfa_generation BIGINT NOT NULL, \n\trecovery_generation BIGINT NOT NULL, \n\tshared_stream_id UUID NOT NULL, \n\tpersonal_stream_id UUID NOT NULL, \n\tprocess_key VARCHAR(64) NOT NULL, \n\tversion BIGINT DEFAULT '1' NOT NULL, \n\texpires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\thard_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tclosed_at TIMESTAMP WITH TIME ZONE, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_stream_connection_actor UNIQUE (tenant_id, account_id, id, membership_id, user_id, membership_generation, session_id), \n\tCONSTRAINT fk_inbox_stream_connection_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id), \n\tCONSTRAINT fk_inbox_stream_connection_actor FOREIGN KEY(tenant_id, membership_id, user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT fk_inbox_stream_connection_shared FOREIGN KEY(tenant_id, account_id, shared_stream_id) REFERENCES inbox_refresh_streams (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_stream_connection_personal FOREIGN KEY(tenant_id, account_id, personal_stream_id, membership_id, user_id, membership_generation) REFERENCES inbox_refresh_streams (tenant_id, account_id, id, membership_id, user_id, membership_generation), \n\tCONSTRAINT ck_inbox_stream_connection_actor CHECK (membership_generation>0 AND mfa_generation>=0 AND recovery_generation>=0 AND version>0 AND length(process_key) BETWEEN 1 AND 64 AND process_key ~ '^[!-~]+$'), \n\tCONSTRAINT ck_inbox_stream_connection_lifetime CHECK (isfinite(created_at) AND isfinite(updated_at) AND isfinite(expires_at) AND isfinite(hard_expires_at) AND updated_at>=created_at AND (closed_at IS NOT NULL OR expires_at>updated_at) AND expires_at<=updated_at+interval '30 seconds' AND expires_at<=hard_expires_at AND hard_expires_at>created_at AND hard_expires_at<=created_at+interval '5 minutes' AND (closed_at IS NULL OR (isfinite(closed_at) AND closed_at>=created_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_stream_connection_active ON inbox_stream_connections (tenant_id, membership_id, membership_generation, expires_at) WHERE closed_at IS NULL',
    'CREATE INDEX ix_inbox_stream_connection_expiry ON inbox_stream_connections (tenant_id, expires_at, id)',
    'CREATE INDEX ix_inbox_stream_connection_session ON inbox_stream_connections (tenant_id, session_id, expires_at) WHERE closed_at IS NULL',
    "CREATE TABLE inbox_presence (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconnection_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tmembership_id UUID NOT NULL, \n\tuser_id UUID NOT NULL, \n\tmembership_generation BIGINT NOT NULL, \n\tsession_id UUID NOT NULL, \n\tviewing BOOLEAN NOT NULL, \n\ttyping TEXT NOT NULL, \n\theartbeat_sequence BIGINT NOT NULL, \n\tview_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\ttyping_expires_at TIMESTAMP WITH TIME ZONE, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_presence_connection UNIQUE (tenant_id, account_id, connection_id), \n\tCONSTRAINT fk_inbox_presence_connection FOREIGN KEY(tenant_id, account_id, connection_id, membership_id, user_id, membership_generation, session_id) REFERENCES inbox_stream_connections (tenant_id, account_id, id, membership_id, user_id, membership_generation, session_id), \n\tCONSTRAINT fk_inbox_presence_conversation FOREIGN KEY(tenant_id, account_id, conversation_id) REFERENCES conversations (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_presence_actor FOREIGN KEY(tenant_id, membership_id, user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_presence_state CHECK (membership_generation>0 AND heartbeat_sequence>0 AND typing IN ('none','reply','note') AND (typing='none' OR viewing) AND ((typing='none' AND typing_expires_at IS NULL) OR (typing IN ('reply','note') AND typing_expires_at IS NOT NULL AND isfinite(typing_expires_at) AND typing_expires_at>updated_at AND typing_expires_at<=updated_at+interval '8 seconds'))), \n\tCONSTRAINT ck_inbox_presence_lifetime CHECK (isfinite(created_at) AND isfinite(updated_at) AND updated_at>=created_at AND isfinite(view_expires_at) AND view_expires_at>=updated_at AND view_expires_at<=updated_at+interval '30 seconds'), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_presence_expiry ON inbox_presence (tenant_id, view_expires_at, id)',
    'CREATE INDEX ix_inbox_presence_thread ON inbox_presence (tenant_id, account_id, conversation_id, view_expires_at, id)',
)

FUNCTION_SQL = {
    "inbox_refresh_stream_guard": """CREATE FUNCTION public.inbox_refresh_stream_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name; eligible boolean;
        BEGIN
            SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                WHERE proc.oid='public.inbox_realtime_compact(uuid,integer)'::regprocedure;
            IF TG_OP='DELETE' THEN
                IF current_user<>permitted_owner OR OLD.kind<>'personal' OR OLD.event_rows<>0 THEN
                    RAISE EXCEPTION 'Inbox refresh stream identity is retained' USING ERRCODE='23514';
                END IF;
                RETURN OLD;
            END IF;
            IF TG_OP='INSERT' THEN
                PERFORM id FROM public.messenger_accounts WHERE tenant_id=NEW.tenant_id AND id=NEW.account_id FOR NO KEY UPDATE;
                IF NOT FOUND OR NEW.next_sequence<>0 OR NEW.retained_floor<>0 OR NEW.event_rows<>0
                    OR NEW.retained_bytes<>0 OR NEW.is_counted THEN
                    RAISE EXCEPTION 'Inbox refresh stream must begin empty and uncounted' USING ERRCODE='23514';
                END IF;
                IF NEW.kind='personal' THEN
                    SELECT revoked_at IS NULL AND access_generation=NEW.membership_generation
                        AND role IN ('owner','admin','supervisor','operator') AND (all_accounts OR NEW.account_id=ANY(account_ids))
                        INTO eligible FROM public.memberships WHERE tenant_id=NEW.tenant_id
                            AND id=NEW.membership_id AND user_id=NEW.user_id;
                    IF eligible IS DISTINCT FROM true THEN
                        RAISE EXCEPTION 'Inbox personal stream actor is invalid' USING ERRCODE='23514';
                    END IF;
                END IF;
            ELSE
                IF (to_jsonb(NEW)-'next_sequence'-'retained_floor'-'event_rows'-'retained_bytes'-'is_counted'-'updated_at')
                    IS DISTINCT FROM (to_jsonb(OLD)-'next_sequence'-'retained_floor'-'event_rows'-'retained_bytes'-'is_counted'-'updated_at')
                    OR NEW.updated_at<OLD.updated_at OR NEW.next_sequence<OLD.next_sequence
                    OR NEW.retained_floor<OLD.retained_floor OR (OLD.is_counted AND NOT NEW.is_counted) THEN
                    RAISE EXCEPTION 'Inbox refresh stream scope and positions are immutable' USING ERRCODE='23514';
                END IF;
                IF current_user<>permitted_owner THEN
                    IF NEW.retained_floor<>OLD.retained_floor OR
                        (NEW.next_sequence=OLD.next_sequence AND (NEW.event_rows<>OLD.event_rows OR NEW.retained_bytes<>OLD.retained_bytes)) OR
                        (NEW.next_sequence<>OLD.next_sequence AND (NEW.next_sequence<>OLD.next_sequence+1
                            OR NEW.event_rows<>OLD.event_rows+1 OR NEW.retained_bytes<>OLD.retained_bytes+128)) THEN
                        RAISE EXCEPTION 'Inbox refresh positions require one append or sealed compaction' USING ERRCODE='23514';
                    END IF;
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_refresh_stream_counted_guard": """CREATE FUNCTION public.inbox_refresh_stream_counted_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE counted boolean; floor bigint;
        BEGIN
            SELECT is_counted,retained_floor INTO counted,floor FROM public.inbox_refresh_streams
                WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.id;
            IF counted IS DISTINCT FROM true OR (NEW.next_sequence>floor AND NOT EXISTS (SELECT 1 FROM public.inbox_refresh_events
                WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND stream_id=NEW.id AND sequence=NEW.next_sequence)) THEN
                RAISE EXCEPTION 'Committed Inbox stream requires capacity and its latest signal' USING ERRCODE='23514';
            END IF;
            IF TG_OP='INSERT' AND NOT EXISTS (SELECT 1 FROM public.inbox_realtime_budgets budget
                WHERE budget.tenant_id=NEW.tenant_id AND budget.stream_rows>=(SELECT count(*)
                    FROM public.inbox_refresh_streams stream WHERE stream.tenant_id=NEW.tenant_id)) THEN
                RAISE EXCEPTION 'Committed Inbox stream requires exact reserved stream capacity' USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END $$""",
    "inbox_refresh_event_guard": """CREATE FUNCTION public.inbox_refresh_event_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE head bigint; floor bigint; account_rows bigint;
        BEGIN
            SELECT next_sequence,retained_floor INTO head,floor FROM public.inbox_refresh_streams
                WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.stream_id;
            SELECT coalesce(sum(event_rows),0) INTO account_rows FROM public.inbox_refresh_streams
                WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id;
            IF head IS NULL OR NEW.sequence<>head OR NEW.sequence<=floor OR account_rows>100000 THEN
                RAISE EXCEPTION 'Inbox refresh signal requires scoped reserved position and bounded capacity' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_refresh_event_immutable": """CREATE FUNCTION public.inbox_refresh_event_immutable() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name; floor bigint;
        BEGIN
            SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                WHERE proc.oid='public.inbox_realtime_compact(uuid,integer)'::regprocedure;
            IF TG_OP='DELETE' AND current_user=permitted_owner THEN
                SELECT retained_floor INTO floor FROM public.inbox_refresh_streams
                    WHERE tenant_id=OLD.tenant_id AND account_id=OLD.account_id AND id=OLD.stream_id;
                IF floor IS NOT NULL AND OLD.sequence<=floor THEN
                    RETURN OLD;
                END IF;
            END IF;
            RAISE EXCEPTION 'Inbox refresh metadata is append only' USING ERRCODE='23514';
        END $$""",
    "inbox_realtime_budget_guard": """CREATE FUNCTION public.inbox_realtime_budget_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox realtime budget evidence is retained' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                    JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                    WHERE proc.oid='public.inbox_realtime_compact(uuid,integer)'::regprocedure;
                IF NEW.tenant_id<>OLD.tenant_id OR NEW.policy_version<>OLD.policy_version OR NEW.updated_at<OLD.updated_at
                    OR NEW.policy_sequence<OLD.policy_sequence THEN
                    RAISE EXCEPTION 'Inbox realtime budget identity and policy epoch are immutable' USING ERRCODE='23514';
                END IF;
                IF current_user<>permitted_owner AND (NEW.event_rows<OLD.event_rows OR NEW.retained_bytes<OLD.retained_bytes
                    OR NEW.stream_rows<OLD.stream_rows OR NEW.connection_rows<OLD.connection_rows OR NEW.presence_rows<OLD.presence_rows) THEN
                    RAISE EXCEPTION 'Inbox realtime capacity release requires sealed compaction' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_stream_connection_guard": """CREATE FUNCTION public.inbox_stream_connection_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name; eligible boolean; retained_count bigint;
            tenant_count bigint; member_count bigint; session_count bigint; now_at timestamptz;
        BEGIN
            now_at := clock_timestamp();
            SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                WHERE proc.oid='public.inbox_realtime_compact(uuid,integer)'::regprocedure;
            IF TG_OP='DELETE' THEN
                IF current_user=permitted_owner AND (OLD.closed_at IS NOT NULL OR OLD.expires_at<=now_at OR OLD.hard_expires_at<=now_at) THEN
                    RETURN OLD;
                END IF;
                RAISE EXCEPTION 'Live Inbox connection cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-'version'-'expires_at'-'closed_at'-'updated_at') IS DISTINCT FROM
                    (to_jsonb(OLD)-'version'-'expires_at'-'closed_at'-'updated_at') OR OLD.closed_at IS NOT NULL
                    OR NEW.version<>OLD.version+1 OR NEW.updated_at<OLD.updated_at
                    OR (NEW.closed_at IS NULL AND (OLD.expires_at<=now_at OR OLD.hard_expires_at<=now_at OR NEW.expires_at<OLD.expires_at)) THEN
                    RAISE EXCEPTION 'Inbox connection actor is immutable and expired lease cannot revive' USING ERRCODE='23514';
                END IF;
            ELSE
                IF NEW.version<>1 OR NEW.closed_at IS NOT NULL OR NEW.expires_at<=now_at THEN
                    RAISE EXCEPTION 'Inbox connection must begin with a finite live lease' USING ERRCODE='23514';
                END IF;
                PERFORM tenant_id FROM public.inbox_realtime_budgets WHERE tenant_id=NEW.tenant_id FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Inbox connection capacity must be reserved' USING ERRCODE='23514';
                END IF;
                now_at := clock_timestamp();
                IF NEW.expires_at<=now_at OR NEW.hard_expires_at<=now_at THEN
                    RAISE EXCEPTION 'Inbox connection expired while reserving capacity' USING ERRCODE='23514';
                END IF;
                SELECT count(*) INTO retained_count FROM public.inbox_stream_connections WHERE tenant_id=NEW.tenant_id;
                SELECT count(*),count(*) FILTER (WHERE membership_id=NEW.membership_id AND membership_generation=NEW.membership_generation),
                    count(*) FILTER (WHERE session_id=NEW.session_id) INTO tenant_count,member_count,session_count
                    FROM public.inbox_stream_connections WHERE tenant_id=NEW.tenant_id AND closed_at IS NULL
                        AND expires_at>now_at AND hard_expires_at>now_at;
                IF retained_count>=1000 OR tenant_count>=200 OR member_count>=6 OR session_count>=2 THEN
                    RAISE EXCEPTION 'Inbox active connection capacity reached' USING ERRCODE='23514';
                END IF;
                SELECT revoked_at IS NULL AND access_generation=NEW.membership_generation
                    AND role IN ('owner','admin','supervisor','operator') AND (all_accounts OR NEW.account_id=ANY(account_ids))
                    INTO eligible FROM public.memberships WHERE tenant_id=NEW.tenant_id AND id=NEW.membership_id AND user_id=NEW.user_id;
                IF eligible IS DISTINCT FROM true OR NOT EXISTS (SELECT 1 FROM public.inbox_refresh_streams
                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.shared_stream_id AND kind='shared') THEN
                    RAISE EXCEPTION 'Inbox connection requires current scoped actor and shared stream' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_presence_guard": """CREATE FUNCTION public.inbox_presence_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name; connection_closed timestamptz; connection_expires timestamptz;
            connection_hard timestamptz; retained_count bigint; now_at timestamptz;
        BEGIN
            now_at := clock_timestamp();
            SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                WHERE proc.oid='public.inbox_realtime_compact(uuid,integer)'::regprocedure;
            IF TG_OP='DELETE' THEN
                SELECT closed_at,expires_at,hard_expires_at INTO connection_closed,connection_expires,connection_hard
                    FROM public.inbox_stream_connections WHERE tenant_id=OLD.tenant_id AND account_id=OLD.account_id AND id=OLD.connection_id;
                IF current_user=permitted_owner AND (connection_closed IS NOT NULL
                    OR connection_expires<=now_at OR connection_hard<=now_at) THEN RETURN OLD; END IF;
                RAISE EXCEPTION 'Live Inbox presence cannot be deleted' USING ERRCODE='23514';
            END IF;
            SELECT closed_at,expires_at,hard_expires_at INTO connection_closed,connection_expires,connection_hard
                FROM public.inbox_stream_connections WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.connection_id;
            IF connection_expires IS NULL OR connection_closed IS NOT NULL OR connection_expires<=now_at OR connection_hard<=now_at THEN
                RAISE EXCEPTION 'Inbox presence requires a current live connection' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-'conversation_id'-'viewing'-'typing'-'heartbeat_sequence'-'view_expires_at'-'typing_expires_at'-'updated_at')
                    IS DISTINCT FROM (to_jsonb(OLD)-'conversation_id'-'viewing'-'typing'-'heartbeat_sequence'-'view_expires_at'-'typing_expires_at'-'updated_at')
                    OR NEW.heartbeat_sequence<=OLD.heartbeat_sequence OR NEW.updated_at<OLD.updated_at THEN
                    RAISE EXCEPTION 'Inbox presence actor and heartbeat progression are immutable' USING ERRCODE='23514';
                END IF;
            ELSE
                PERFORM tenant_id FROM public.inbox_realtime_budgets WHERE tenant_id=NEW.tenant_id FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Inbox presence capacity must be reserved' USING ERRCODE='23514';
                END IF;
                now_at := clock_timestamp();
                SELECT count(*) INTO retained_count FROM public.inbox_presence WHERE tenant_id=NEW.tenant_id;
                IF retained_count>=1000 OR connection_expires<=now_at OR connection_hard<=now_at THEN
                    RAISE EXCEPTION 'Inbox presence retained capacity or lease reached' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
}

COMPACTION_SQL = """CREATE FUNCTION public.inbox_realtime_compact(tenant_uuid uuid,batch_limit integer)
    RETURNS TABLE(deleted_events integer,deleted_connections integer,deleted_presence integer,deleted_streams integer,released_bytes bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE item record; account_ids uuid[]; locked_accounts uuid[]; affected_streams uuid[];
        candidate_events uuid[]; candidate_connections uuid[]; candidate_presence uuid[]; candidate_streams uuid[];
        locked_connections uuid[]; locked_presence uuid[]; pressured_accounts uuid[];
        now_at timestamptz; cut_at timestamptz; workspace_pressure boolean; available integer;
        removed integer; actual_removed integer; prefix_floor bigint;
        event_count integer := 0; connection_count integer := 0; presence_count integer := 0; stream_count integer := 0;
    BEGIN
        IF tenant_uuid IS NULL OR batch_limit IS NULL OR batch_limit<1 OR batch_limit>100 THEN
            RAISE EXCEPTION 'Invalid bounded Inbox realtime cleanup request' USING ERRCODE='23514';
        END IF;
        now_at := clock_timestamp(); cut_at := now_at-interval '24 hours';
        SELECT event_rows>=1000000 OR retained_bytes>=134217728 INTO workspace_pressure
            FROM public.inbox_realtime_budgets WHERE tenant_id=tenant_uuid;
        workspace_pressure := coalesce(workspace_pressure,false);
        -- At most100 candidate rows nominate accounts. Capacity pressure may
        -- evict a young oldest prefix;24hours is a retention target, not a guarantee.
        SELECT array_agg(account_id ORDER BY account_id) INTO pressured_accounts FROM (
            SELECT account_id FROM public.inbox_refresh_streams WHERE tenant_id=tenant_uuid
                GROUP BY account_id HAVING sum(event_rows)>=100000) pressure;
        WITH candidates AS (
            (SELECT event.account_id,event.occurred_at AS due,event.id,'event'::text AS kind
                FROM public.inbox_refresh_events event WHERE event.tenant_id=tenant_uuid
                    AND NOT workspace_pressure AND event.occurred_at<=cut_at
                ORDER BY event.occurred_at,event.id LIMIT batch_limit)
            UNION ALL
            (SELECT event.account_id,event.occurred_at,event.id,'event' FROM public.inbox_refresh_events event
                WHERE event.tenant_id=tenant_uuid AND workspace_pressure
                ORDER BY event.occurred_at,event.id LIMIT batch_limit)
            UNION ALL
            (SELECT event.account_id,event.occurred_at,event.id,'event' FROM unnest(pressured_accounts) pressure(account_id)
                CROSS JOIN LATERAL (SELECT candidate.account_id,candidate.occurred_at,candidate.id
                    FROM public.inbox_refresh_events candidate WHERE candidate.tenant_id=tenant_uuid
                        AND candidate.account_id=pressure.account_id AND candidate.occurred_at>cut_at AND NOT workspace_pressure
                    ORDER BY candidate.occurred_at,candidate.id LIMIT batch_limit) event
                ORDER BY event.occurred_at,event.id LIMIT batch_limit)
            UNION ALL
            (SELECT connection.account_id,coalesce(connection.closed_at,connection.expires_at),connection.id,'connection'
                FROM public.inbox_stream_connections connection WHERE connection.tenant_id=tenant_uuid
                    AND (connection.closed_at IS NOT NULL OR connection.expires_at<=now_at OR connection.hard_expires_at<=now_at)
                ORDER BY coalesce(connection.closed_at,connection.expires_at),connection.id LIMIT batch_limit)
            UNION ALL
            (SELECT presence.account_id,presence.view_expires_at,presence.id,'presence'
                FROM public.inbox_presence presence JOIN public.inbox_stream_connections connection
                    ON connection.tenant_id=presence.tenant_id AND connection.account_id=presence.account_id AND connection.id=presence.connection_id
                WHERE presence.tenant_id=tenant_uuid AND (connection.closed_at IS NOT NULL
                    OR connection.expires_at<=now_at OR connection.hard_expires_at<=now_at)
                ORDER BY presence.view_expires_at,presence.id LIMIT batch_limit)
            UNION ALL
            (SELECT stream.account_id,stream.updated_at,stream.id,'stream' FROM public.inbox_refresh_streams stream
                WHERE stream.tenant_id=tenant_uuid AND stream.kind='personal' AND stream.event_rows=0 AND stream.updated_at<=cut_at
                    AND NOT EXISTS (SELECT 1 FROM public.inbox_stream_connections connection WHERE connection.tenant_id=stream.tenant_id
                        AND connection.account_id=stream.account_id AND (connection.shared_stream_id=stream.id OR connection.personal_stream_id=stream.id))
                ORDER BY stream.updated_at,stream.id LIMIT batch_limit)
        ), bounded AS (SELECT * FROM candidates ORDER BY due,id,kind LIMIT batch_limit)
        SELECT array_agg(DISTINCT account_id ORDER BY account_id),array_agg(id) FILTER (WHERE kind='event'),
            array_agg(id) FILTER (WHERE kind='connection'),array_agg(id) FILTER (WHERE kind='presence'),
            array_agg(id) FILTER (WHERE kind='stream')
            INTO account_ids,candidate_events,candidate_connections,candidate_presence,candidate_streams FROM bounded;
        SELECT array_agg(id ORDER BY id) INTO locked_accounts FROM (SELECT id FROM public.messenger_accounts
            WHERE tenant_id=tenant_uuid AND id=ANY(account_ids) ORDER BY id FOR NO KEY UPDATE SKIP LOCKED) locked;
        IF locked_accounts IS NULL THEN RETURN QUERY SELECT 0,0,0,0,0::bigint; RETURN; END IF;
        SELECT array_agg(DISTINCT id ORDER BY id) INTO affected_streams FROM (
            SELECT event.stream_id AS id FROM public.inbox_refresh_events event
                WHERE event.tenant_id=tenant_uuid AND event.account_id=ANY(locked_accounts) AND event.id=ANY(candidate_events)
            UNION ALL
            SELECT stream.id FROM public.inbox_refresh_streams stream
                WHERE stream.tenant_id=tenant_uuid AND stream.account_id=ANY(locked_accounts) AND stream.id=ANY(candidate_streams)
            UNION ALL
            SELECT connection.shared_stream_id FROM public.inbox_stream_connections connection
                WHERE connection.tenant_id=tenant_uuid AND connection.account_id=ANY(locked_accounts)
                    AND (connection.id=ANY(candidate_connections) OR EXISTS (SELECT 1 FROM public.inbox_presence presence
                        WHERE presence.tenant_id=tenant_uuid AND presence.connection_id=connection.id AND presence.id=ANY(candidate_presence)))
            UNION ALL
            SELECT connection.personal_stream_id FROM public.inbox_stream_connections connection
                WHERE connection.tenant_id=tenant_uuid AND connection.account_id=ANY(locked_accounts)
                    AND (connection.id=ANY(candidate_connections) OR EXISTS (SELECT 1 FROM public.inbox_presence presence
                        WHERE presence.tenant_id=tenant_uuid AND presence.connection_id=connection.id AND presence.id=ANY(candidate_presence)))
        ) scoped;
        PERFORM id FROM public.inbox_refresh_streams WHERE tenant_id=tenant_uuid AND account_id=ANY(locked_accounts)
            AND id=ANY(affected_streams) ORDER BY account_id,id FOR UPDATE;
        -- The account mutex protects all same-account mutations. Prelock exact
        -- candidate lease/child rows too; no lower lock follows the late budget.
        SELECT array_agg(id ORDER BY id) INTO locked_connections FROM (SELECT connection.id
            FROM public.inbox_stream_connections connection WHERE connection.tenant_id=tenant_uuid
                AND connection.account_id=ANY(locked_accounts) AND (connection.id=ANY(candidate_connections)
                    OR EXISTS (SELECT 1 FROM public.inbox_presence presence WHERE presence.tenant_id=tenant_uuid
                        AND presence.connection_id=connection.id AND presence.id=ANY(candidate_presence)))
            ORDER BY connection.id FOR UPDATE) locked;
        SELECT array_agg(id ORDER BY id) INTO locked_presence FROM (SELECT presence.id FROM public.inbox_presence presence
            WHERE presence.tenant_id=tenant_uuid AND presence.account_id=ANY(locked_accounts)
                AND (presence.id=ANY(candidate_presence) OR presence.connection_id=ANY(candidate_connections))
            ORDER BY presence.id FOR UPDATE) locked;
        SELECT event_rows>=1000000 OR retained_bytes>=134217728 INTO workspace_pressure
            FROM public.inbox_realtime_budgets WHERE tenant_id=tenant_uuid FOR UPDATE;
        workspace_pressure := coalesce(workspace_pressure,false);
        now_at := clock_timestamp(); cut_at := now_at-interval '24 hours';
        SELECT array_agg(account_id ORDER BY account_id) INTO pressured_accounts FROM (
            SELECT account_id FROM public.inbox_refresh_streams WHERE tenant_id=tenant_uuid AND account_id=ANY(locked_accounts)
                GROUP BY account_id HAVING sum(event_rows)>=100000) pressure;
        -- Presence precedes its connection FK; total deleted rows stay bounded.
        FOR item IN SELECT presence.id FROM public.inbox_presence presence
            JOIN public.inbox_stream_connections connection ON connection.tenant_id=presence.tenant_id
                AND connection.account_id=presence.account_id AND connection.id=presence.connection_id
            WHERE presence.tenant_id=tenant_uuid AND presence.id=ANY(locked_presence)
                AND (connection.closed_at IS NOT NULL
                    OR connection.expires_at<=now_at OR connection.hard_expires_at<=now_at)
            ORDER BY presence.view_expires_at,presence.id LIMIT batch_limit
        LOOP
            DELETE FROM public.inbox_presence WHERE tenant_id=tenant_uuid AND id=item.id;
            presence_count := presence_count+1;
        END LOOP;
        available := batch_limit-presence_count;
        FOR item IN SELECT connection.id FROM public.inbox_stream_connections connection
            WHERE connection.tenant_id=tenant_uuid AND connection.id=ANY(locked_connections)
                AND connection.id=ANY(candidate_connections)
                AND (connection.closed_at IS NOT NULL OR connection.expires_at<=now_at OR connection.hard_expires_at<=now_at)
                AND NOT EXISTS (SELECT 1 FROM public.inbox_presence presence WHERE presence.tenant_id=connection.tenant_id
                    AND presence.account_id=connection.account_id AND presence.connection_id=connection.id)
            ORDER BY coalesce(connection.closed_at,connection.expires_at),connection.id LIMIT available
        LOOP
            DELETE FROM public.inbox_stream_connections WHERE tenant_id=tenant_uuid AND id=item.id;
            connection_count := connection_count+1;
        END LOOP;
        available := available-connection_count;
        FOR item IN SELECT stream.id,stream.account_id FROM public.inbox_refresh_streams stream
            WHERE stream.tenant_id=tenant_uuid AND stream.account_id=ANY(locked_accounts) AND stream.id=ANY(affected_streams)
                AND stream.event_rows>0 AND EXISTS (SELECT 1 FROM public.inbox_refresh_events event
                    WHERE event.tenant_id=tenant_uuid AND event.stream_id=stream.id AND event.id=ANY(candidate_events))
            ORDER BY stream.account_id,stream.id LIMIT batch_limit
        LOOP
            EXIT WHEN available<=0;
            SELECT count(*),max(sequence) INTO removed,prefix_floor FROM (
                SELECT event.sequence FROM public.inbox_refresh_events event WHERE event.tenant_id=tenant_uuid
                    AND event.account_id=item.account_id AND event.stream_id=item.id
                    AND (workspace_pressure OR item.account_id=ANY(pressured_accounts) OR event.occurred_at<=cut_at)
                    AND NOT EXISTS (SELECT 1 FROM public.inbox_refresh_events earlier WHERE earlier.tenant_id=event.tenant_id
                        AND earlier.account_id=event.account_id AND earlier.stream_id=event.stream_id AND earlier.sequence<event.sequence
                        AND NOT (workspace_pressure OR coalesce(item.account_id=ANY(pressured_accounts),false) OR earlier.occurred_at<=cut_at))
                ORDER BY event.sequence LIMIT available) prefix;
            IF removed>0 THEN
                UPDATE public.inbox_refresh_streams SET retained_floor=prefix_floor,event_rows=event_rows-removed,
                    retained_bytes=retained_bytes-removed*128,updated_at=now_at WHERE tenant_id=tenant_uuid AND id=item.id;
                DELETE FROM public.inbox_refresh_events WHERE tenant_id=tenant_uuid AND stream_id=item.id AND sequence<=prefix_floor;
                GET DIAGNOSTICS actual_removed=ROW_COUNT;
                IF actual_removed<>removed THEN RAISE EXCEPTION 'Inbox realtime prefix count mismatch' USING ERRCODE='23514'; END IF;
                event_count := event_count+removed; available := available-removed;
            END IF;
        END LOOP;
        FOR item IN SELECT stream.id FROM public.inbox_refresh_streams stream WHERE stream.tenant_id=tenant_uuid
            AND stream.account_id=ANY(locked_accounts) AND stream.id=ANY(candidate_streams) AND stream.kind='personal'
            AND stream.event_rows=0 AND stream.updated_at<=cut_at
            AND NOT EXISTS (SELECT 1 FROM public.inbox_stream_connections connection WHERE connection.tenant_id=stream.tenant_id
                AND connection.account_id=stream.account_id AND (connection.shared_stream_id=stream.id OR connection.personal_stream_id=stream.id))
            ORDER BY stream.updated_at,stream.id LIMIT available
        LOOP
            DELETE FROM public.inbox_refresh_streams WHERE tenant_id=tenant_uuid AND id=item.id;
            stream_count := stream_count+1;
        END LOOP;
        IF event_count+connection_count+presence_count+stream_count>0 THEN
            UPDATE public.inbox_realtime_budgets SET event_rows=event_rows-event_count,retained_bytes=retained_bytes-event_count*128,
                connection_rows=connection_rows-connection_count,presence_rows=presence_rows-presence_count,
                stream_rows=stream_rows-stream_count,updated_at=now_at WHERE tenant_id=tenant_uuid;
            IF NOT FOUND THEN RAISE EXCEPTION 'Inbox realtime cleanup meter is required' USING ERRCODE='23514'; END IF;
        END IF;
        RETURN QUERY SELECT event_count,connection_count,presence_count,stream_count,event_count::bigint*128;
    END $$"""

TRIGGER_SQL = (
    "CREATE TRIGGER inbox_refresh_stream_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_refresh_streams FOR EACH ROW EXECUTE FUNCTION public.inbox_refresh_stream_guard()",
    "CREATE CONSTRAINT TRIGGER inbox_refresh_stream_counted_guard AFTER INSERT OR UPDATE ON public.inbox_refresh_streams DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_refresh_stream_counted_guard()",
    "CREATE TRIGGER inbox_refresh_event_guard BEFORE INSERT ON public.inbox_refresh_events FOR EACH ROW EXECUTE FUNCTION public.inbox_refresh_event_guard()",
    "CREATE TRIGGER inbox_refresh_event_immutable BEFORE UPDATE OR DELETE ON public.inbox_refresh_events FOR EACH ROW EXECUTE FUNCTION public.inbox_refresh_event_immutable()",
    "CREATE TRIGGER inbox_realtime_budget_guard BEFORE UPDATE OR DELETE ON public.inbox_realtime_budgets FOR EACH ROW EXECUTE FUNCTION public.inbox_realtime_budget_guard()",
    "CREATE TRIGGER inbox_stream_connection_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_stream_connections FOR EACH ROW EXECUTE FUNCTION public.inbox_stream_connection_guard()",
    "CREATE TRIGGER inbox_presence_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_presence FOR EACH ROW EXECUTE FUNCTION public.inbox_presence_guard()",
)


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", runtime) or runtime == MAINTENANCE_ROLE:
        raise ValueError("unsafe runtime role identifier")
    op.execute(sa.text("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='messenger_inbox_realtime_maintenance') THEN
            CREATE ROLE messenger_inbox_realtime_maintenance NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='messenger_inbox_realtime_maintenance'
            AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)) OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members member JOIN pg_catalog.pg_roles role ON role.oid=member.member
                    WHERE role.rolname='messenger_inbox_realtime_maintenance') THEN
            RAISE EXCEPTION 'Unsafe isolated Inbox realtime maintenance role';
        END IF;
    END $$"""))
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.execute(sa.text(COMPACTION_SQL))
    op.execute(sa.text("REVOKE ALL ON FUNCTION public.inbox_realtime_compact(uuid,integer) FROM PUBLIC"))
    op.execute(sa.text('GRANT USAGE ON SCHEMA public TO "messenger_inbox_realtime_maintenance"'))
    op.execute(sa.text('GRANT EXECUTE ON FUNCTION public.inbox_realtime_compact(uuid,integer) TO "messenger_inbox_realtime_maintenance"'))
    for name, statement in FUNCTION_SQL.items():
        op.execute(sa.text(statement))
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION public."{name}"() FROM PUBLIC'))
    for statement in TRIGGER_SQL:
        op.execute(sa.text(statement))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    for table in TENANT_TABLES:
        op.execute(sa.text(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON public."{table}" TO "{runtime}" '
            f'USING ({predicate}) WITH CHECK ({predicate})'))
        grants = "SELECT, INSERT" if table == "inbox_refresh_events" else "SELECT, INSERT, UPDATE"
        op.execute(sa.text(f'GRANT {grants} ON public."{table}" TO "{runtime}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
