"""Synthetic refunds, dispute evidence and immutable invoice financial holds.

Tenant projections never grant access to merchant truth. Static0021 guards may
verify a single exact fake outcome under a sealed trigger function; this is a
local synthetic contract, not a provider adapter for real financial evidence.
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from . import billing_models as bm, billing_payment_models as pm, models as m

REFUND_ACTIVE_STATES = frozenset({"created", "pending", "unknown"})
REFUND_TERMINAL_STATES = frozenset({"confirmed", "failed"})


def subscription():
    return sa.Column("subscription_id", UUID(as_uuid=True), nullable=False)


def payment():
    return sa.Column("payment_attempt_id", UUID(as_uuid=True), nullable=False)


def invoice():
    return sa.Column("invoice_id", UUID(as_uuid=True), nullable=False)


def money(prefix):
    return (
        sa.Column("amount_minor", sa.BigInteger, nullable=False),
        sa.Column("currency", sa.Text, nullable=False),
        sa.CheckConstraint("amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')",
            name=f"ck_{prefix}_money"),
    )


def invoice_scope(prefix):
    return sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "invoice_id"],
        ["billing_invoices.tenant_id", "billing_invoices.subscription_id", "billing_invoices.id"],
        name=f"fk_{prefix}_invoice")


def payment_scope(prefix):
    return sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "payment_attempt_id"],
        ["billing_payment_attempts.tenant_id", "billing_payment_attempts.subscription_id", "billing_payment_attempts.id"],
        name=f"fk_{prefix}_payment")


refund_attempts = sa.Table("billing_refund_attempts", m.metadata, m.uid(), m.tenant(),
    subscription(), payment(), invoice(), pm.merchant(),
    sa.Column("provider_key", sa.String(128), nullable=False),
    sa.Column("provider_refund_id", UUID(as_uuid=True)),
    sa.Column("state", sa.Text, nullable=False, server_default="created"),
    sa.Column("error_code", sa.Text), *money("billing_refund_attempt"),
    sa.Column("actor_user_id", UUID(as_uuid=True)),
    sa.Column("actor_membership_id", UUID(as_uuid=True)),
    sa.Column("actor_session_id", UUID(as_uuid=True)), bm.synthetic(), m.created(),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_refund_attempt_tenant_id"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "payment_attempt_id", "invoice_id", "id",
        name="uq_billing_refund_attempt_evidence_scope"),
    sa.UniqueConstraint("merchant_id", "provider_key", name="uq_billing_refund_attempt_provider_key"),
    invoice_scope("billing_refund_attempt"), payment_scope("billing_refund_attempt"),
    sa.CheckConstraint("length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND "
        "state IN ('created','pending','unknown','confirmed','failed') AND "
        "(error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND isfinite(updated_at)",
        name="ck_billing_refund_attempt_state"),
    sa.CheckConstraint("synthetic", name="ck_billing_refund_attempt_synthetic"))
sa.Index("ix_billing_refund_attempt_pending", refund_attempts.c.tenant_id,
    refund_attempts.c.state, refund_attempts.c.updated_at)

refund_facts = sa.Table("billing_refund_facts", m.metadata, m.uid(), m.tenant(),
    subscription(), payment(), invoice(), pm.merchant(),
    sa.Column("refund_attempt_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_refund_id", UUID(as_uuid=True), nullable=False),
    *money("billing_refund_fact"),
    sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_refund_fact_tenant_id"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "invoice_id", "id", name="uq_billing_refund_fact_invoice_scope"),
    sa.UniqueConstraint("tenant_id", "refund_attempt_id", name="uq_billing_refund_fact_attempt"),
    sa.UniqueConstraint("merchant_id", "provider_refund_id", name="uq_billing_refund_fact_provider_refund"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "payment_attempt_id", "invoice_id", "refund_attempt_id"],
        ["billing_refund_attempts.tenant_id", "billing_refund_attempts.subscription_id",
         "billing_refund_attempts.payment_attempt_id", "billing_refund_attempts.invoice_id", "billing_refund_attempts.id"],
        name="fk_billing_refund_fact_attempt"),
    sa.CheckConstraint("isfinite(refunded_at)", name="ck_billing_refund_fact_time"),
    sa.CheckConstraint("synthetic", name="ck_billing_refund_fact_synthetic"))

dispute_facts = sa.Table("billing_dispute_facts", m.metadata, m.uid(), m.tenant(),
    subscription(), payment(), invoice(), pm.merchant(),
    sa.Column("provider_dispute_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("revision", sa.Integer, nullable=False), sa.Column("status", sa.Text, nullable=False),
    *money("billing_dispute_fact"),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_dispute_fact_tenant_id"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "invoice_id", "id", name="uq_billing_dispute_fact_invoice_scope"),
    sa.UniqueConstraint("merchant_id", "provider_dispute_id", "revision", name="uq_billing_dispute_fact_revision"),
    invoice_scope("billing_dispute_fact"), payment_scope("billing_dispute_fact"),
    sa.CheckConstraint("((revision=1 AND status='opened') OR (revision=2 AND status IN ('won','lost'))) "
        "AND isfinite(occurred_at)", name="ck_billing_dispute_fact_status"),
    sa.CheckConstraint("synthetic", name="ck_billing_dispute_fact_synthetic"))

financial_blocks = sa.Table("billing_financial_blocks", m.metadata, m.uid(), m.tenant(),
    subscription(), invoice(), sa.Column("kind", sa.Text, nullable=False),
    sa.Column("refund_fact_id", UUID(as_uuid=True)), sa.Column("dispute_fact_id", UUID(as_uuid=True)),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "invoice_id", "kind", name="uq_billing_financial_block_invoice_kind"),
    invoice_scope("billing_financial_block"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "invoice_id", "refund_fact_id"],
        ["billing_refund_facts.tenant_id", "billing_refund_facts.subscription_id", "billing_refund_facts.invoice_id",
         "billing_refund_facts.id"], name="fk_billing_financial_block_refund"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "invoice_id", "dispute_fact_id"],
        ["billing_dispute_facts.tenant_id", "billing_dispute_facts.subscription_id", "billing_dispute_facts.invoice_id",
         "billing_dispute_facts.id"], name="fk_billing_financial_block_dispute"),
    sa.CheckConstraint("((kind='full_refund' AND refund_fact_id IS NOT NULL AND dispute_fact_id IS NULL) OR "
        "(kind='dispute' AND dispute_fact_id IS NOT NULL AND refund_fact_id IS NULL)) AND isfinite(occurred_at)",
        name="ck_billing_financial_block_evidence"),
    sa.CheckConstraint("synthetic", name="ck_billing_financial_block_synthetic"))
sa.Index("ix_billing_financial_block_invoice", financial_blocks.c.tenant_id, financial_blocks.c.invoice_id)

fake_refunds = sa.Table("billing_fake_refunds", m.metadata, m.uid(), pm.merchant(),
    sa.Column("payment_object_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_key", sa.String(128), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False), *money("billing_fake_refund"),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("confirmed_at", sa.DateTime(timezone=True)), bm.synthetic(), m.created(),
    sa.UniqueConstraint("merchant_id", "id", name="uq_billing_fake_refund_merchant_id"),
    sa.UniqueConstraint("merchant_id", "provider_key", name="uq_billing_fake_refund_provider_key"),
    sa.ForeignKeyConstraint(["merchant_id", "payment_object_id"],
        ["billing_fake_objects.merchant_id", "billing_fake_objects.id"], name="fk_billing_fake_refund_payment"),
    sa.CheckConstraint("length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND "
        "request_hash ~ '^[0-9a-f]{64}$'", name="ck_billing_fake_refund_request"),
    sa.CheckConstraint("(state='pending' AND confirmed_at IS NULL) OR "
        "(state IN ('succeeded','failed') AND confirmed_at IS NOT NULL AND isfinite(confirmed_at))",
        name="ck_billing_fake_refund_state"),
    sa.CheckConstraint("synthetic", name="ck_billing_fake_refund_synthetic"))
sa.Index("ix_billing_fake_refund_payment", fake_refunds.c.merchant_id, fake_refunds.c.payment_object_id)

fake_disputes = sa.Table("billing_fake_disputes", m.metadata, m.uid(), pm.merchant(),
    sa.Column("payment_object_id", UUID(as_uuid=True), nullable=False),
    sa.Column("status", sa.Text, nullable=False), sa.Column("revision", sa.Integer, nullable=False),
    *money("billing_fake_dispute"),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("merchant_id", "id", name="uq_billing_fake_dispute_merchant_id"),
    sa.UniqueConstraint("merchant_id", "payment_object_id", name="uq_billing_fake_dispute_payment"),
    sa.ForeignKeyConstraint(["merchant_id", "payment_object_id"],
        ["billing_fake_objects.merchant_id", "billing_fake_objects.id"], name="fk_billing_fake_dispute_payment"),
    sa.CheckConstraint("((revision=1 AND status='opened') OR (revision=2 AND status IN ('won','lost'))) "
        "AND isfinite(occurred_at)", name="ck_billing_fake_dispute_status"),
    sa.CheckConstraint("synthetic", name="ck_billing_fake_dispute_synthetic"))

TENANT_TABLES = (refund_attempts, refund_facts, dispute_facts, financial_blocks)
MERCHANT_TABLES = (fake_refunds, fake_disputes)
IMMUTABLE_TENANT_TABLES = {
    refund_attempts: "billing_refund_attempt_immutable",
    refund_facts: "billing_refund_fact_immutable",
    dispute_facts: "billing_dispute_fact_immutable",
    financial_blocks: "billing_financial_block_immutable",
}
IMMUTABLE_MERCHANT_TABLES = {
    fake_refunds: "billing_fake_refund_immutable",
    fake_disputes: "billing_fake_dispute_immutable",
}
