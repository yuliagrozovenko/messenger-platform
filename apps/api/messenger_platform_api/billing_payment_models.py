"""Synthetic immutable invoice evidence and independently scoped fake payments.

Provider/ingress tables use merchant context and separate database roles. They
are not customer financial projections and never infer a real paid entitlement.
"""
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from . import billing_models as bm, models as m

FAKE_ROLE = "messenger_billing_fake"
INGRESS_ROLE = "messenger_billing_ingress"
MERCHANT_CONTEXT = "app.billing_merchant_id"
MAX_AMOUNT_MINOR = 10**12
MAX_RAW_BYTES = 65536
FINANCIAL_EVENT_TYPES = (
    "payment.succeeded", "payment.failed", "refund.succeeded", "refund.failed",
    "dispute.opened", "dispute.won", "dispute.lost",
)


def merchant():
    return sa.Column("merchant_id", UUID(as_uuid=True), sa.ForeignKey("billing_merchants.id"), nullable=False)


merchants = sa.Table("billing_merchants", m.metadata, m.uid(),
    sa.Column("provider", sa.Text, nullable=False, server_default="fake"),
    sa.Column("code", sa.Text, nullable=False, unique=True),
    sa.Column("key_version", sa.Integer, nullable=False),
    sa.Column("secret_ciphertext", sa.Text, nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True)), bm.synthetic(), m.created(),
    sa.CheckConstraint("provider='fake' AND length(code) BETWEEN 1 AND 96 AND key_version > 0 "
        "AND length(secret_ciphertext) BETWEEN 1 AND 4096 AND "
        "(revoked_at IS NULL OR isfinite(revoked_at))", name="ck_billing_merchant_identity"),
    sa.CheckConstraint("synthetic", name="ck_billing_merchant_synthetic"))

