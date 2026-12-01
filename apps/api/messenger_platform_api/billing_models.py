"""Synthetic billing catalog, period ledgers and scoped resource allocations.

Catalog versions and monetary prices are append-only. They are local demo data,
not an offer, a fiscal invoice, or evidence that an existing workspace has paid.
"""
from uuid import UUID as PyUUID

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from . import models as m

BASIC_PLAN_ID = PyUUID("00000000-0000-4000-8000-000000000101")
TEAM_PLAN_ID = PyUUID("00000000-0000-4000-8000-000000000102")
LEGACY_PLAN_ID = PyUUID("00000000-0000-4000-8000-000000000100")
MAX_RESOURCE_CAP = 1000
COUNTED_SEAT_ROLES = frozenset({"owner", "admin", "supervisor", "operator"})


def synthetic():
    return sa.Column("synthetic", sa.Boolean, nullable=False, server_default=sa.true())


plans = sa.Table("billing_plan_versions", m.metadata, m.uid(),
    sa.Column("code", sa.Text, nullable=False), sa.Column("version", sa.Integer, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("included_account_slots", sa.Integer, nullable=False),
    sa.Column("included_operator_seats", sa.Integer, nullable=False),
    sa.Column("send_limit", sa.BigInteger, nullable=False),
    sa.Column("storage_bytes_limit", sa.BigInteger, nullable=False),
    sa.Column("trial_days", sa.SmallInteger, nullable=False),
    sa.Column("period_days", sa.SmallInteger, nullable=False),
    sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("effective_until", sa.DateTime(timezone=True)), synthetic(), m.created(),
    sa.UniqueConstraint("code", "version", name="uq_billing_plan_version"),
    sa.CheckConstraint("length(code) BETWEEN 1 AND 64 AND version > 0 AND length(name) BETWEEN 1 AND 128",
        name="ck_billing_plan_identity"),
    sa.CheckConstraint("included_account_slots BETWEEN 1 AND 1000 AND included_operator_seats BETWEEN 1 AND 1000 "
        "AND send_limit >= 0 AND storage_bytes_limit >= 0 AND trial_days BETWEEN 0 AND 30 "
        "AND period_days BETWEEN 1 AND 366", name="ck_billing_plan_limits"),
    sa.CheckConstraint("isfinite(effective_from) AND (effective_until IS NULL OR "
        "(isfinite(effective_until) AND effective_until > effective_from))", name="ck_billing_plan_dates"),
    sa.CheckConstraint("synthetic", name="ck_billing_plan_synthetic"))

prices = sa.Table("billing_prices", m.metadata, m.uid(),
    sa.Column("plan_version_id", UUID(as_uuid=True), sa.ForeignKey("billing_plan_versions.id"), nullable=False),
    sa.Column("currency", sa.Text, nullable=False), sa.Column("precision", sa.SmallInteger, nullable=False),
    sa.Column("base_amount_minor", sa.BigInteger, nullable=False),
    sa.Column("extra_slot_amount_minor", sa.BigInteger, nullable=False),
    sa.Column("extra_seat_amount_minor", sa.BigInteger, nullable=False),
    sa.Column("effective_from", sa.DateTime(timezone=True), nullable=False),
    sa.Column("effective_until", sa.DateTime(timezone=True)), synthetic(), m.created(),
    sa.UniqueConstraint("plan_version_id", "currency", "effective_from", name="uq_billing_price_version"),
    sa.CheckConstraint("currency IN ('RUB','USD') AND precision=2", name="ck_billing_price_currency"),
    sa.CheckConstraint("base_amount_minor BETWEEN 0 AND 1000000000000 "
        "AND extra_slot_amount_minor BETWEEN 0 AND 1000000000000 "
        "AND extra_seat_amount_minor BETWEEN 0 AND 1000000000000", name="ck_billing_price_amounts"),
    sa.CheckConstraint("isfinite(effective_from) AND (effective_until IS NULL OR "
        "(isfinite(effective_until) AND effective_until > effective_from))", name="ck_billing_price_dates"),
    sa.CheckConstraint("synthetic", name="ck_billing_price_synthetic"))

subscriptions = sa.Table("billing_subscriptions", m.metadata, m.uid(), m.tenant(),
    sa.Column("plan_version_id", UUID(as_uuid=True), sa.ForeignKey("billing_plan_versions.id"), nullable=False),
    sa.Column("current_period_id", UUID(as_uuid=True), nullable=False),
    sa.Column("current_intent_id", UUID(as_uuid=True)),
    sa.Column("billing_mode", sa.Text, nullable=False), sa.Column("state", sa.Text, nullable=False),
    sa.Column("currency", sa.Text),
    sa.Column("control_version", sa.BigInteger, nullable=False, server_default="1"),
    sa.Column("account_slot_limit", sa.Integer, nullable=False),
    sa.Column("operator_seat_limit", sa.Integer, nullable=False),
    sa.Column("storage_bytes_limit", sa.BigInteger, nullable=False),
    sa.Column("cancel_at_period_end", sa.Boolean, nullable=False, server_default=sa.false()),
    sa.Column("grace_ends_at", sa.DateTime(timezone=True)),
    sa.Column("scheduled_plan_version_id", UUID(as_uuid=True), sa.ForeignKey("billing_plan_versions.id")),
    sa.Column("scheduled_account_slot_limit", sa.Integer), sa.Column("scheduled_operator_seat_limit", sa.Integer),
    sa.Column("scheduled_currency", sa.Text), synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", name="uq_billing_subscription_tenant"),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_subscription_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "id", "current_period_id"],
        ["billing_periods.tenant_id", "billing_periods.subscription_id", "billing_periods.id"],
        name="fk_billing_subscription_current_period", deferrable=True, initially="DEFERRED", use_alter=True),
    sa.ForeignKeyConstraint(["tenant_id", "id", "current_intent_id"],
        ["billing_payment_attempts.tenant_id", "billing_payment_attempts.subscription_id", "billing_payment_attempts.id"],
        name="fk_billing_subscription_current_intent", deferrable=True, initially="DEFERRED", use_alter=True),
    sa.CheckConstraint("billing_mode IN ('fake','legacy_synthetic') AND "
        "state IN ('trialing','active','past_due','grace_period','suspended','canceled')",
        name="ck_billing_subscription_state"),
    sa.CheckConstraint("control_version > 0 AND account_slot_limit BETWEEN 1 AND 1000 "
        "AND operator_seat_limit BETWEEN 1 AND 1000 AND storage_bytes_limit >= 0",
        name="ck_billing_subscription_limits"),
    sa.CheckConstraint("(currency IS NULL OR currency IN ('RUB','USD')) "
        "AND (grace_ends_at IS NULL OR isfinite(grace_ends_at))", name="ck_billing_subscription_currency_dates"),
    sa.CheckConstraint("(scheduled_plan_version_id IS NULL AND scheduled_account_slot_limit IS NULL "
        "AND scheduled_operator_seat_limit IS NULL AND scheduled_currency IS NULL) OR "
        "(scheduled_plan_version_id IS NOT NULL AND scheduled_account_slot_limit IS NOT NULL "
        "AND scheduled_operator_seat_limit IS NOT NULL AND scheduled_currency IS NOT NULL "
        "AND scheduled_account_slot_limit BETWEEN 1 AND 1000 "
        "AND scheduled_operator_seat_limit BETWEEN 1 AND 1000 AND scheduled_currency IN ('RUB','USD'))",
        name="ck_billing_subscription_schedule"),
    sa.CheckConstraint("synthetic", name="ck_billing_subscription_synthetic"))

