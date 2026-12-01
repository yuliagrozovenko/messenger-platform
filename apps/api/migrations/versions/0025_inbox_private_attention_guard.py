"""Avoid message-history scans for private conversation-only changes.

The message proof guard stays authoritative for message inserts/updates and
conversation attention changes. Notes/labels update independent counters and
need no repeated scan when incoming/answered attention remains unchanged.
"""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None

FUNCTION_SQL = "CREATE OR REPLACE FUNCTION public.inbox_attention_evidence_guard() RETURNS trigger\n        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$\n        DECLARE parent_id uuid; current_inbound bigint; current_answered bigint; inbound bigint; answered bigint;\n        BEGIN\n            -- Private sequence/label writes do not change customer attention.\n            -- Nest these checks so messages never evaluate conversation fields.\n            IF TG_TABLE_NAME='conversations' AND TG_OP='UPDATE' THEN\n                IF OLD.last_inbound_live_sequence=NEW.last_inbound_live_sequence\n                    AND OLD.last_answered_inbound_sequence=NEW.last_answered_inbound_sequence THEN\n                    RETURN NULL;\n                END IF;\n            END IF;\n            IF TG_TABLE_NAME='conversations' THEN parent_id := NEW.id; ELSE parent_id := NEW.conversation_id; END IF;\n            SELECT last_inbound_live_sequence,last_answered_inbound_sequence INTO current_inbound,current_answered\n                FROM public.conversations WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=parent_id;\n            SELECT coalesce(max(conversation_sequence) FILTER (WHERE direction='inbound'),0),\n                coalesce(max(reply_covers_incoming_sequence) FILTER (WHERE direction='outbound'\n                    AND (reply_confirmed_at IS NOT NULL OR status IN ('provider_accepted','delivered','read'))),0)\n                INTO inbound,answered FROM public.messages WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id\n                    AND conversation_id=parent_id AND source='live';\n            IF current_inbound IS NULL OR current_inbound<>inbound OR current_answered>answered THEN\n                RAISE EXCEPTION 'Inbox attention requires persisted live message evidence' USING ERRCODE='23514';\n            END IF;\n            RETURN NULL;\n        END $$"


def upgrade():
    op.execute(sa.text(FUNCTION_SQL))
    op.execute(sa.text("REVOKE ALL ON FUNCTION public.inbox_attention_evidence_guard() FROM PUBLIC"))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
