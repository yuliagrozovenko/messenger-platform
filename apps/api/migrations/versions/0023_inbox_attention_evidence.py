"""Retain immutable answer proof after a later contradictory status receipt.

0022 has already been applied locally. This forward correction derives proof
once from retained historical success, then preserves it with message identity;
future event retention cannot reopen an already answered incoming sequence.
"""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

FUNCTION_SQL = {
    "inbox_attention_guard": "CREATE OR REPLACE FUNCTION public.inbox_attention_guard() RETURNS trigger\n        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$ BEGIN\n            IF TG_TABLE_NAME='messages' THEN\n                IF TG_OP='UPDATE' AND OLD.reply_confirmed_at IS NOT NULL\n                    AND NEW.reply_confirmed_at IS DISTINCT FROM OLD.reply_confirmed_at THEN\n                    RAISE EXCEPTION 'Confirmed reply coverage proof is immutable' USING ERRCODE='23514';\n                END IF;\n                IF NEW.reply_confirmed_at IS NOT NULL AND (TG_OP='INSERT' OR OLD.reply_confirmed_at IS NULL)\n                    AND (NEW.status NOT IN ('provider_accepted','delivered','read') OR NEW.direction<>'outbound'\n                        OR NEW.source<>'live' OR NEW.reply_covers_incoming_sequence IS NULL\n                        OR NOT isfinite(NEW.reply_confirmed_at)) THEN\n                    RAISE EXCEPTION 'Reply confirmation requires verified success state' USING ERRCODE='23514';\n                END IF;\n                IF TG_OP='UPDATE' AND NEW.reply_covers_incoming_sequence IS DISTINCT FROM OLD.reply_covers_incoming_sequence THEN\n                    RAISE EXCEPTION 'Reply incoming coverage is immutable' USING ERRCODE='23514';\n                END IF;\n                IF TG_OP='INSERT' AND NEW.reply_covers_incoming_sequence>0 AND NOT EXISTS (SELECT 1 FROM public.messages\n                    WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND conversation_id=NEW.conversation_id\n                    AND conversation_sequence=NEW.reply_covers_incoming_sequence AND direction='inbound' AND source='live') THEN\n                    RAISE EXCEPTION 'Reply coverage requires existing live incoming' USING ERRCODE='23514';\n                END IF;\n            ELSIF TG_TABLE_NAME='messenger_accounts' THEN\n                IF NEW.next_inbox_sequence<OLD.next_inbox_sequence THEN\n                    RAISE EXCEPTION 'Inbox account sequence is monotonic' USING ERRCODE='23514';\n                END IF;\n            ELSE\n                IF NEW.next_note_sequence<OLD.next_note_sequence OR NEW.labels_version<OLD.labels_version OR\n                    NEW.last_inbound_live_sequence<OLD.last_inbound_live_sequence OR\n                    NEW.last_answered_inbound_sequence<OLD.last_answered_inbound_sequence OR NEW.attention_version<OLD.attention_version THEN\n                    RAISE EXCEPTION 'Inbox attention and private versions are monotonic' USING ERRCODE='23514';\n                END IF;\n            END IF;\n            RETURN NEW;\n        END $$",
    "inbox_attention_evidence_guard": "CREATE OR REPLACE FUNCTION public.inbox_attention_evidence_guard() RETURNS trigger\n        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$\n        DECLARE parent_id uuid; current_inbound bigint; current_answered bigint; inbound bigint; answered bigint;\n        BEGIN\n            IF TG_TABLE_NAME='conversations' THEN parent_id := NEW.id; ELSE parent_id := NEW.conversation_id; END IF;\n            SELECT last_inbound_live_sequence,last_answered_inbound_sequence INTO current_inbound,current_answered\n                FROM public.conversations WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id AND id=parent_id;\n            SELECT coalesce(max(conversation_sequence) FILTER (WHERE direction='inbound'),0),\n                coalesce(max(reply_covers_incoming_sequence) FILTER (WHERE direction='outbound'\n                    AND (reply_confirmed_at IS NOT NULL OR status IN ('provider_accepted','delivered','read'))),0)\n                INTO inbound,answered FROM public.messages WHERE tenant_id=NEW.tenant_id AND account_id=NEW.account_id\n                    AND conversation_id=parent_id AND source='live';\n            IF current_inbound IS NULL OR current_inbound<>inbound OR current_answered>answered THEN\n                RAISE EXCEPTION 'Inbox attention requires persisted live message evidence' USING ERRCODE='23514';\n            END IF;\n            RETURN NULL;\n        END $$",
}

PROOF_BACKFILL_SQL = """UPDATE public.messages message SET reply_confirmed_at=coalesce(
    (SELECT min(evidence.created_at) FROM public.event_log evidence WHERE evidence.tenant_id=message.tenant_id
        AND evidence.account_id=message.account_id AND evidence.message_id=message.id
        AND evidence.event_type='message.status_changed'
        AND evidence.body->'payload'->>'status' IN ('provider_accepted','delivered','read')),
    message.updated_at)
    WHERE message.direction='outbound' AND message.source='live'
        AND message.reply_covers_incoming_sequence IS NOT NULL AND message.reply_confirmed_at IS NULL
        AND (message.status IN ('provider_accepted','delivered','read') OR EXISTS (
            SELECT 1 FROM public.event_log evidence WHERE evidence.tenant_id=message.tenant_id
                AND evidence.account_id=message.account_id AND evidence.message_id=message.id
                AND evidence.event_type='message.status_changed'
                AND evidence.body->'payload'->>'status' IN ('provider_accepted','delivered','read')))"""

BACKFILL_SQL = """WITH confirmed AS (
    SELECT tenant_id,account_id,conversation_id,max(reply_covers_incoming_sequence) AS covered
        FROM public.messages WHERE direction='outbound' AND source='live' AND reply_confirmed_at IS NOT NULL
        GROUP BY tenant_id,account_id,conversation_id)
    UPDATE public.conversations conversation SET last_answered_inbound_sequence=confirmed.covered,
        attention_version=conversation.attention_version+1 FROM confirmed
    WHERE conversation.tenant_id=confirmed.tenant_id AND conversation.account_id=confirmed.account_id
        AND conversation.id=confirmed.conversation_id AND confirmed.covered>conversation.last_answered_inbound_sequence"""


def upgrade():
    op.execute(sa.text("LOCK TABLE public.conversations,public.messages,public.event_log IN ACCESS EXCLUSIVE MODE"))
    op.add_column("messages", sa.Column("reply_confirmed_at", sa.DateTime(timezone=True)))
    op.create_check_constraint("ck_message_reply_confirmation", "messages",
        "reply_confirmed_at IS NULL OR (direction='outbound' AND source='live' "
        "AND reply_covers_incoming_sequence IS NOT NULL AND isfinite(reply_confirmed_at))")
    # Historical derivation precedes the new immutable proof guard. All original
    # message columns, IDs/hashes and events remain byte-for-byte unchanged.
    op.execute(sa.text(PROOF_BACKFILL_SQL))
    for name, statement in FUNCTION_SQL.items():
        op.execute(sa.text(statement))
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION public."{name}"() FROM PUBLIC'))
    op.execute(sa.text(BACKFILL_SQL))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
