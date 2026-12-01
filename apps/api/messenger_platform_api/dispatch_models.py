"""Tenant-scoped synthetic MAX ownership and durable destination pacing."""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import models as m
from . import connection_models  # noqa: F401 -- resolve scoped connection FKs


sa.Index("ix_max_result_projection_pending", m.attempts.c.tenant_id, m.attempts.c.account_id,
    m.attempts.c.created_at, m.attempts.c.id,
    postgresql_where=sa.text("result_evidence @> '{\"proof_version\": 1,\"projection_pending\": true}'::jsonb"))


owners = sa.Table("max_dispatch_owners", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False),
    sa.Column("connection_id", UUID(as_uuid=True), nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
    sa.Column("owner_id", UUID(as_uuid=True), nullable=False),
    sa.Column("lease_token", UUID(as_uuid=True), nullable=False),
    sa.Column("state", sa.Text, nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()), m.created(),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.UniqueConstraint("tenant_id", "account_id", name="uq_max_dispatch_owner_account"),
    sa.CheckConstraint("generation > 0 AND synthetic AND state IN ('active','uncertain')", name="ck_max_dispatch_owner"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id", "connection_id"],
        ["max_bot_connections.tenant_id", "max_bot_connections.account_id", "max_bot_connections.id"]))

rates = sa.Table("max_destination_rates", m.metadata,
    sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("workspaces.id"), primary_key=True),
    sa.Column("account_id", UUID(as_uuid=True), primary_key=True),
    sa.Column("destination_kind", sa.Text, primary_key=True),
    sa.Column("destination_id", sa.Text, primary_key=True),
    sa.Column("last_started_at", sa.DateTime(timezone=True)),
    sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.PrimaryKeyConstraint("tenant_id", "account_id", "destination_kind", "destination_id", name="uq_max_destination_rate_scope"),
    sa.CheckConstraint("synthetic AND destination_kind IN ('chat','user')", name="ck_max_destination_rate"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"]))

