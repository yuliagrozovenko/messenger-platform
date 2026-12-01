"""Tenant-scoped MAX webhook routes, encrypted raw receipts and stable dedup."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import models as m
from . import connection_models  # noqa: F401 -- resolve the scoped connection FK


routes = sa.Table("max_webhook_routes", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("connection_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("provider_bot_id", sa.Text, nullable=False),
    sa.Column("secret_verifier", sa.String(64), nullable=False),
    sa.Column("secret_version", sa.Integer, nullable=False, server_default="1"),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("revoked_at", sa.DateTime(timezone=True)),
    sa.Column("admission_minute", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("admission_count", sa.Integer, nullable=False, server_default="0"), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "connection_id", "id", name="uq_max_route_connection_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
        ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"]),
    sa.CheckConstraint("generation > 0 AND secret_version > 0 AND synthetic", name="ck_max_route_provenance"),
    sa.CheckConstraint("admission_minute >= 0 AND admission_count >= 0", name="ck_max_route_admission"))
sa.Index("ix_max_route_connection", routes.c.tenant_id, routes.c.account_id, routes.c.connection_id)

raw_receipts = sa.Table("max_raw_receipts", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("connection_id", UUID(as_uuid=True), nullable=False),
    sa.Column("route_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("auth_secret_version", sa.Integer, nullable=False),
    sa.Column("raw_sha256", sa.String(64), nullable=False),
    sa.Column("content_encoding", sa.Text, nullable=False, server_default="legacy"),
    sa.Column("raw_ciphertext", sa.Text, nullable=False),
    sa.Column("raw_size", sa.Integer, nullable=False),
    sa.Column("provider_event_id", sa.Text),
    sa.Column("semantic_hash", sa.String(64)),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("error_code", sa.Text),
    sa.Column("message_id", UUID(as_uuid=True)),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column("processed_at", sa.DateTime(timezone=True)), m.created(),
    sa.UniqueConstraint("tenant_id", "account_id", "id", name="uq_max_raw_receipt_scope"),
    sa.UniqueConstraint("tenant_id", "route_id", "raw_sha256", "content_encoding", name="uq_max_raw_delivery"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id", "route_id"],
        ["max_webhook_routes.tenant_id", "max_webhook_routes.account_id",
         "max_webhook_routes.connection_id", "max_webhook_routes.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"],
        ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.CheckConstraint("generation > 0 AND auth_secret_version > 0 AND synthetic", name="ck_max_raw_provenance"),
    sa.CheckConstraint("raw_size BETWEEN 0 AND 65536 AND length(raw_ciphertext) <= 131072", name="ck_max_raw_size"),
    sa.CheckConstraint("content_encoding IN ('identity','unsupported','legacy')", name="ck_max_raw_encoding"),
    sa.CheckConstraint("state IN ('received','processed','duplicate','quarantined')", name="ck_max_raw_state"))
sa.Index("ix_max_raw_state", raw_receipts.c.tenant_id, raw_receipts.c.state, raw_receipts.c.created_at)

incoming_events = sa.Table("max_incoming_events", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_bot_id", sa.Text, nullable=False),
    sa.Column("provider_event_id", sa.Text, nullable=False),
    sa.Column("semantic_hash", sa.String(64), nullable=False),
    sa.Column("first_receipt_id", UUID(as_uuid=True), nullable=False),
    sa.Column("message_id", UUID(as_uuid=True)),
    sa.Column("event_id", UUID(as_uuid=True)),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()), m.created(),
    # Generation is deliberately absent: reconnect must not replay a message.
    sa.UniqueConstraint("tenant_id", "account_id", "provider_bot_id", "provider_event_id",
        name="uq_max_incoming_identity"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "first_receipt_id"],
        ["max_raw_receipts.tenant_id", "max_raw_receipts.account_id", "max_raw_receipts.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "message_id"],
        ["messages.tenant_id", "messages.account_id", "messages.id"]),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "event_id"],
        ["event_log.tenant_id", "event_log.account_id", "event_log.id"]),
    sa.CheckConstraint("synthetic AND state IN ('processed','duplicate','quarantined')", name="ck_max_incoming_state"))
