"""Scoped durable refresh hints and expiring original-actor UI leases.

The fixed128 capacity charge is a versioned metadata budget unit, not physical
PostgreSQL bytes or the existing retained private-content UTF-8 meter.
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import models as m
from . import conversation_models as cm  # noqa: F401 -- resolve exact conversation FKs

MAINTENANCE_ROLE = "messenger_inbox_realtime_maintenance"
POLICY_VERSION = 1
EVENT_BYTES = 128
ACCOUNT_EVENT_LIMIT = 100000
TENANT_EVENT_LIMIT = 1000000
TENANT_BYTE_LIMIT = 134217728
STREAM_LIMIT = 10000
CONNECTION_LIMIT = 1000
PRESENCE_LIMIT = 1000
ACTIVE_SESSION_LIMIT = 2
ACTIVE_MEMBER_LIMIT = 6
ACTIVE_TENANT_LIMIT = 200
ACTIVE_PROCESS_LIMIT = 1000
RELOAD_BITS = {"list": 1, "thread": 2, "notes": 4, "catalog": 8,
    "mentions": 16, "attention": 32, "presence": 64}


def _account():
    return sa.Column("account_id", UUID(as_uuid=True), nullable=False)


def _synthetic():
    return sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true())


def _updated():
    return sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _actor_fk(name):
    return sa.ForeignKeyConstraint(["tenant_id", "membership_id", "user_id"],
        ["memberships.tenant_id", "memberships.id", "memberships.user_id"], name=name)


def _account_fk(name):
    return sa.ForeignKeyConstraint(["tenant_id", "account_id"],
        ["messenger_accounts.tenant_id", "messenger_accounts.id"], name=name)


streams = sa.Table("inbox_refresh_streams", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("membership_id", UUID(as_uuid=True)), sa.Column("user_id", UUID(as_uuid=True)),
    sa.Column("membership_generation", sa.BigInteger),
    sa.Column("next_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("retained_floor", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("event_rows", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("retained_bytes", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("is_counted", sa.Boolean, nullable=False, server_default=sa.false()),
    _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_inbox_refresh_stream_scope"),
    sa.UniqueConstraint("tenant_id", "account_id", "id", "membership_id", "user_id", "membership_generation",
        name="uq_inbox_refresh_stream_actor"),
    _account_fk("fk_inbox_refresh_stream_account"), _actor_fk("fk_inbox_refresh_stream_actor"),
    sa.CheckConstraint("(kind='shared' AND membership_id IS NULL AND user_id IS NULL AND membership_generation IS NULL) "
        "OR (kind='personal' AND membership_id IS NOT NULL AND user_id IS NOT NULL "
        "AND membership_generation IS NOT NULL AND membership_generation>0)",
        name="ck_inbox_refresh_stream_kind"),
    sa.CheckConstraint("next_sequence>=0 AND retained_floor>=0 AND retained_floor<=next_sequence "
        "AND event_rows BETWEEN 0 AND 100000 AND event_rows=next_sequence-retained_floor "
        "AND retained_bytes=event_rows*128 AND isfinite(created_at) AND isfinite(updated_at)",
        name="ck_inbox_refresh_stream_bounds"))
sa.Index("uq_inbox_refresh_shared", streams.c.tenant_id, streams.c.account_id, unique=True,
    postgresql_where=sa.text("kind='shared'"))
sa.Index("uq_inbox_refresh_personal", streams.c.tenant_id, streams.c.account_id,
    streams.c.membership_id, streams.c.membership_generation, unique=True,
    postgresql_where=sa.text("kind='personal'"))

events = sa.Table("inbox_refresh_events", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("stream_id", UUID(as_uuid=True), nullable=False),
    sa.Column("sequence", sa.BigInteger, nullable=False),
    sa.Column("reload_mask", sa.SmallInteger, nullable=False),
    sa.Column("metadata_bytes", sa.SmallInteger, nullable=False, server_default="128"),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    _synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "stream_id", "sequence", name="uq_inbox_refresh_event_sequence"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "stream_id"],
        ["inbox_refresh_streams.tenant_id", "inbox_refresh_streams.account_id", "inbox_refresh_streams.id"],
        name="fk_inbox_refresh_event_stream"),
    sa.CheckConstraint("sequence>0 AND reload_mask BETWEEN 1 AND 127 AND metadata_bytes=128 "
        "AND isfinite(occurred_at) AND isfinite(created_at)", name="ck_inbox_refresh_event_metadata"))
sa.Index("ix_inbox_refresh_expiry", events.c.tenant_id, events.c.occurred_at, events.c.id)
sa.Index("ix_inbox_refresh_account_expiry", events.c.tenant_id, events.c.account_id,
    events.c.occurred_at, events.c.id)

budgets = sa.Table("inbox_realtime_budgets", m.metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    *(sa.Column(counter, sa.BigInteger, nullable=False, server_default="0") for counter in
        ("event_rows", "retained_bytes", "stream_rows", "connection_rows", "presence_rows")),
    sa.Column("policy_version", sa.Integer, nullable=False, server_default="1"), _updated(),
    sa.Column("policy_sequence", sa.BigInteger, nullable=False, server_default="0"),
    sa.CheckConstraint("event_rows BETWEEN 0 AND 1000000 AND retained_bytes=event_rows*128 "
        "AND retained_bytes BETWEEN 0 AND 134217728 AND stream_rows BETWEEN 0 AND 10000 "
        "AND connection_rows BETWEEN 0 AND 1000 AND presence_rows BETWEEN 0 AND 1000 "
        "AND policy_version=1 AND policy_sequence>=0 AND isfinite(updated_at)", name="ck_inbox_realtime_budget_bounds"))

connections = sa.Table("inbox_stream_connections", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("membership_generation", sa.BigInteger, nullable=False),
    sa.Column("session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("mfa_generation", sa.BigInteger, nullable=False),
    sa.Column("recovery_generation", sa.BigInteger, nullable=False),
    sa.Column("shared_stream_id", UUID(as_uuid=True), nullable=False),
    sa.Column("personal_stream_id", UUID(as_uuid=True), nullable=False),
    sa.Column("process_key", sa.String(64), nullable=False),
    sa.Column("version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hard_expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("closed_at", sa.DateTime(timezone=True)), _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", "membership_id", "user_id", "membership_generation", "session_id",
        name="uq_inbox_stream_connection_actor"),
    _account_fk("fk_inbox_stream_connection_account"), _actor_fk("fk_inbox_stream_connection_actor"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "shared_stream_id"],
        ["inbox_refresh_streams.tenant_id", "inbox_refresh_streams.account_id", "inbox_refresh_streams.id"],
        name="fk_inbox_stream_connection_shared"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "personal_stream_id", "membership_id", "user_id", "membership_generation"],
        ["inbox_refresh_streams.tenant_id", "inbox_refresh_streams.account_id", "inbox_refresh_streams.id",
         "inbox_refresh_streams.membership_id", "inbox_refresh_streams.user_id", "inbox_refresh_streams.membership_generation"],
        name="fk_inbox_stream_connection_personal"),
    sa.CheckConstraint("membership_generation>0 AND mfa_generation>=0 AND recovery_generation>=0 AND version>0 "
        "AND length(process_key) BETWEEN 1 AND 64 AND process_key ~ '^[!-~]+$'", name="ck_inbox_stream_connection_actor"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(updated_at) AND isfinite(expires_at) AND isfinite(hard_expires_at) "
        "AND updated_at>=created_at AND (closed_at IS NOT NULL OR expires_at>updated_at) "
        "AND expires_at<=updated_at+interval '30 seconds' "
        "AND expires_at<=hard_expires_at AND hard_expires_at>created_at AND hard_expires_at<=created_at+interval '5 minutes' "
        "AND (closed_at IS NULL OR (isfinite(closed_at) AND closed_at>=created_at))", name="ck_inbox_stream_connection_lifetime"))
sa.Index("ix_inbox_stream_connection_active", connections.c.tenant_id, connections.c.membership_id,
    connections.c.membership_generation, connections.c.expires_at, postgresql_where=sa.text("closed_at IS NULL"))
sa.Index("ix_inbox_stream_connection_session", connections.c.tenant_id, connections.c.session_id,
    connections.c.expires_at, postgresql_where=sa.text("closed_at IS NULL"))
sa.Index("ix_inbox_stream_connection_expiry", connections.c.tenant_id, connections.c.expires_at, connections.c.id)

presence = sa.Table("inbox_presence", m.metadata, m.uid(), m.tenant(), _account(),
    sa.Column("connection_id", UUID(as_uuid=True), nullable=False),
    sa.Column("conversation_id", UUID(as_uuid=True), nullable=False),
    sa.Column("membership_id", UUID(as_uuid=True), nullable=False),
    sa.Column("user_id", UUID(as_uuid=True), nullable=False),
    sa.Column("membership_generation", sa.BigInteger, nullable=False),
    sa.Column("session_id", UUID(as_uuid=True), nullable=False),
    sa.Column("viewing", sa.Boolean, nullable=False), sa.Column("typing", sa.Text, nullable=False),
    sa.Column("heartbeat_sequence", sa.BigInteger, nullable=False),
    sa.Column("view_expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("typing_expires_at", sa.DateTime(timezone=True)), _synthetic(), m.created(), _updated(),
    sa.UniqueConstraint("tenant_id", "account_id", "connection_id", name="uq_inbox_presence_connection"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id", "membership_id", "user_id", "membership_generation", "session_id"],
        ["inbox_stream_connections.tenant_id", "inbox_stream_connections.account_id", "inbox_stream_connections.id",
         "inbox_stream_connections.membership_id", "inbox_stream_connections.user_id",
         "inbox_stream_connections.membership_generation", "inbox_stream_connections.session_id"],
        name="fk_inbox_presence_connection"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "conversation_id"],
        ["conversations.tenant_id", "conversations.account_id", "conversations.id"], name="fk_inbox_presence_conversation"),
    _actor_fk("fk_inbox_presence_actor"),
    sa.CheckConstraint("membership_generation>0 AND heartbeat_sequence>0 AND typing IN ('none','reply','note') "
        "AND (typing='none' OR viewing) AND ((typing='none' AND typing_expires_at IS NULL) OR "
        "(typing IN ('reply','note') AND typing_expires_at IS NOT NULL AND isfinite(typing_expires_at) "
        "AND typing_expires_at>updated_at AND typing_expires_at<=updated_at+interval '8 seconds'))", name="ck_inbox_presence_state"),
    sa.CheckConstraint("isfinite(created_at) AND isfinite(updated_at) AND updated_at>=created_at "
        "AND isfinite(view_expires_at) AND view_expires_at>=updated_at "
        "AND view_expires_at<=updated_at+interval '30 seconds'", name="ck_inbox_presence_lifetime"))
sa.Index("ix_inbox_presence_thread", presence.c.tenant_id, presence.c.account_id,
    presence.c.conversation_id, presence.c.view_expires_at, presence.c.id)
sa.Index("ix_inbox_presence_expiry", presence.c.tenant_id, presence.c.view_expires_at, presence.c.id)

TENANT_TABLES = (streams, events, budgets, connections, presence)
GUARDED_TENANT_TABLES = {streams: ("inbox_refresh_stream_guard", "inbox_refresh_stream_counted_guard"),
    events: ("inbox_refresh_event_guard", "inbox_refresh_event_immutable"),
    budgets: ("inbox_realtime_budget_guard",), connections: ("inbox_stream_connection_guard",),
    presence: ("inbox_presence_guard",)}
IMMUTABLE_TENANT_TABLES = {events: "inbox_refresh_event_immutable"}