periods = sa.Table("billing_periods", m.metadata, m.uid(), m.tenant(),
    sa.Column("subscription_id", UUID(as_uuid=True), nullable=False), sa.Column("kind", sa.Text, nullable=False),
    sa.Column("begins_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("send_limit", sa.BigInteger, nullable=False),
    sa.Column("reserved", sa.BigInteger, nullable=False, server_default="0"),
    sa.Column("committed", sa.BigInteger, nullable=False, server_default="0"), synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_period_scope"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "id", name="uq_billing_period_subscription_scope"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id"], ["billing_subscriptions.tenant_id", "billing_subscriptions.id"],
        name="fk_billing_period_subscription"),
    sa.CheckConstraint("kind IN ('legacy_synthetic','trial','subscription')", name="ck_billing_period_kind"),
    sa.CheckConstraint("isfinite(begins_at) AND isfinite(ends_at) AND ends_at > begins_at "
        "AND ends_at <= begins_at + interval '366 days'", name="ck_billing_period_dates"),
    sa.CheckConstraint("send_limit >= 0 AND reserved >= 0 AND committed >= 0", name="ck_billing_period_usage"),
    sa.CheckConstraint("synthetic", name="ck_billing_period_synthetic"))
sa.Index("ix_billing_period_subscription", periods.c.tenant_id, periods.c.subscription_id, periods.c.begins_at)


