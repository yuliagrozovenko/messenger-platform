"""Static private Inbox schema, deterministic attention backfill and sealed retention."""
import re

from alembic import context, op
import sqlalchemy as sa

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None

MAINTENANCE_ROLE = "messenger_inbox_maintenance"
TENANT_TABLES = ("inbox_notes", "inbox_note_revisions", "inbox_note_mentions", "inbox_mention_receipts",
    "inbox_labels", "conversation_labels", "inbox_saved_replies", "inbox_saved_reply_revisions",
    "inbox_read_markers", "inbox_changes", "inbox_resource_usage")
SCHEMA_SQL = (
    "CREATE TABLE inbox_notes (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tversion BIGINT DEFAULT '1' NOT NULL, \n\tnote_sequence BIGINT NOT NULL, \n\tauthor_user_id UUID NOT NULL, \n\tauthor_membership_id UUID NOT NULL, \n\tauthor_membership_generation BIGINT DEFAULT '1' NOT NULL, \n\tredacted_at TIMESTAMP WITH TIME ZONE, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_note_scope UNIQUE (tenant_id, account_id, id), \n\tCONSTRAINT uq_inbox_note_conversation UNIQUE (tenant_id, account_id, conversation_id, id), \n\tCONSTRAINT uq_inbox_note_sequence UNIQUE (tenant_id, account_id, conversation_id, note_sequence), \n\tCONSTRAINT fk_inbox_note_conversation FOREIGN KEY(tenant_id, account_id, conversation_id) REFERENCES conversations (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_note_author FOREIGN KEY(tenant_id, author_membership_id, author_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_note_version CHECK (version > 0 AND note_sequence > 0 AND author_membership_generation>0 AND isfinite(created_at) AND isfinite(updated_at) AND (redacted_at IS NULL OR isfinite(redacted_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_note_timeline ON inbox_notes (tenant_id, account_id, conversation_id, note_sequence)',
    "CREATE TABLE inbox_note_revisions (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tnote_id UUID NOT NULL, \n\tversion BIGINT NOT NULL, \n\taction TEXT NOT NULL, \n\tbody TEXT, \n\tactor_user_id UUID NOT NULL, \n\tactor_membership_id UUID NOT NULL, \n\tactor_session_id UUID NOT NULL, \n\toriginal_content_bytes BIGINT NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\tbody_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tbody_purged_at TIMESTAMP WITH TIME ZONE, \n\toccurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tsearch_vector TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, coalesce(body,''))) STORED, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_note_revision_scope UNIQUE (tenant_id, account_id, conversation_id, note_id, version), \n\tCONSTRAINT fk_inbox_note_revision_note FOREIGN KEY(tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes (tenant_id, account_id, conversation_id, id), \n\tCONSTRAINT fk_inbox_note_revision_actor FOREIGN KEY(tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_note_revision_version CHECK (version > 0 AND action IN ('create','edit','redact') AND ((action='create' AND version=1) OR (action IN ('edit','redact') AND version>1))), \n\tCONSTRAINT ck_inbox_note_revision_content CHECK (content_hash ~ '^[0-9a-f]{64}$' AND original_content_bytes BETWEEN 0 AND 16000 AND ((action='redact' AND body IS NULL AND original_content_bytes=0) OR (action IN ('create','edit') AND original_content_bytes>0 AND ((body IS NOT NULL AND length(body) BETWEEN 1 AND 4000 AND octet_length(body)=original_content_bytes AND length(btrim(body))>0 AND body_purged_at IS NULL) OR (body IS NULL AND body_purged_at IS NOT NULL))))), \n\tCONSTRAINT ck_inbox_note_revision_retention CHECK (isfinite(created_at) AND isfinite(occurred_at) AND isfinite(body_expires_at) AND body_expires_at >= occurred_at AND (body_purged_at IS NULL OR (isfinite(body_purged_at) AND body_purged_at >= body_expires_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_note_revision_expiry ON inbox_note_revisions (tenant_id, body_expires_at, id) WHERE body IS NOT NULL',
    'CREATE INDEX ix_inbox_note_revision_search ON inbox_note_revisions USING gin (search_vector)',
    "CREATE TABLE inbox_note_mentions (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tnote_id UUID NOT NULL, \n\tversion BIGINT NOT NULL, \n\ttarget_membership_id UUID NOT NULL, \n\ttarget_membership_generation BIGINT DEFAULT '1' NOT NULL, \n\ttarget_user_id UUID NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_mention_target_scope UNIQUE (tenant_id, account_id, id, target_membership_id, target_membership_generation, target_user_id), \n\tCONSTRAINT uq_inbox_mention_revision_target UNIQUE (tenant_id, account_id, conversation_id, note_id, version, target_membership_id), \n\tCONSTRAINT fk_inbox_mention_revision FOREIGN KEY(tenant_id, account_id, conversation_id, note_id, version) REFERENCES inbox_note_revisions (tenant_id, account_id, conversation_id, note_id, version), \n\tCONSTRAINT fk_inbox_mention_target FOREIGN KEY(tenant_id, target_membership_id, target_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_mention_generation CHECK (target_membership_generation>0), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_mention_queue ON inbox_note_mentions (tenant_id, target_membership_id, account_id, created_at, id)',
    "CREATE TABLE inbox_mention_receipts (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tmention_id UUID NOT NULL, \n\ttarget_membership_id UUID NOT NULL, \n\ttarget_membership_generation BIGINT DEFAULT '1' NOT NULL, \n\ttarget_user_id UUID NOT NULL, \n\tseen_at TIMESTAMP WITH TIME ZONE, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_mention_receipt UNIQUE (tenant_id, account_id, mention_id, target_membership_id, target_membership_generation), \n\tCONSTRAINT fk_inbox_receipt_mention FOREIGN KEY(tenant_id, account_id, mention_id, target_membership_id, target_membership_generation, target_user_id) REFERENCES inbox_note_mentions (tenant_id, account_id, id, target_membership_id, target_membership_generation, target_user_id), \n\tCONSTRAINT fk_inbox_receipt_target FOREIGN KEY(tenant_id, target_membership_id, target_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_receipt_time CHECK (target_membership_generation>0 AND isfinite(created_at) AND (seen_at IS NULL OR isfinite(seen_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    "CREATE TABLE inbox_labels (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tname TEXT NOT NULL, \n\tname_key TEXT NOT NULL, \n\tcolor TEXT NOT NULL, \n\tversion BIGINT DEFAULT '1' NOT NULL, \n\tarchived_at TIMESTAMP WITH TIME ZONE, \n\tcreator_user_id UUID NOT NULL, \n\tcreator_membership_id UUID NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_label_scope UNIQUE (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_label_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id), \n\tCONSTRAINT fk_inbox_label_creator FOREIGN KEY(tenant_id, creator_membership_id, creator_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_label_content CHECK (version > 0 AND length(name) BETWEEN 1 AND 64 AND octet_length(name)<=256 AND length(btrim(name))>0 AND length(name_key) BETWEEN 1 AND 256 AND octet_length(name_key)<=1024 AND color IN ('gray','red','orange','yellow','green','blue','purple')), \n\tCONSTRAINT ck_inbox_label_time CHECK (isfinite(created_at) AND isfinite(updated_at) AND (archived_at IS NULL OR isfinite(archived_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_label_catalog ON inbox_labels (tenant_id, account_id, created_at, id)',
    'CREATE UNIQUE INDEX uq_inbox_label_active_name ON inbox_labels (tenant_id, account_id, name_key) WHERE archived_at IS NULL',
    'CREATE TABLE conversation_labels (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tlabel_id UUID NOT NULL, \n\tactor_user_id UUID NOT NULL, \n\tactor_membership_id UUID NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_conversation_label UNIQUE (tenant_id, account_id, conversation_id, label_id), \n\tCONSTRAINT fk_conversation_label_conversation FOREIGN KEY(tenant_id, account_id, conversation_id) REFERENCES conversations (tenant_id, account_id, id), \n\tCONSTRAINT fk_conversation_label_label FOREIGN KEY(tenant_id, account_id, label_id) REFERENCES inbox_labels (tenant_id, account_id, id), \n\tCONSTRAINT fk_conversation_label_actor FOREIGN KEY(tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)',
    'CREATE INDEX ix_conversation_label_filter ON conversation_labels (tenant_id, account_id, label_id, conversation_id)',
    "CREATE TABLE inbox_saved_replies (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tversion BIGINT DEFAULT '1' NOT NULL, \n\tarchived_at TIMESTAMP WITH TIME ZONE, \n\tcreator_user_id UUID NOT NULL, \n\tcreator_membership_id UUID NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_saved_reply_scope UNIQUE (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_saved_reply_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id), \n\tCONSTRAINT fk_inbox_saved_reply_creator FOREIGN KEY(tenant_id, creator_membership_id, creator_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_saved_reply_version CHECK (version > 0 AND isfinite(created_at) AND isfinite(updated_at) AND (archived_at IS NULL OR isfinite(archived_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_saved_reply_catalog ON inbox_saved_replies (tenant_id, account_id, created_at, id)',
    "CREATE TABLE inbox_saved_reply_revisions (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tsaved_reply_id UUID NOT NULL, \n\tversion BIGINT NOT NULL, \n\taction TEXT NOT NULL, \n\ttitle TEXT, \n\tbody TEXT, \n\tactor_user_id UUID NOT NULL, \n\tactor_membership_id UUID NOT NULL, \n\tactor_session_id UUID NOT NULL, \n\toriginal_content_bytes BIGINT NOT NULL, \n\tcontent_hash VARCHAR(64) NOT NULL, \n\tbody_expires_at TIMESTAMP WITH TIME ZONE, \n\tbody_purged_at TIMESTAMP WITH TIME ZONE, \n\toccurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tsearch_vector TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, coalesce(title,'') || ' ' || coalesce(body,''))) STORED, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_saved_reply_revision_scope UNIQUE (tenant_id, account_id, saved_reply_id, version), \n\tCONSTRAINT fk_inbox_saved_reply_revision_reply FOREIGN KEY(tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_saved_reply_revision_actor FOREIGN KEY(tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_saved_reply_revision_version CHECK (version > 0 AND action IN ('create','edit','archive') AND ((action='create' AND version=1) OR (action IN ('edit','archive') AND version>1))), \n\tCONSTRAINT ck_inbox_saved_reply_revision_content CHECK (content_hash ~ '^[0-9a-f]{64}$' AND original_content_bytes BETWEEN 0 AND 16480 AND ((action='archive' AND title IS NULL AND body IS NULL AND original_content_bytes=0) OR (action IN ('create','edit') AND original_content_bytes>0 AND ((title IS NOT NULL AND body IS NOT NULL AND length(title) BETWEEN 1 AND 120 AND octet_length(title)<=480 AND length(btrim(title))>0 AND length(body) BETWEEN 1 AND 4000 AND octet_length(body)<=16000 AND length(btrim(body))>0 AND octet_length(title)+octet_length(body)=original_content_bytes AND body_purged_at IS NULL) OR (title IS NULL AND body IS NULL AND body_purged_at IS NOT NULL))))), \n\tCONSTRAINT ck_inbox_saved_reply_revision_retention CHECK (isfinite(created_at) AND isfinite(occurred_at) AND (body_expires_at IS NULL OR (isfinite(body_expires_at) AND body_expires_at >= occurred_at)) AND (body_purged_at IS NULL OR isfinite(body_purged_at))), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE INDEX ix_inbox_saved_reply_revision_search ON inbox_saved_reply_revisions USING gin (search_vector)',
    "CREATE TABLE inbox_read_markers (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tconversation_id UUID NOT NULL, \n\tmembership_id UUID NOT NULL, \n\tuser_id UUID NOT NULL, \n\tmembership_generation BIGINT DEFAULT '1' NOT NULL, \n\tseen_inbound_sequence BIGINT DEFAULT '0' NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_read_marker UNIQUE (tenant_id, account_id, conversation_id, membership_id, membership_generation), \n\tCONSTRAINT fk_inbox_read_marker_conversation FOREIGN KEY(tenant_id, account_id, conversation_id) REFERENCES conversations (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_read_marker_actor FOREIGN KEY(tenant_id, membership_id, user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT ck_inbox_read_marker_sequence CHECK (membership_generation>0 AND seen_inbound_sequence >= 0 AND isfinite(created_at) AND isfinite(updated_at)), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
    'CREATE TABLE inbox_changes (\n\tid UUID NOT NULL, \n\ttenant_id UUID NOT NULL, \n\taccount_id UUID NOT NULL, \n\tsequence BIGINT NOT NULL, \n\tcommand_scope TEXT NOT NULL, \n\taction TEXT NOT NULL, \n\tidempotency_key VARCHAR(128) NOT NULL, \n\trequest_hash VARCHAR(64) NOT NULL, \n\tresponse_snapshot JSONB NOT NULL, \n\tresource_metadata JSONB DEFAULT \'{}\'::jsonb NOT NULL, \n\tretained_metadata_bytes BIGINT NOT NULL, \n\tobject_version BIGINT NOT NULL, \n\tactor_user_id UUID NOT NULL, \n\tactor_membership_id UUID NOT NULL, \n\tactor_session_id UUID NOT NULL, \n\tconversation_id UUID, \n\tnote_id UUID, \n\tlabel_id UUID, \n\tsaved_reply_id UUID, \n\toccurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tidempotency_expires_at TIMESTAMP WITH TIME ZONE NOT NULL, \n\tsynthetic BOOLEAN DEFAULT true NOT NULL, \n\tcreated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (id), \n\tCONSTRAINT uq_inbox_change_sequence UNIQUE (tenant_id, account_id, sequence), \n\tCONSTRAINT uq_inbox_change_command UNIQUE (tenant_id, account_id, command_scope, idempotency_key), \n\tCONSTRAINT fk_inbox_change_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id), \n\tCONSTRAINT fk_inbox_change_conversation FOREIGN KEY(tenant_id, account_id, conversation_id) REFERENCES conversations (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_change_actor FOREIGN KEY(tenant_id, actor_membership_id, actor_user_id) REFERENCES memberships (tenant_id, id, user_id), \n\tCONSTRAINT fk_inbox_change_note FOREIGN KEY(tenant_id, account_id, conversation_id, note_id) REFERENCES inbox_notes (tenant_id, account_id, conversation_id, id), \n\tCONSTRAINT fk_inbox_change_label FOREIGN KEY(tenant_id, account_id, label_id) REFERENCES inbox_labels (tenant_id, account_id, id), \n\tCONSTRAINT fk_inbox_change_reply FOREIGN KEY(tenant_id, account_id, saved_reply_id) REFERENCES inbox_saved_replies (tenant_id, account_id, id), \n\tCONSTRAINT ck_inbox_change_command CHECK (sequence > 0 AND object_version > 0 AND length(command_scope) BETWEEN 1 AND 256 AND command_scope ~ \'^[!-~]+$\' AND length(action) BETWEEN 1 AND 64 AND action ~ \'^[a-z_]+$\' AND length(idempotency_key) BETWEEN 1 AND 128 AND idempotency_key ~ \'^[!-~]+$\' AND request_hash ~ \'^[0-9a-f]{64}$\' AND (note_id IS NULL OR conversation_id IS NOT NULL)), \n\tCONSTRAINT ck_inbox_change_response CHECK (jsonb_typeof(response_snapshot)=\'object\' AND pg_column_size(response_snapshot)<=16384 AND NOT jsonb_path_exists(response_snapshot, \'$.**.keyvalue() ? (@.key == "body" || @.key == "text" || @.key == "title" || @.key == "name" || @.key == "snippet" || @.key == "preview")\')), \n\tCONSTRAINT ck_inbox_change_metadata CHECK (jsonb_typeof(resource_metadata)=\'object\' AND pg_column_size(resource_metadata)<=2048 AND (resource_metadata - \'label_name\' - \'color\')=\'{}\'::jsonb AND (NOT resource_metadata ? \'label_name\' OR (jsonb_typeof(resource_metadata->\'label_name\')=\'string\' AND length(resource_metadata->>\'label_name\') BETWEEN 1 AND 64 AND octet_length(resource_metadata->>\'label_name\')<=256)) AND (NOT resource_metadata ? \'color\' OR resource_metadata->>\'color\' IN (\'gray\',\'red\',\'orange\',\'yellow\',\'green\',\'blue\',\'purple\')) AND retained_metadata_bytes BETWEEN 1 AND 32768), \n\tCONSTRAINT ck_inbox_change_retention CHECK (isfinite(created_at) AND isfinite(occurred_at) AND isfinite(idempotency_expires_at) AND idempotency_expires_at >= occurred_at + interval \'7 days\'), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)',
    'CREATE INDEX ix_inbox_change_replay ON inbox_changes (tenant_id, account_id, idempotency_expires_at, id)',
    "CREATE TABLE inbox_resource_usage (\n\ttenant_id UUID NOT NULL, \n\tretained_content_bytes BIGINT DEFAULT '0' NOT NULL, \n\tnotes BIGINT DEFAULT '0' NOT NULL, \n\trevisions BIGINT DEFAULT '0' NOT NULL, \n\tmentions BIGINT DEFAULT '0' NOT NULL, \n\tmarkers BIGINT DEFAULT '0' NOT NULL, \n\tlabels BIGINT DEFAULT '0' NOT NULL, \n\tsaved_replies BIGINT DEFAULT '0' NOT NULL, \n\tchanges BIGINT DEFAULT '0' NOT NULL, \n\tpolicy_version INTEGER DEFAULT '1' NOT NULL, \n\tupdated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, \n\tPRIMARY KEY (tenant_id), \n\tCONSTRAINT ck_inbox_resource_bounds CHECK (retained_content_bytes>=0 AND notes BETWEEN 0 AND 100000 AND revisions BETWEEN 0 AND 500000 AND mentions BETWEEN 0 AND 1000000 AND markers BETWEEN 0 AND 200000 AND labels>=0 AND saved_replies>=0 AND changes BETWEEN 0 AND 1000000 AND policy_version=1 AND isfinite(updated_at)), \n\tFOREIGN KEY(tenant_id) REFERENCES workspaces (id)\n)",
)


FUNCTION_SQL = {
    "inbox_evidence_immutable": """CREATE FUNCTION public.inbox_evidence_immutable() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$ BEGIN
            RAISE EXCEPTION 'Inbox evidence is immutable' USING ERRCODE='23514';
        END $$""",
    "inbox_revision_guard": """CREATE FUNCTION public.inbox_revision_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name; expires timestamptz; parent_archived timestamptz;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox revision evidence is immutable' USING ERRCODE='23514';
            END IF;
            SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                WHERE proc.oid='public.inbox_purge_expired(uuid,integer)'::regprocedure;
            IF current_user<>permitted_owner OR OLD.body IS NULL OR NEW.body IS NOT NULL
                OR OLD.body_purged_at IS NOT NULL OR NEW.body_purged_at IS NULL THEN
                RAISE EXCEPTION 'Inbox revision evidence is immutable' USING ERRCODE='23514';
            END IF;
            expires := OLD.body_expires_at;
            IF TG_TABLE_NAME='inbox_saved_reply_revisions' THEN
                SELECT archived_at INTO parent_archived FROM public.inbox_saved_replies
                    WHERE tenant_id=OLD.tenant_id AND account_id=OLD.account_id AND id=OLD.saved_reply_id;
                IF parent_archived IS NOT NULL AND (expires IS NULL OR parent_archived+interval '30 days'<expires) THEN
                    expires := parent_archived+interval '30 days';
                END IF;
                IF NEW.title IS NOT NULL OR
                    (to_jsonb(NEW)-'body'-'title'-'body_purged_at'-'search_vector') IS DISTINCT FROM
                    (to_jsonb(OLD)-'body'-'title'-'body_purged_at'-'search_vector') THEN
                    RAISE EXCEPTION 'Inbox revision evidence is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF (to_jsonb(NEW)-'body'-'body_purged_at'-'search_vector') IS DISTINCT FROM
                (to_jsonb(OLD)-'body'-'body_purged_at'-'search_vector') THEN
                RAISE EXCEPTION 'Inbox revision evidence is immutable' USING ERRCODE='23514';
            END IF;
            IF expires IS NULL OR expires>clock_timestamp() OR NEW.body_purged_at<expires THEN
                RAISE EXCEPTION 'Inbox retained content has not expired' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_note_guard": """CREATE FUNCTION public.inbox_note_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE provenance boolean;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox note identity is retained' USING ERRCODE='23514';
            END IF;
            IF TG_OP='INSERT' THEN
                SELECT synthetic INTO provenance FROM public.conversations WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND id=NEW.conversation_id;
                IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic OR NEW.version<>1 OR NEW.redacted_at IS NOT NULL THEN
                    RAISE EXCEPTION 'Inbox note provenance is invalid' USING ERRCODE='23514';
                END IF;
            ELSE
                IF (to_jsonb(NEW)-'version'-'redacted_at'-'updated_at') IS DISTINCT FROM
                    (to_jsonb(OLD)-'version'-'redacted_at'-'updated_at') OR NEW.version<>OLD.version+1
                    OR OLD.redacted_at IS NOT NULL OR NEW.updated_at<OLD.updated_at THEN
                    RAISE EXCEPTION 'Inbox note identity or version is immutable' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_catalog_guard": """CREATE FUNCTION public.inbox_catalog_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted boolean; old_record jsonb; new_record jsonb; existing bigint;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox catalog identity is retained' USING ERRCODE='23514';
            END IF;
            IF TG_OP='INSERT' THEN
                PERFORM id FROM public.messenger_accounts WHERE tenant_id=NEW.tenant_id AND id=NEW.account_id FOR NO KEY UPDATE;
                SELECT connector_type='simulator' OR (connector_type='max_bot_api' AND
                    (EXISTS (SELECT 1 FROM public.max_bot_connections connection WHERE connection.tenant_id=NEW.tenant_id
                        AND connection.account_id=NEW.account_id AND connection.synthetic) OR
                     EXISTS (SELECT 1 FROM public.max_bot_connection_attempts attempt WHERE attempt.tenant_id=NEW.tenant_id
                        AND attempt.account_id=NEW.account_id AND attempt.synthetic)))
                    INTO permitted FROM public.messenger_accounts WHERE tenant_id=NEW.tenant_id AND id=NEW.account_id;
                IF permitted IS NULL OR permitted IS DISTINCT FROM NEW.synthetic OR NEW.version<>1 OR NEW.archived_at IS NOT NULL THEN
                    RAISE EXCEPTION 'Inbox catalog provenance is invalid' USING ERRCODE='23514';
                END IF;
                IF TG_TABLE_NAME='inbox_labels' THEN
                    SELECT count(*) INTO existing FROM public.inbox_labels WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id;
                ELSE
                    SELECT count(*) INTO existing FROM public.inbox_saved_replies WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id;
                END IF;
                IF existing>=1000 THEN
                    RAISE EXCEPTION 'Inbox catalog row limit reached' USING ERRCODE='23514';
                END IF;
            ELSE
                old_record := to_jsonb(OLD)-'version'-'archived_at'-'updated_at';
                new_record := to_jsonb(NEW)-'version'-'archived_at'-'updated_at';
                IF TG_TABLE_NAME='inbox_labels' THEN
                    old_record := old_record-'name'-'name_key'-'color';
                    new_record := new_record-'name'-'name_key'-'color';
                END IF;
                IF old_record IS DISTINCT FROM new_record OR NEW.version<>OLD.version+1
                    OR OLD.archived_at IS NOT NULL OR NEW.updated_at<OLD.updated_at THEN
                    RAISE EXCEPTION 'Inbox catalog identity or version is immutable' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_current_revision_guard": """CREATE FUNCTION public.inbox_current_revision_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE current_version bigint; terminal_at timestamptz; current_action text; origin_version bigint; parent_id uuid;
        BEGIN
            IF TG_TABLE_NAME IN ('inbox_notes','inbox_note_revisions') THEN
                IF TG_TABLE_NAME='inbox_notes' THEN parent_id := NEW.id; ELSE parent_id := NEW.note_id; END IF;
                SELECT version,redacted_at INTO current_version,terminal_at FROM public.inbox_notes
                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=parent_id;
                SELECT action INTO current_action FROM public.inbox_note_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND note_id=parent_id AND version=current_version;
                SELECT max(version) INTO origin_version FROM public.inbox_note_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND note_id=parent_id;
                IF current_version IS NULL OR current_action IS NULL OR origin_version<>current_version
                    OR ((terminal_at IS NOT NULL) IS DISTINCT FROM (current_action='redact')) THEN
                    RAISE EXCEPTION 'Inbox current note revision is required' USING ERRCODE='23514';
                END IF;
            ELSE
                IF TG_TABLE_NAME='inbox_saved_replies' THEN parent_id := NEW.id; ELSE parent_id := NEW.saved_reply_id; END IF;
                SELECT version,archived_at INTO current_version,terminal_at FROM public.inbox_saved_replies
                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=parent_id;
                SELECT action INTO current_action FROM public.inbox_saved_reply_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND saved_reply_id=parent_id AND version=current_version;
                SELECT max(version) INTO origin_version FROM public.inbox_saved_reply_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND saved_reply_id=parent_id;
                IF current_version IS NULL OR current_action IS NULL OR origin_version<>current_version
                    OR ((terminal_at IS NOT NULL) IS DISTINCT FROM (current_action='archive')) THEN
                    RAISE EXCEPTION 'Inbox current saved reply revision is required' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NULL;
        END $$""",
    "inbox_revision_insert_guard": """CREATE FUNCTION public.inbox_revision_insert_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE provenance boolean; previous bigint;
        BEGIN
            IF NEW.body_purged_at IS NOT NULL THEN
                RAISE EXCEPTION 'Inbox revision must begin with retained content' USING ERRCODE='23514';
            END IF;
            IF TG_TABLE_NAME='inbox_note_revisions' THEN
                SELECT synthetic INTO provenance FROM public.inbox_notes WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id AND id=NEW.note_id;
                SELECT coalesce(max(version),0) INTO previous FROM public.inbox_note_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND note_id=NEW.note_id;
            ELSE
                SELECT synthetic INTO provenance FROM public.inbox_saved_replies WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND id=NEW.saved_reply_id;
                SELECT coalesce(max(version),0) INTO previous FROM public.inbox_saved_reply_revisions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND saved_reply_id=NEW.saved_reply_id;
            END IF;
            IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic OR NEW.version<>previous+1 THEN
                RAISE EXCEPTION 'Inbox revision provenance or sequence is invalid' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_mention_insert_guard": """CREATE FUNCTION public.inbox_mention_insert_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE provenance boolean; eligible boolean; existing bigint;
        BEGIN
            SELECT synthetic INTO provenance FROM public.inbox_note_revisions WHERE tenant_id=NEW.tenant_id
                AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id AND note_id=NEW.note_id AND version=NEW.version;
            SELECT revoked_at IS NULL AND access_generation=NEW.target_membership_generation
                AND role IN ('owner','admin','supervisor','operator') AND
                (all_accounts OR NEW.account_id=ANY(account_ids)) INTO eligible FROM public.memberships
                WHERE tenant_id=NEW.tenant_id AND id=NEW.target_membership_id AND user_id=NEW.target_user_id FOR SHARE;
            SELECT count(*) INTO existing FROM public.inbox_note_mentions WHERE tenant_id=NEW.tenant_id
                AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id AND note_id=NEW.note_id AND version=NEW.version;
            IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic OR eligible IS DISTINCT FROM true OR existing>=10 THEN
                RAISE EXCEPTION 'Inbox mention target or bound is invalid' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_marker_guard": """CREATE FUNCTION public.inbox_marker_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE provenance boolean; inbound bigint;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox read evidence is retained' USING ERRCODE='23514';
            END IF;
            IF TG_TABLE_NAME='inbox_read_markers' THEN
                SELECT synthetic,last_inbound_live_sequence INTO provenance,inbound FROM public.conversations
                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=NEW.conversation_id;
                IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic OR NEW.seen_inbound_sequence>inbound OR
                    (NEW.seen_inbound_sequence>0 AND NOT EXISTS (SELECT 1 FROM public.messages WHERE tenant_id=NEW.tenant_id
                     AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id AND direction='inbound'
                     AND source='live' AND conversation_sequence=NEW.seen_inbound_sequence)) THEN
                    RAISE EXCEPTION 'Inbox read marker must cover existing live incoming' USING ERRCODE='23514';
                END IF;
                IF TG_OP='UPDATE' AND (NEW.seen_inbound_sequence<OLD.seen_inbound_sequence OR NEW.updated_at<OLD.updated_at OR
                    (to_jsonb(NEW)-'seen_inbound_sequence'-'updated_at') IS DISTINCT FROM
                    (to_jsonb(OLD)-'seen_inbound_sequence'-'updated_at')) THEN
                    RAISE EXCEPTION 'Inbox read marker is monotonic' USING ERRCODE='23514';
                END IF;
            ELSE
                SELECT synthetic INTO provenance FROM public.inbox_note_mentions WHERE tenant_id=NEW.tenant_id
                    AND account_id=NEW.account_id AND id=NEW.mention_id
                    AND target_membership_id=NEW.target_membership_id
                    AND target_membership_generation=NEW.target_membership_generation AND target_user_id=NEW.target_user_id;
                IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic THEN
                    RAISE EXCEPTION 'Inbox mention receipt provenance is invalid' USING ERRCODE='23514';
                END IF;
                IF TG_OP='UPDATE' AND ((OLD.seen_at IS NOT NULL AND (NEW.seen_at IS NULL OR NEW.seen_at<OLD.seen_at)) OR
                    (to_jsonb(NEW)-'seen_at') IS DISTINCT FROM (to_jsonb(OLD)-'seen_at')) THEN
                    RAISE EXCEPTION 'Inbox mention receipt is monotonic' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_link_guard": """CREATE FUNCTION public.inbox_link_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE provenance boolean; label_archived timestamptz; existing bigint;
        BEGIN
            IF TG_OP='UPDATE' THEN
                RAISE EXCEPTION 'Inbox label links cannot be rewritten' USING ERRCODE='23514';
            END IF;
            SELECT synthetic INTO provenance FROM public.conversations WHERE tenant_id=NEW.tenant_id
                AND account_id=NEW.account_id AND id=NEW.conversation_id;
            SELECT archived_at INTO label_archived FROM public.inbox_labels WHERE tenant_id=NEW.tenant_id
                AND account_id=NEW.account_id AND id=NEW.label_id;
            SELECT count(*) INTO existing FROM public.conversation_labels WHERE tenant_id=NEW.tenant_id
                AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id;
            IF provenance IS NULL OR provenance IS DISTINCT FROM NEW.synthetic OR label_archived IS NOT NULL OR existing>=20 THEN
                RAISE EXCEPTION 'Inbox label link provenance or bound is invalid' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_resource_guard": """CREATE FUNCTION public.inbox_resource_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE permitted_owner name;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Inbox resource evidence is retained' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                SELECT role.rolname INTO permitted_owner FROM pg_catalog.pg_proc proc
                    JOIN pg_catalog.pg_roles role ON role.oid=proc.proowner
                    WHERE proc.oid='public.inbox_purge_expired(uuid,integer)'::regprocedure;
                IF NEW.tenant_id<>OLD.tenant_id OR NEW.policy_version<>OLD.policy_version OR NEW.updated_at<OLD.updated_at OR
                    NEW.notes<OLD.notes OR NEW.revisions<OLD.revisions OR NEW.mentions<OLD.mentions OR NEW.markers<OLD.markers
                    OR NEW.labels<OLD.labels OR NEW.saved_replies<OLD.saved_replies OR NEW.changes<OLD.changes
                    OR (NEW.retained_content_bytes<OLD.retained_content_bytes AND current_user<>permitted_owner) THEN
                    RAISE EXCEPTION 'Inbox resource occupancy cannot be released by runtime' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_attention_guard": """CREATE FUNCTION public.inbox_attention_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$ BEGIN
            IF TG_TABLE_NAME='messages' THEN
                IF TG_OP='UPDATE' AND NEW.reply_covers_incoming_sequence IS DISTINCT FROM OLD.reply_covers_incoming_sequence THEN
                    RAISE EXCEPTION 'Reply incoming coverage is immutable' USING ERRCODE='23514';
                END IF;
                IF TG_OP='INSERT' AND NEW.reply_covers_incoming_sequence>0 AND NOT EXISTS (SELECT 1 FROM public.messages
                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id
                    AND conversation_sequence=NEW.reply_covers_incoming_sequence AND direction='inbound' AND source='live') THEN
                    RAISE EXCEPTION 'Reply coverage requires existing live incoming' USING ERRCODE='23514';
                END IF;
            ELSIF TG_TABLE_NAME='messenger_accounts' THEN
                IF NEW.next_inbox_sequence<OLD.next_inbox_sequence THEN
                    RAISE EXCEPTION 'Inbox account sequence is monotonic' USING ERRCODE='23514';
                END IF;
            ELSE
                IF NEW.next_note_sequence<OLD.next_note_sequence OR NEW.labels_version<OLD.labels_version OR
                    NEW.last_inbound_live_sequence<OLD.last_inbound_live_sequence OR
                    NEW.last_answered_inbound_sequence<OLD.last_answered_inbound_sequence OR NEW.attention_version<OLD.attention_version THEN
                    RAISE EXCEPTION 'Inbox attention and private versions are monotonic' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_membership_generation_guard": """CREATE FUNCTION public.inbox_membership_generation_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$ BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.access_generation<>1 THEN
                    RAISE EXCEPTION 'New membership must start at access generation one' USING ERRCODE='23514';
                END IF;
            ELSIF OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS NULL THEN
                IF NEW.access_generation=OLD.access_generation THEN
                    NEW.access_generation := OLD.access_generation+1;
                ELSIF NEW.access_generation<>OLD.access_generation+1 THEN
                    RAISE EXCEPTION 'Membership reactivation requires a new access generation' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.access_generation<>OLD.access_generation THEN
                RAISE EXCEPTION 'Membership access generation is immutable between reactivations' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "inbox_attention_evidence_guard": """CREATE FUNCTION public.inbox_attention_evidence_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE parent_id uuid; current_inbound bigint; current_answered bigint; inbound bigint; answered bigint;
        BEGIN
            IF TG_TABLE_NAME='conversations' THEN parent_id := NEW.id; ELSE parent_id := NEW.conversation_id; END IF;
            SELECT last_inbound_live_sequence,last_answered_inbound_sequence INTO current_inbound,current_answered
                FROM public.conversations WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=parent_id;
            SELECT coalesce(max(conversation_sequence) FILTER (WHERE direction='inbound'),0),
                coalesce(max(reply_covers_incoming_sequence) FILTER (WHERE direction='outbound'
                    AND status IN ('provider_accepted','delivered','read')),0)
                INTO inbound,answered FROM public.messages WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id
                    AND conversation_id=parent_id AND source='live';
            IF current_inbound IS NULL OR current_inbound<>inbound OR current_answered>answered THEN
                RAISE EXCEPTION 'Inbox attention requires persisted live message evidence' USING ERRCODE='23514';
            END IF;
            RETURN NULL;
        END $$""",
}

PURGE_SQL = """CREATE FUNCTION public.inbox_purge_expired(tenant_uuid uuid, batch_limit integer)
    RETURNS TABLE (purged_revisions integer, released_bytes bigint)
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
    DECLARE item record; released bigint := 0; purged integer := 0; now_at timestamptz;
        candidate_notes uuid[]; candidate_replies uuid[]; candidate_accounts uuid[]; locked_accounts uuid[];
    BEGIN
        IF tenant_uuid IS NULL OR batch_limit IS NULL OR batch_limit<1 OR batch_limit>100 THEN
            RAISE EXCEPTION 'Invalid bounded Inbox retention request' USING ERRCODE='23514';
        END IF;
        now_at := clock_timestamp();
        -- At most batch_limit candidate rows/accounts, before any account lock.
        SELECT array_agg(id) FILTER (WHERE kind='note'),array_agg(id) FILTER (WHERE kind='reply'),
            array_agg(DISTINCT account_id ORDER BY account_id)
            INTO candidate_notes,candidate_replies,candidate_accounts
        FROM (SELECT * FROM (
            SELECT revision.id,revision.account_id,revision.body_expires_at AS expires,'note' AS kind
                FROM public.inbox_note_revisions revision WHERE revision.tenant_id=tenant_uuid
                AND revision.body IS NOT NULL AND revision.body_expires_at<=now_at
            UNION ALL
            SELECT revision.id,revision.account_id,
                CASE WHEN revision.body_expires_at IS NULL THEN reply.archived_at+interval '30 days'
                     WHEN reply.archived_at IS NULL THEN revision.body_expires_at
                     ELSE least(revision.body_expires_at,reply.archived_at+interval '30 days') END AS expires,'reply' AS kind
                FROM public.inbox_saved_reply_revisions revision JOIN public.inbox_saved_replies reply
                ON reply.tenant_id=revision.tenant_id AND reply.account_id=revision.account_id AND reply.id=revision.saved_reply_id
                WHERE revision.tenant_id=tenant_uuid AND revision.body IS NOT NULL AND
                    ((revision.body_expires_at IS NOT NULL AND revision.body_expires_at<=now_at) OR
                     (reply.archived_at IS NOT NULL AND reply.archived_at+interval '30 days'<=now_at))) eligible
            ORDER BY expires,id,kind LIMIT batch_limit) candidates;
        -- Same account mutex as writers; busy accounts wait until a later pass.
        SELECT array_agg(id ORDER BY id) INTO locked_accounts FROM
            (SELECT id FROM public.messenger_accounts WHERE tenant_id=tenant_uuid AND id=ANY(candidate_accounts)
                ORDER BY id FOR NO KEY UPDATE SKIP LOCKED) locked;
        IF locked_accounts IS NULL THEN RETURN QUERY SELECT 0,0::bigint; RETURN; END IF;
        PERFORM tenant_id FROM public.inbox_resource_usage WHERE tenant_id=tenant_uuid FOR UPDATE;
        now_at := clock_timestamp();
        FOR item IN
            SELECT revision.id,revision.original_content_bytes FROM public.inbox_note_revisions revision
            WHERE revision.tenant_id=tenant_uuid AND revision.id=ANY(candidate_notes)
                AND revision.account_id=ANY(locked_accounts) AND revision.body IS NOT NULL AND revision.body_expires_at<=now_at
            ORDER BY revision.body_expires_at,revision.id LIMIT batch_limit FOR UPDATE
        LOOP
            UPDATE public.inbox_note_revisions SET body=NULL,body_purged_at=now_at WHERE id=item.id AND tenant_id=tenant_uuid;
            released := released+item.original_content_bytes; purged := purged+1;
        END LOOP;
        IF purged<batch_limit THEN
            FOR item IN
                SELECT revision.id,revision.original_content_bytes FROM public.inbox_saved_reply_revisions revision
                JOIN public.inbox_saved_replies reply ON reply.tenant_id=revision.tenant_id
                    AND reply.account_id=revision.account_id AND reply.id=revision.saved_reply_id
                WHERE revision.tenant_id=tenant_uuid AND revision.id=ANY(candidate_replies)
                    AND revision.account_id=ANY(locked_accounts) AND revision.body IS NOT NULL AND
                    ((revision.body_expires_at IS NOT NULL AND revision.body_expires_at<=now_at) OR
                     (reply.archived_at IS NOT NULL AND reply.archived_at+interval '30 days'<=now_at))
                ORDER BY revision.occurred_at,revision.id LIMIT (batch_limit-purged) FOR UPDATE OF revision
            LOOP
                UPDATE public.inbox_saved_reply_revisions SET title=NULL,body=NULL,body_purged_at=now_at
                    WHERE id=item.id AND tenant_id=tenant_uuid;
                released := released+item.original_content_bytes; purged := purged+1;
            END LOOP;
        END IF;
        IF released>0 THEN
            UPDATE public.inbox_resource_usage SET retained_content_bytes=retained_content_bytes-released,
                updated_at=now_at WHERE tenant_id=tenant_uuid;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Inbox retention meter is required' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN QUERY SELECT purged,released;
    END $$"""

TRIGGER_SQL = (
    "CREATE TRIGGER inbox_note_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_notes FOR EACH ROW EXECUTE FUNCTION public.inbox_note_guard()",
    "CREATE TRIGGER inbox_label_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_labels FOR EACH ROW EXECUTE FUNCTION public.inbox_catalog_guard()",
    "CREATE TRIGGER inbox_saved_reply_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_saved_replies FOR EACH ROW EXECUTE FUNCTION public.inbox_catalog_guard()",
    "CREATE TRIGGER inbox_note_revision_immutable BEFORE UPDATE OR DELETE ON public.inbox_note_revisions FOR EACH ROW EXECUTE FUNCTION public.inbox_revision_guard()",
    "CREATE TRIGGER inbox_saved_reply_revision_immutable BEFORE UPDATE OR DELETE ON public.inbox_saved_reply_revisions FOR EACH ROW EXECUTE FUNCTION public.inbox_revision_guard()",
    "CREATE TRIGGER inbox_note_revision_insert BEFORE INSERT ON public.inbox_note_revisions FOR EACH ROW EXECUTE FUNCTION public.inbox_revision_insert_guard()",
    "CREATE TRIGGER inbox_saved_reply_revision_insert BEFORE INSERT ON public.inbox_saved_reply_revisions FOR EACH ROW EXECUTE FUNCTION public.inbox_revision_insert_guard()",
    "CREATE TRIGGER inbox_note_mention_insert BEFORE INSERT ON public.inbox_note_mentions FOR EACH ROW EXECUTE FUNCTION public.inbox_mention_insert_guard()",
    "CREATE TRIGGER inbox_note_mention_immutable BEFORE UPDATE OR DELETE ON public.inbox_note_mentions FOR EACH ROW EXECUTE FUNCTION public.inbox_evidence_immutable()",
    "CREATE TRIGGER inbox_change_immutable BEFORE UPDATE OR DELETE ON public.inbox_changes FOR EACH ROW EXECUTE FUNCTION public.inbox_evidence_immutable()",
    "CREATE TRIGGER inbox_read_marker_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_read_markers FOR EACH ROW EXECUTE FUNCTION public.inbox_marker_guard()",
    "CREATE TRIGGER inbox_mention_receipt_guard BEFORE INSERT OR UPDATE OR DELETE ON public.inbox_mention_receipts FOR EACH ROW EXECUTE FUNCTION public.inbox_marker_guard()",
    "CREATE TRIGGER inbox_label_link_guard BEFORE INSERT OR UPDATE ON public.conversation_labels FOR EACH ROW EXECUTE FUNCTION public.inbox_link_guard()",
    "CREATE TRIGGER inbox_resource_guard BEFORE UPDATE OR DELETE ON public.inbox_resource_usage FOR EACH ROW EXECUTE FUNCTION public.inbox_resource_guard()",
    "CREATE TRIGGER inbox_message_coverage_guard BEFORE INSERT OR UPDATE ON public.messages FOR EACH ROW EXECUTE FUNCTION public.inbox_attention_guard()",
    "CREATE TRIGGER inbox_account_sequence_guard BEFORE UPDATE ON public.messenger_accounts FOR EACH ROW EXECUTE FUNCTION public.inbox_attention_guard()",
    "CREATE TRIGGER inbox_conversation_attention_guard BEFORE UPDATE ON public.conversations FOR EACH ROW EXECUTE FUNCTION public.inbox_attention_guard()",
    "CREATE TRIGGER inbox_membership_generation_guard BEFORE INSERT OR UPDATE ON public.memberships FOR EACH ROW EXECUTE FUNCTION public.inbox_membership_generation_guard()",
    "CREATE CONSTRAINT TRIGGER inbox_attention_evidence_guard AFTER INSERT OR UPDATE ON public.messages DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_attention_evidence_guard()",
    "CREATE CONSTRAINT TRIGGER inbox_attention_evidence_guard AFTER INSERT OR UPDATE ON public.conversations DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_attention_evidence_guard()",
    *(f'CREATE CONSTRAINT TRIGGER inbox_current_revision_guard AFTER INSERT OR UPDATE ON public.{table} '
      'DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.inbox_current_revision_guard()'
      for table in ('inbox_notes','inbox_note_revisions','inbox_saved_replies','inbox_saved_reply_revisions')),
)

BACKFILL_SQL = (
    """UPDATE public.messages outbound SET reply_covers_incoming_sequence=(SELECT coalesce(max(inbound.conversation_sequence),0)
        FROM public.messages inbound WHERE inbound.tenant_id=outbound.tenant_id AND inbound.account_id=outbound.account_id
        AND inbound.conversation_id=outbound.conversation_id AND inbound.source='live' AND inbound.direction='inbound'
        AND inbound.conversation_sequence<outbound.conversation_sequence)
        WHERE outbound.direction='outbound' AND outbound.source='live'
          AND outbound.actor_origin IN ('operator','integration','system')""",
    """UPDATE public.conversations conversation SET
        last_inbound_live_sequence=coalesce((SELECT max(message.conversation_sequence) FROM public.messages message
            WHERE message.tenant_id=conversation.tenant_id AND message.account_id=conversation.account_id
              AND message.conversation_id=conversation.id AND message.source='live' AND message.direction='inbound'),0),
        last_answered_inbound_sequence=coalesce((SELECT max(message.reply_covers_incoming_sequence) FROM public.messages message
            WHERE message.tenant_id=conversation.tenant_id AND message.account_id=conversation.account_id
              AND message.conversation_id=conversation.id AND message.source='live' AND message.direction='outbound'
              AND message.status IN ('provider_accepted','delivered','read')),0)""",
)


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", runtime) or runtime == MAINTENANCE_ROLE:
        raise ValueError("unsafe runtime role identifier")
    op.execute(sa.text("LOCK TABLE public.messenger_accounts,public.conversations,public.messages IN ACCESS EXCLUSIVE MODE"))
    op.execute(sa.text("""DO $$ BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='messenger_inbox_maintenance') THEN
            CREATE ROLE messenger_inbox_maintenance NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
        END IF;
        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='messenger_inbox_maintenance' AND
            (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)) OR
            EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members member JOIN pg_catalog.pg_roles role ON role.oid=member.member
                WHERE role.rolname='messenger_inbox_maintenance') THEN
            RAISE EXCEPTION 'Unsafe isolated Inbox maintenance role';
        END IF;
    END $$"""))
    op.add_column("messenger_accounts", sa.Column("next_inbox_sequence", sa.BigInteger, nullable=False, server_default="0"))
    op.add_column("memberships", sa.Column("access_generation", sa.BigInteger, nullable=False, server_default="1"))
    op.create_check_constraint("ck_membership_access_generation", "memberships", "access_generation > 0")
    op.create_check_constraint("ck_account_inbox_sequence", "messenger_accounts", "next_inbox_sequence >= 0")
    for name, default in (("next_note_sequence", "0"), ("labels_version", "1"), ("last_inbound_live_sequence", "0"),
                          ("last_answered_inbound_sequence", "0"), ("attention_version", "1")):
        op.add_column("conversations", sa.Column(name, sa.BigInteger, nullable=False, server_default=default))
    op.add_column("messages", sa.Column("reply_covers_incoming_sequence", sa.BigInteger))
    op.execute(sa.text("ALTER TABLE public.messages ADD COLUMN search_vector tsvector "
        "GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, coalesce(text,''))) STORED"))
    for statement in BACKFILL_SQL:
        op.execute(sa.text(statement))
    op.create_check_constraint("ck_message_reply_coverage", "messages",
        "reply_covers_incoming_sequence IS NULL OR (direction='outbound' AND source='live' "
        "AND reply_covers_incoming_sequence >= 0 AND reply_covers_incoming_sequence < conversation_sequence)")
    op.create_check_constraint("ck_conversation_attention", "conversations",
        "next_note_sequence >= 0 AND labels_version > 0 AND attention_version > 0 "
        "AND last_inbound_live_sequence >= 0 AND last_inbound_live_sequence <= next_sequence "
        "AND last_answered_inbound_sequence >= 0 AND last_answered_inbound_sequence <= last_inbound_live_sequence")
    op.execute(sa.text("CREATE INDEX ix_message_search_vector ON public.messages USING gin (search_vector)"))
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.execute(sa.text(PURGE_SQL))
    op.execute(sa.text("REVOKE ALL ON FUNCTION public.inbox_purge_expired(uuid,integer) FROM PUBLIC"))
    op.execute(sa.text('GRANT USAGE ON SCHEMA public TO "messenger_inbox_maintenance"'))
    op.execute(sa.text('GRANT EXECUTE ON FUNCTION public.inbox_purge_expired(uuid,integer) TO "messenger_inbox_maintenance"'))
    for name, statement in FUNCTION_SQL.items():
        op.execute(sa.text(statement))
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION public."{name}"() FROM PUBLIC'))
    for statement in TRIGGER_SQL:
        op.execute(sa.text(statement))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    immutable = {"inbox_note_revisions", "inbox_note_mentions", "inbox_saved_reply_revisions", "inbox_changes"}
    for table in TENANT_TABLES:
        op.execute(sa.text(f'ALTER TABLE public."{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE public."{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON public."{table}" TO "{runtime}" '
            f'USING ({predicate}) WITH CHECK ({predicate})'))
        grants = "SELECT, INSERT" if table in immutable else "SELECT, INSERT, UPDATE"
        if table == "conversation_labels":
            grants = "SELECT, INSERT, DELETE"
        op.execute(sa.text(f'GRANT {grants} ON public."{table}" TO "{runtime}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