invoices = sa.Table("billing_invoices", m.metadata, m.uid(), m.tenant(),
    sa.Column("subscription_id", UUID(as_uuid=True), nullable=False),
    sa.Column("predecessor_period_id", UUID(as_uuid=True), nullable=False),
    sa.Column("target_period_id", UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("plan_version_id", UUID(as_uuid=True), sa.ForeignKey("billing_plan_versions.id"), nullable=False),
    sa.Column("price_version_id", UUID(as_uuid=True), sa.ForeignKey("billing_prices.id"), nullable=False),
    sa.Column("currency", sa.Text, nullable=False), sa.Column("precision", sa.SmallInteger, nullable=False),
    sa.Column("amount_minor", sa.BigInteger, nullable=False),
    sa.Column("account_slot_limit", sa.Integer, nullable=False),
    sa.Column("operator_seat_limit", sa.Integer, nullable=False),
    sa.Column("send_limit", sa.BigInteger, nullable=False),
    sa.Column("storage_bytes_limit", sa.BigInteger, nullable=False),
    sa.Column("price_snapshot", JSONB, nullable=False),
    sa.Column("target_begins_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("target_ends_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("actor_user_id", UUID(as_uuid=True)), sa.Column("actor_membership_id", UUID(as_uuid=True)),
    sa.Column("actor_session_id", UUID(as_uuid=True)), bm.synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_invoice_tenant_id"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "id", name="uq_billing_invoice_subscription_scope"),
    sa.UniqueConstraint("target_period_id", name="uq_billing_invoice_target_period"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id"],
        ["billing_subscriptions.tenant_id", "billing_subscriptions.id"], name="fk_billing_invoice_subscription"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "predecessor_period_id"],
        ["billing_periods.tenant_id", "billing_periods.subscription_id", "billing_periods.id"],
        name="fk_billing_invoice_predecessor_period"),
    sa.CheckConstraint("kind IN ('purchase','renewal') AND currency IN ('RUB','USD') AND precision=2 "
        "AND amount_minor BETWEEN 0 AND 1000000000000", name="ck_billing_invoice_money"),
    sa.CheckConstraint("account_slot_limit BETWEEN 1 AND 1000 AND operator_seat_limit BETWEEN 1 AND 1000 "
        "AND send_limit BETWEEN 0 AND 2147483647 AND storage_bytes_limit >= 0", name="ck_billing_invoice_limits"),
    sa.CheckConstraint("isfinite(target_begins_at) AND isfinite(target_ends_at) AND "
        "target_ends_at > target_begins_at AND target_ends_at <= target_begins_at + interval '366 days' "
        "AND isfinite(expires_at) AND expires_at > created_at AND expires_at <= created_at + interval '30 days'",
        name="ck_billing_invoice_dates"),
    sa.CheckConstraint("jsonb_typeof(price_snapshot)='object' AND pg_column_size(price_snapshot) <= 65536",
        name="ck_billing_invoice_price_snapshot"),
    sa.CheckConstraint("synthetic", name="ck_billing_invoice_synthetic"))

attempts = sa.Table("billing_payment_attempts", m.metadata, m.uid(), m.tenant(),
    sa.Column("subscription_id", UUID(as_uuid=True), nullable=False),
    sa.Column("invoice_id", UUID(as_uuid=True), nullable=False), merchant(),
    sa.Column("provider_key", sa.String(128), nullable=False),
    sa.Column("provider_object_id", UUID(as_uuid=True)),
    sa.Column("state", sa.Text, nullable=False, server_default="created"),
    sa.Column("error_code", sa.Text), bm.synthetic(), m.created(),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.UniqueConstraint("tenant_id", "id", name="uq_billing_payment_attempt_tenant_id"),
    sa.UniqueConstraint("tenant_id", "subscription_id", "id", name="uq_billing_payment_attempt_subscription_scope"),
    sa.UniqueConstraint("merchant_id", "provider_key", name="uq_billing_payment_attempt_provider_key"),
    sa.ForeignKeyConstraint(["tenant_id", "subscription_id", "invoice_id"],
        ["billing_invoices.tenant_id", "billing_invoices.subscription_id", "billing_invoices.id"],
        name="fk_billing_payment_attempt_invoice"),
    sa.CheckConstraint("length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND "
        "state IN ('created','pending','unknown','applied','awaiting_period','awaiting_capacity','paid_unapplied','failed') "
        "AND (error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND isfinite(updated_at)",
        name="ck_billing_payment_attempt_state"),
    sa.CheckConstraint("synthetic", name="ck_billing_payment_attempt_synthetic"))
sa.Index("ix_billing_payment_attempt_pending", attempts.c.tenant_id, attempts.c.state, attempts.c.updated_at)

facts = sa.Table("billing_payment_facts", m.metadata, m.uid(), m.tenant(),
    sa.Column("attempt_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_object_id", UUID(as_uuid=True), nullable=False),
    sa.Column("kind", sa.Text, nullable=False, server_default="paid"),
    sa.Column("amount_minor", sa.BigInteger, nullable=False), sa.Column("currency", sa.Text, nullable=False),
    sa.Column("paid_at", sa.DateTime(timezone=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("tenant_id", "attempt_id", "kind", name="uq_billing_payment_fact_attempt_kind"),
    sa.ForeignKeyConstraint(["tenant_id", "attempt_id"],
        ["billing_payment_attempts.tenant_id", "billing_payment_attempts.id"], name="fk_billing_payment_fact_attempt"),
    sa.CheckConstraint("kind='paid' AND amount_minor BETWEEN 0 AND 1000000000000 AND "
        "currency IN ('RUB','USD') AND isfinite(paid_at)", name="ck_billing_payment_fact_money"),
    sa.CheckConstraint("synthetic", name="ck_billing_payment_fact_synthetic"))
payment_facts = facts

object_mappings = sa.Table("billing_provider_object_mappings", m.metadata, m.uid(), m.tenant(),
    sa.Column("attempt_id", UUID(as_uuid=True), nullable=False), merchant(),
    sa.Column("provider_object_id", UUID(as_uuid=True), nullable=False), bm.synthetic(), m.created(),
    sa.UniqueConstraint("merchant_id", "provider_object_id", name="uq_billing_provider_object_identity"),
    sa.UniqueConstraint("tenant_id", "attempt_id", name="uq_billing_provider_object_attempt"),
    sa.ForeignKeyConstraint(["tenant_id", "attempt_id"],
        ["billing_payment_attempts.tenant_id", "billing_payment_attempts.id"], name="fk_billing_provider_object_attempt"),
    sa.CheckConstraint("synthetic", name="ck_billing_provider_object_synthetic"))

fake_objects = sa.Table("billing_fake_objects", m.metadata, m.uid(), merchant(),
    sa.Column("provider_key", sa.String(128), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("amount_minor", sa.BigInteger, nullable=False), sa.Column("currency", sa.Text, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("confirmed_at", sa.DateTime(timezone=True)), bm.synthetic(), m.created(),
    sa.UniqueConstraint("merchant_id", "id", name="uq_billing_fake_object_merchant_id"),
    sa.UniqueConstraint("merchant_id", "provider_key", name="uq_billing_fake_object_provider_key"),
    sa.CheckConstraint("length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND "
        "request_hash ~ '^[0-9a-f]{64}$' AND amount_minor BETWEEN 0 AND 1000000000000 AND "
        "currency IN ('RUB','USD')", name="ck_billing_fake_object_request"),
    sa.CheckConstraint("(state='pending' AND confirmed_at IS NULL) OR "
        "(state IN ('succeeded','failed') AND confirmed_at IS NOT NULL AND isfinite(confirmed_at))",
        name="ck_billing_fake_object_state"),
    sa.CheckConstraint("synthetic", name="ck_billing_fake_object_synthetic"))

fake_events = sa.Table("billing_fake_events", m.metadata, m.uid(), merchant(),
    sa.Column("object_id", UUID(as_uuid=True), nullable=False), sa.Column("type", sa.Text, nullable=False),
    sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False), sa.Column("body", JSONB, nullable=False),
    sa.Column("delivery_state", sa.Text, nullable=False, server_default="pending"),
    sa.Column("delivery_attempts", sa.Integer, nullable=False, server_default="0"), bm.synthetic(), m.created(),
    sa.ForeignKeyConstraint(["merchant_id", "object_id"],
        ["billing_fake_objects.merchant_id", "billing_fake_objects.id"], name="fk_billing_fake_event_object"),
    sa.CheckConstraint("type IN ('payment.succeeded','payment.failed','refund.succeeded','refund.failed',"
        "'dispute.opened','dispute.won','dispute.lost') AND isfinite(occurred_at) AND "
        "jsonb_typeof(body)='object' AND pg_column_size(body) <= 65536", name="ck_billing_fake_event_evidence"),
    sa.CheckConstraint("delivery_state IN ('pending','delivered') AND delivery_attempts BETWEEN 0 AND 1000",
        name="ck_billing_fake_event_delivery"),
    sa.CheckConstraint("synthetic", name="ck_billing_fake_event_synthetic"))
sa.Index("ix_billing_fake_event_pending", fake_events.c.merchant_id, fake_events.c.delivery_state, fake_events.c.created_at)

raw_receipts = sa.Table("billing_payment_raw_receipts", m.metadata, m.uid(), merchant(),
    sa.Column("key_version", sa.Integer, nullable=False),
    sa.Column("provider_event_id", UUID(as_uuid=True), nullable=False),
    sa.Column("provider_object_id", UUID(as_uuid=True), nullable=False),
    sa.Column("raw_sha256", sa.String(64), nullable=False), sa.Column("raw_ciphertext", sa.Text, nullable=False),
    sa.Column("raw_size", sa.Integer, nullable=False),
    sa.Column("state", sa.Text, nullable=False, server_default="pending"), sa.Column("error_code", sa.Text),
    sa.Column("processed_at", sa.DateTime(timezone=True)), bm.synthetic(), m.created(),
    sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    sa.Column("processing_attempts", sa.Integer, nullable=False, server_default="0"),
    sa.UniqueConstraint("merchant_id", "provider_event_id", "raw_sha256", name="uq_billing_payment_raw_delivery"),
    sa.CheckConstraint("key_version > 0 AND raw_sha256 ~ '^[0-9a-f]{64}$' AND raw_size BETWEEN 0 AND 65536 "
        "AND length(raw_ciphertext) BETWEEN 1 AND 131072", name="ck_billing_payment_raw_evidence"),
    sa.CheckConstraint("state IN ('pending','processed','quarantined') AND "
        "(error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND "
        "(processed_at IS NULL OR isfinite(processed_at)) AND isfinite(next_attempt_at) AND "
        "processing_attempts BETWEEN 0 AND 1000", name="ck_billing_payment_raw_state"),
    sa.CheckConstraint("synthetic", name="ck_billing_payment_raw_synthetic"))
sa.Index("ix_billing_payment_raw_pending", raw_receipts.c.merchant_id, raw_receipts.c.state,
    raw_receipts.c.next_attempt_at, raw_receipts.c.created_at)

TENANT_TABLES = (invoices, attempts, facts, object_mappings)
MERCHANT_TABLES = (merchants, fake_objects, fake_events, raw_receipts)
IMMUTABLE_TENANT_TABLES = {invoices: "billing_invoice_immutable", facts: "billing_payment_fact_immutable",
    object_mappings: "billing_provider_mapping_immutable", attempts: "billing_payment_attempt_immutable"}