def allocation_state_constraints(prefix):
    return (
        sa.CheckConstraint("state IN ('reserved','allocated','released')", name=f"ck_{prefix}_state"),
        sa.CheckConstraint("(state='reserved' AND reserved_at IS NOT NULL AND isfinite(reserved_at) "
            "AND reservation_expires_at IS NOT NULL AND isfinite(reservation_expires_at) "
            "AND reservation_expires_at > reserved_at AND reservation_expires_at <= reserved_at + interval '30 days' "
            "AND allocated_at IS NULL AND released_at IS NULL) OR "
            "(state='allocated' AND reservation_expires_at IS NULL AND allocated_at IS NOT NULL "
            "AND isfinite(allocated_at) AND released_at IS NULL) OR "
            "(state='released' AND reservation_expires_at IS NULL AND released_at IS NOT NULL AND isfinite(released_at))",
            name=f"ck_{prefix}_dates"),
        sa.CheckConstraint("synthetic", name=f"ck_{prefix}_synthetic"),
    )


def allocation_dates():
    return (
        sa.Column("state", sa.Text, nullable=False), sa.Column("reserved_at", sa.DateTime(timezone=True)),
        sa.Column("reservation_expires_at", sa.DateTime(timezone=True)),
        sa.Column("allocated_at", sa.DateTime(timezone=True)), sa.Column("released_at", sa.DateTime(timezone=True)),
        synthetic(), m.created(),
    )


account_allocations = sa.Table("billing_account_allocations", m.metadata, m.uid(), m.tenant(),
    sa.Column("account_id", UUID(as_uuid=True), nullable=False), *allocation_dates(),
    sa.UniqueConstraint("tenant_id", "account_id", name="uq_billing_account_allocation"),
    sa.ForeignKeyConstraint(["tenant_id", "account_id"], ["messenger_accounts.tenant_id", "messenger_accounts.id"],
        name="fk_billing_account_allocation_account"), *allocation_state_constraints("billing_account_allocation"))
sa.Index("ix_billing_account_allocation_state", account_allocations.c.tenant_id, account_allocations.c.state,
    account_allocations.c.reservation_expires_at)

seat_allocations = sa.Table("billing_seat_allocations", m.metadata, m.uid(), m.tenant(),
    sa.Column("membership_id", UUID(as_uuid=True)), sa.Column("invitation_id", UUID(as_uuid=True)),
    *allocation_dates(),
    sa.ForeignKeyConstraint(["tenant_id", "membership_id"], ["memberships.tenant_id", "memberships.id"],
        name="fk_billing_seat_allocation_membership"),
    sa.ForeignKeyConstraint(["tenant_id", "invitation_id"], ["workspace_invitations.tenant_id", "workspace_invitations.id"],
        name="fk_billing_seat_allocation_invitation"),
    sa.CheckConstraint("(membership_id IS NOT NULL AND invitation_id IS NULL) OR "
        "(membership_id IS NULL AND invitation_id IS NOT NULL)", name="ck_billing_seat_allocation_target"),
    *allocation_state_constraints("billing_seat_allocation"))
sa.Index("uq_billing_seat_active_member", seat_allocations.c.tenant_id, seat_allocations.c.membership_id, unique=True,
    postgresql_where=sa.text("membership_id IS NOT NULL AND state <> 'released'"))
sa.Index("uq_billing_seat_active_invitation", seat_allocations.c.tenant_id, seat_allocations.c.invitation_id, unique=True,
    postgresql_where=sa.text("invitation_id IS NOT NULL AND state <> 'released'"))
sa.Index("ix_billing_seat_allocation_state", seat_allocations.c.tenant_id, seat_allocations.c.state,
    seat_allocations.c.reservation_expires_at)

changes = sa.Table("billing_changes", m.metadata, m.uid(), m.tenant(),
    sa.Column("subscription_id", UUID(as_uuid=True), nullable=False),
    sa.Column("control_version", sa.BigInteger, nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True)), sa.Column("actor_membership_id", UUID(as_uuid=True)),
    sa.Column("actor_session_id", UUID(as_uuid=True)), sa.Column("actor_key_id", UUID(as_uuid=True)),
    sa.Column("action", sa.Text, nullable=False), sa.Column("idempotency_key", sa.String(128), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False), sa.Column("response_snapshot", JSONB, nullable=False),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "action", "idempotency_key", name="uq_billing_change_idempotency"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id"], ["billing_subscriptions.tenant_id", "billing_subscriptions.id"],
        name="fk_billing_change_subscription"),
    sa.CheckConstraint("control_version > 0 AND length(action) BETWEEN 1 AND 96 "
        "AND length(idempotency_key) BETWEEN 1 AND 128 AND request_hash ~ '^[0-9a-f]{64}$'", name="ck_billing_change_request"),
    sa.CheckConstraint("jsonb_typeof(response_snapshot)='object' AND pg_column_size(response_snapshot) <= 65536",
        name="ck_billing_change_response"), sa.CheckConstraint("synthetic", name="ck_billing_change_synthetic"))

TENANT_TABLES = (subscriptions, periods, account_allocations, seat_allocations, changes)
