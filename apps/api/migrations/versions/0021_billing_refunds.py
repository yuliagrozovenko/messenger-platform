"""Synthetic refunds/disputes and immutable invoice financial holds.

Static0021 preserves existing0020 evidence. A sealed trigger can verify one
exact independent fake outcome without granting runtime access to merchant
truth; this synthetic verification must never be reused as a live adapter.
"""
import re

from alembic import context, op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

SCHEMA_SQL = (
    """CREATE TABLE billing_refund_attempts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	payment_attempt_id UUID NOT NULL,
	invoice_id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	provider_key VARCHAR(128) NOT NULL,
	provider_refund_id UUID,
	state TEXT DEFAULT 'created' NOT NULL,
	error_code TEXT,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	actor_user_id UUID,
	actor_membership_id UUID,
	actor_session_id UUID,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_refund_attempt_money CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT uq_billing_refund_attempt_tenant_id UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_refund_attempt_evidence_scope UNIQUE (tenant_id, subscription_id, payment_attempt_id, invoice_id, id),
	CONSTRAINT uq_billing_refund_attempt_provider_key UNIQUE (merchant_id, provider_key),
	CONSTRAINT fk_billing_refund_attempt_invoice FOREIGN KEY(tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices (tenant_id, subscription_id, id),
	CONSTRAINT fk_billing_refund_attempt_payment FOREIGN KEY(tenant_id, subscription_id, payment_attempt_id) REFERENCES billing_payment_attempts (tenant_id, subscription_id, id),
	CONSTRAINT ck_billing_refund_attempt_state CHECK (length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND state IN ('created','pending','unknown','confirmed','failed') AND (error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND isfinite(updated_at)),
	CONSTRAINT ck_billing_refund_attempt_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_refund_facts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	payment_attempt_id UUID NOT NULL,
	invoice_id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	refund_attempt_id UUID NOT NULL,
	provider_event_id UUID NOT NULL,
	provider_refund_id UUID NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	refunded_at TIMESTAMP WITH TIME ZONE NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_refund_fact_money CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT uq_billing_refund_fact_tenant_id UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_refund_fact_invoice_scope UNIQUE (tenant_id, subscription_id, invoice_id, id),
	CONSTRAINT uq_billing_refund_fact_attempt UNIQUE (tenant_id, refund_attempt_id),
	CONSTRAINT uq_billing_refund_fact_provider_refund UNIQUE (merchant_id, provider_refund_id),
	CONSTRAINT fk_billing_refund_fact_attempt FOREIGN KEY(tenant_id, subscription_id, payment_attempt_id, invoice_id, refund_attempt_id) REFERENCES billing_refund_attempts (tenant_id, subscription_id, payment_attempt_id, invoice_id, id),
	CONSTRAINT ck_billing_refund_fact_time CHECK (isfinite(refunded_at)),
	CONSTRAINT ck_billing_refund_fact_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_dispute_facts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	payment_attempt_id UUID NOT NULL,
	invoice_id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	provider_dispute_id UUID NOT NULL,
	provider_event_id UUID NOT NULL,
	revision INTEGER NOT NULL,
	status TEXT NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_dispute_fact_money CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT uq_billing_dispute_fact_tenant_id UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_dispute_fact_invoice_scope UNIQUE (tenant_id, subscription_id, invoice_id, id),
	CONSTRAINT uq_billing_dispute_fact_revision UNIQUE (merchant_id, provider_dispute_id, revision),
	CONSTRAINT fk_billing_dispute_fact_invoice FOREIGN KEY(tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices (tenant_id, subscription_id, id),
	CONSTRAINT fk_billing_dispute_fact_payment FOREIGN KEY(tenant_id, subscription_id, payment_attempt_id) REFERENCES billing_payment_attempts (tenant_id, subscription_id, id),
	CONSTRAINT ck_billing_dispute_fact_status CHECK (((revision=1 AND status='opened') OR (revision=2 AND status IN ('won','lost'))) AND isfinite(occurred_at)),
	CONSTRAINT ck_billing_dispute_fact_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_financial_blocks (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	invoice_id UUID NOT NULL,
	kind TEXT NOT NULL,
	refund_fact_id UUID,
	dispute_fact_id UUID,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_financial_block_invoice_kind UNIQUE (tenant_id, invoice_id, kind),
	CONSTRAINT fk_billing_financial_block_invoice FOREIGN KEY(tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices (tenant_id, subscription_id, id),
	CONSTRAINT fk_billing_financial_block_refund FOREIGN KEY(tenant_id, subscription_id, invoice_id, refund_fact_id) REFERENCES billing_refund_facts (tenant_id, subscription_id, invoice_id, id),
	CONSTRAINT fk_billing_financial_block_dispute FOREIGN KEY(tenant_id, subscription_id, invoice_id, dispute_fact_id) REFERENCES billing_dispute_facts (tenant_id, subscription_id, invoice_id, id),
	CONSTRAINT ck_billing_financial_block_evidence CHECK (((kind='full_refund' AND refund_fact_id IS NOT NULL AND dispute_fact_id IS NULL) OR (kind='dispute' AND dispute_fact_id IS NOT NULL AND refund_fact_id IS NULL)) AND isfinite(occurred_at)),
	CONSTRAINT ck_billing_financial_block_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """CREATE TABLE billing_fake_refunds (
	id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	payment_object_id UUID NOT NULL,
	provider_key VARCHAR(128) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	state TEXT DEFAULT 'pending' NOT NULL,
	confirmed_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_fake_refund_money CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT uq_billing_fake_refund_merchant_id UNIQUE (merchant_id, id),
	CONSTRAINT uq_billing_fake_refund_provider_key UNIQUE (merchant_id, provider_key),
	CONSTRAINT fk_billing_fake_refund_payment FOREIGN KEY(merchant_id, payment_object_id) REFERENCES billing_fake_objects (merchant_id, id),
	CONSTRAINT ck_billing_fake_refund_request CHECK (length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND request_hash ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_billing_fake_refund_state CHECK ((state='pending' AND confirmed_at IS NULL) OR (state IN ('succeeded','failed') AND confirmed_at IS NOT NULL AND isfinite(confirmed_at))),
	CONSTRAINT ck_billing_fake_refund_synthetic CHECK (synthetic),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_fake_disputes (
	id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	payment_object_id UUID NOT NULL,
	status TEXT NOT NULL,
	revision INTEGER NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_fake_dispute_money CHECK (amount_minor BETWEEN 1 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT uq_billing_fake_dispute_merchant_id UNIQUE (merchant_id, id),
	CONSTRAINT uq_billing_fake_dispute_payment UNIQUE (merchant_id, payment_object_id),
	CONSTRAINT fk_billing_fake_dispute_payment FOREIGN KEY(merchant_id, payment_object_id) REFERENCES billing_fake_objects (merchant_id, id),
	CONSTRAINT ck_billing_fake_dispute_status CHECK (((revision=1 AND status='opened') OR (revision=2 AND status IN ('won','lost'))) AND isfinite(occurred_at)),
	CONSTRAINT ck_billing_fake_dispute_synthetic CHECK (synthetic),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE INDEX ix_billing_refund_attempt_pending ON billing_refund_attempts (tenant_id, state, updated_at)""",
    """CREATE INDEX ix_billing_financial_block_invoice ON billing_financial_blocks (tenant_id, invoice_id)""",
    """CREATE INDEX ix_billing_fake_refund_payment ON billing_fake_refunds (merchant_id, payment_object_id)""",
)

FUNCTION_SQL = {
    "billing_refund_attempt_guard": """CREATE FUNCTION billing_refund_attempt_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE parent public.billing_payment_attempts%ROWTYPE;
                paid BIGINT; committed BIGINT;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Synthetic refund evidence is immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.tenant_id::text IS DISTINCT FROM NULLIF(current_setting('app.tenant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic refund scope is invalid' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-ARRAY['state','error_code','provider_refund_id','updated_at']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','error_code','provider_refund_id','updated_at']) OR
                    (OLD.provider_refund_id IS NOT NULL AND NEW.provider_refund_id IS DISTINCT FROM OLD.provider_refund_id) OR
                    (OLD.state IN ('confirmed','failed') AND NEW.state IS DISTINCT FROM OLD.state) OR
                    NEW.updated_at<OLD.updated_at THEN
                    RAISE EXCEPTION 'Synthetic refund provenance is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.state<>'created' OR NEW.provider_refund_id IS NOT NULL THEN
                RAISE EXCEPTION 'Synthetic refund reservation must precede outcome' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.billing_subscriptions s
                WHERE s.tenant_id=NEW.tenant_id AND s.id=NEW.subscription_id FOR NO KEY UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Synthetic refund scope is invalid' USING ERRCODE='23514';
            END IF;
            SELECT p.* INTO parent FROM public.billing_payment_attempts p
                WHERE p.tenant_id=NEW.tenant_id AND p.subscription_id=NEW.subscription_id
                    AND p.id=NEW.payment_attempt_id AND p.invoice_id=NEW.invoice_id AND p.merchant_id=NEW.merchant_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Synthetic refund payment is invalid' USING ERRCODE='23514';
            END IF;
            SELECT f.amount_minor INTO paid FROM public.billing_payment_facts f
                JOIN public.billing_invoices i ON i.tenant_id=f.tenant_id AND i.id=parent.invoice_id
                WHERE f.tenant_id=NEW.tenant_id AND f.attempt_id=parent.id AND f.kind='paid'
                    AND f.provider_object_id=parent.provider_object_id AND f.amount_minor=i.amount_minor
                    AND f.currency=i.currency AND f.currency=NEW.currency;
            IF NOT FOUND OR paid<=0 THEN
                RAISE EXCEPTION 'Synthetic refund requires positive paid evidence' USING ERRCODE='23514';
            END IF;
            IF TG_OP='INSERT' AND EXISTS (SELECT 1 FROM public.billing_dispute_facts d
                WHERE d.tenant_id=NEW.tenant_id AND d.payment_attempt_id=parent.id AND d.status IN ('opened','lost')
                    AND NOT EXISTS (SELECT 1 FROM public.billing_dispute_facts terminal
                        WHERE terminal.tenant_id=d.tenant_id AND terminal.provider_dispute_id=d.provider_dispute_id
                            AND terminal.revision>d.revision AND terminal.status='won')) THEN
                RAISE EXCEPTION 'Synthetic refund is held by dispute' USING ERRCODE='23514';
            END IF;
            IF NEW.state='failed' AND NOT EXISTS (SELECT 1 FROM public.billing_fake_refunds r
                WHERE r.merchant_id=NEW.merchant_id AND r.id=NEW.provider_refund_id
                    AND r.provider_key=NEW.provider_key AND r.payment_object_id=parent.provider_object_id
                    AND r.amount_minor=NEW.amount_minor AND r.currency=NEW.currency AND r.state='failed') THEN
                RAISE EXCEPTION 'Synthetic refund failure requires independent evidence' USING ERRCODE='23514';
            END IF;
            IF NEW.state='confirmed' AND NOT EXISTS (SELECT 1 FROM public.billing_refund_facts f
                WHERE f.tenant_id=NEW.tenant_id AND f.refund_attempt_id=NEW.id AND f.provider_refund_id=NEW.provider_refund_id
                    AND f.merchant_id=NEW.merchant_id AND f.payment_attempt_id=parent.id
                    AND f.invoice_id=NEW.invoice_id AND f.amount_minor=NEW.amount_minor AND f.currency=NEW.currency) THEN
                RAISE EXCEPTION 'Synthetic refund confirmation requires immutable fact' USING ERRCODE='23514';
            END IF;
            SELECT COALESCE(sum(r.amount_minor),0) INTO committed FROM public.billing_refund_attempts r
                WHERE r.tenant_id=NEW.tenant_id AND r.payment_attempt_id=parent.id AND r.id<>NEW.id AND r.state<>'failed';
            IF committed + (CASE WHEN NEW.state='failed' THEN 0 ELSE NEW.amount_minor END) > paid THEN
                RAISE EXCEPTION 'Synthetic refund exceeds paid balance' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_refund_fact_guard": """CREATE FUNCTION billing_refund_fact_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE attempt public.billing_refund_attempts%ROWTYPE;
                parent public.billing_payment_attempts%ROWTYPE;
        BEGIN
            IF NEW.tenant_id::text IS DISTINCT FROM NULLIF(current_setting('app.tenant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic refund scope is invalid' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.billing_subscriptions s
                WHERE s.tenant_id=NEW.tenant_id AND s.id=NEW.subscription_id FOR NO KEY UPDATE;
            SELECT r.* INTO attempt FROM public.billing_refund_attempts r
                WHERE r.tenant_id=NEW.tenant_id AND r.id=NEW.refund_attempt_id
                    AND r.subscription_id=NEW.subscription_id AND r.payment_attempt_id=NEW.payment_attempt_id
                    AND r.invoice_id=NEW.invoice_id AND r.merchant_id=NEW.merchant_id
                    AND r.amount_minor=NEW.amount_minor AND r.currency=NEW.currency;
            IF NOT FOUND OR attempt.state IN ('failed','confirmed') OR
                (attempt.provider_refund_id IS NOT NULL AND attempt.provider_refund_id<>NEW.provider_refund_id) THEN
                RAISE EXCEPTION 'Synthetic refund fact does not match reservation' USING ERRCODE='23514';
            END IF;
            SELECT p.* INTO parent FROM public.billing_payment_attempts p
                WHERE p.tenant_id=NEW.tenant_id AND p.id=NEW.payment_attempt_id;
            IF NOT EXISTS (SELECT 1 FROM public.billing_fake_refunds r
                JOIN public.billing_fake_events e ON e.merchant_id=r.merchant_id AND e.object_id=r.payment_object_id
                WHERE r.merchant_id=NEW.merchant_id AND r.id=NEW.provider_refund_id
                    AND r.provider_key=attempt.provider_key AND r.payment_object_id=parent.provider_object_id
                    AND r.state='succeeded' AND r.amount_minor=NEW.amount_minor AND r.currency=NEW.currency
                    AND r.confirmed_at=NEW.refunded_at AND e.id=NEW.provider_event_id AND e.type='refund.succeeded'
                    AND e.occurred_at=NEW.refunded_at AND e.body->>'kind'='refund'
                    AND e.body->>'financial_object_id'=NEW.provider_refund_id::text
                    AND e.body->>'provider_key'=attempt.provider_key AND e.body->>'status'='succeeded'
                    AND e.body->>'amount_minor'=NEW.amount_minor::text AND e.body->>'currency'=NEW.currency) THEN
                RAISE EXCEPTION 'Synthetic refund fact requires independent terminal evidence' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_refund_fact_pair_guard": """CREATE FUNCTION billing_refund_fact_pair_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM public.billing_refund_attempts r
                WHERE r.tenant_id=NEW.tenant_id AND r.id=NEW.refund_attempt_id AND r.state='confirmed'
                    AND r.provider_refund_id=NEW.provider_refund_id) THEN
                RAISE EXCEPTION 'Synthetic refund fact and outcome must commit together' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_dispute_fact_guard": """CREATE FUNCTION billing_dispute_fact_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE parent public.billing_payment_attempts%ROWTYPE;
        BEGIN
            IF NEW.tenant_id::text IS DISTINCT FROM NULLIF(current_setting('app.tenant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic dispute scope is invalid' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.billing_subscriptions s
                WHERE s.tenant_id=NEW.tenant_id AND s.id=NEW.subscription_id FOR NO KEY UPDATE;
            SELECT p.* INTO parent FROM public.billing_payment_attempts p
                WHERE p.tenant_id=NEW.tenant_id AND p.subscription_id=NEW.subscription_id
                    AND p.id=NEW.payment_attempt_id AND p.invoice_id=NEW.invoice_id AND p.merchant_id=NEW.merchant_id;
            IF NOT FOUND OR NOT EXISTS (SELECT 1 FROM public.billing_payment_facts f
                JOIN public.billing_invoices i ON i.tenant_id=f.tenant_id AND i.id=NEW.invoice_id
                WHERE f.tenant_id=NEW.tenant_id AND f.attempt_id=parent.id AND f.provider_object_id=parent.provider_object_id
                    AND f.amount_minor=i.amount_minor AND f.currency=i.currency
                    AND f.amount_minor=NEW.amount_minor AND f.currency=NEW.currency) THEN
                RAISE EXCEPTION 'Synthetic dispute requires exact paid evidence' USING ERRCODE='23514';
            END IF;
            IF NOT EXISTS (SELECT 1 FROM public.billing_fake_disputes d
                JOIN public.billing_fake_events e ON e.merchant_id=d.merchant_id AND e.object_id=d.payment_object_id
                WHERE d.merchant_id=NEW.merchant_id AND d.id=NEW.provider_dispute_id
                    AND d.payment_object_id=parent.provider_object_id AND d.amount_minor=NEW.amount_minor
                    AND d.currency=NEW.currency AND d.revision>=NEW.revision AND d.occurred_at>=NEW.occurred_at
                    AND (d.revision>NEW.revision OR (d.status=NEW.status AND d.occurred_at=NEW.occurred_at))
                    AND e.id=NEW.provider_event_id AND e.type='dispute.'||NEW.status AND e.occurred_at=NEW.occurred_at
                    AND e.body->>'kind'='dispute' AND e.body->>'financial_object_id'=NEW.provider_dispute_id::text
                    AND e.body->>'revision'=NEW.revision::text AND e.body->>'status'=NEW.status
                    AND e.body->>'amount_minor'=NEW.amount_minor::text AND e.body->>'currency'=NEW.currency) THEN
                RAISE EXCEPTION 'Synthetic dispute fact requires independent revision evidence' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_financial_block_guard": """CREATE FUNCTION billing_financial_block_guard() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
        DECLARE fact public.billing_refund_facts%ROWTYPE;
                paid BIGINT; refunded BIGINT;
        BEGIN
            IF NEW.tenant_id::text IS DISTINCT FROM NULLIF(current_setting('app.tenant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic financial block scope is invalid' USING ERRCODE='23514';
            END IF;
            PERFORM 1 FROM public.billing_subscriptions s
                WHERE s.tenant_id=NEW.tenant_id AND s.id=NEW.subscription_id FOR NO KEY UPDATE;
            IF NEW.kind='full_refund' THEN
                SELECT f.* INTO fact FROM public.billing_refund_facts f
                    WHERE f.tenant_id=NEW.tenant_id AND f.subscription_id=NEW.subscription_id
                        AND f.invoice_id=NEW.invoice_id AND f.id=NEW.refund_fact_id AND f.refunded_at=NEW.occurred_at;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Synthetic financial block requires exact refund evidence' USING ERRCODE='23514';
                END IF;
                SELECT f.amount_minor INTO paid FROM public.billing_payment_facts f
                    WHERE f.tenant_id=NEW.tenant_id AND f.attempt_id=fact.payment_attempt_id AND f.kind='paid';
                SELECT COALESCE(sum(f.amount_minor),0) INTO refunded FROM public.billing_refund_facts f
                    WHERE f.tenant_id=NEW.tenant_id AND f.payment_attempt_id=fact.payment_attempt_id;
                IF paid IS NULL OR paid<=0 OR refunded<>paid THEN
                    RAISE EXCEPTION 'Synthetic financial block requires cumulative full refund' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.kind='dispute' THEN
                IF NOT EXISTS (SELECT 1 FROM public.billing_dispute_facts d
                    WHERE d.tenant_id=NEW.tenant_id AND d.subscription_id=NEW.subscription_id
                        AND d.invoice_id=NEW.invoice_id AND d.id=NEW.dispute_fact_id AND d.occurred_at=NEW.occurred_at) THEN
                    RAISE EXCEPTION 'Synthetic financial block requires exact dispute evidence' USING ERRCODE='23514';
                END IF;
            ELSE
                RAISE EXCEPTION 'Synthetic financial block kind is invalid' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_fake_refund_guard": """CREATE FUNCTION billing_fake_refund_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE parent public.billing_fake_objects%ROWTYPE;
                reserved BIGINT;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Synthetic provider refund truth is immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.merchant_id::text IS DISTINCT FROM NULLIF(current_setting('app.billing_merchant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic provider refund scope is invalid' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-ARRAY['state','confirmed_at']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['state','confirmed_at']) OR
                    (OLD.state<>'pending' AND (NEW.state IS DISTINCT FROM OLD.state OR
                        NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at)) THEN
                    RAISE EXCEPTION 'Synthetic provider refund request or terminal truth is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.state<>'pending' OR NEW.confirmed_at IS NOT NULL THEN
                RAISE EXCEPTION 'Synthetic provider refund must start pending' USING ERRCODE='23514';
            END IF;
            SELECT p.* INTO parent FROM public.billing_fake_objects p
                WHERE p.merchant_id=NEW.merchant_id AND p.id=NEW.payment_object_id FOR UPDATE;
            IF NOT FOUND OR parent.state<>'succeeded' OR parent.amount_minor<=0 OR parent.currency<>NEW.currency THEN
                RAISE EXCEPTION 'Synthetic provider refund requires positive succeeded parent' USING ERRCODE='23514';
            END IF;
            IF TG_OP='INSERT' AND EXISTS (SELECT 1 FROM public.billing_fake_disputes d
                WHERE d.merchant_id=NEW.merchant_id AND d.payment_object_id=parent.id AND d.status IN ('opened','lost')) THEN
                RAISE EXCEPTION 'Synthetic provider refund is held by dispute' USING ERRCODE='23514';
            END IF;
            SELECT COALESCE(sum(r.amount_minor),0) INTO reserved FROM public.billing_fake_refunds r
                WHERE r.merchant_id=NEW.merchant_id AND r.payment_object_id=parent.id AND r.id<>NEW.id AND r.state<>'failed';
            IF reserved + (CASE WHEN NEW.state='failed' THEN 0 ELSE NEW.amount_minor END) > parent.amount_minor THEN
                RAISE EXCEPTION 'Synthetic provider refund exceeds payment balance' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
    "billing_fake_dispute_guard": """CREATE FUNCTION billing_fake_dispute_guard() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
        DECLARE parent public.billing_fake_objects%ROWTYPE;
        BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Synthetic provider dispute truth is immutable' USING ERRCODE='23514';
            END IF;
            IF NEW.merchant_id::text IS DISTINCT FROM NULLIF(current_setting('app.billing_merchant_id',true),'') THEN
                RAISE EXCEPTION 'Synthetic provider dispute scope is invalid' USING ERRCODE='23514';
            END IF;
            IF TG_OP='UPDATE' THEN
                IF (to_jsonb(NEW)-ARRAY['status','revision','occurred_at']) IS DISTINCT FROM
                    (to_jsonb(OLD)-ARRAY['status','revision','occurred_at']) OR
                    (OLD.status<>'opened' AND (NEW.status IS DISTINCT FROM OLD.status OR
                        NEW.revision IS DISTINCT FROM OLD.revision OR NEW.occurred_at IS DISTINCT FROM OLD.occurred_at)) OR
                    (OLD.status='opened' AND NEW.status='opened' AND
                        (NEW.revision<>OLD.revision OR NEW.occurred_at<>OLD.occurred_at)) OR
                    (OLD.status='opened' AND NEW.status<>'opened' AND NEW.revision<>OLD.revision+1) OR
                    NEW.occurred_at<OLD.occurred_at THEN
                    RAISE EXCEPTION 'Synthetic provider dispute provenance or terminal truth is immutable' USING ERRCODE='23514';
                END IF;
            ELSIF NEW.status<>'opened' OR NEW.revision<>1 THEN
                RAISE EXCEPTION 'Synthetic provider dispute must start opened' USING ERRCODE='23514';
            END IF;
            SELECT p.* INTO parent FROM public.billing_fake_objects p
                WHERE p.merchant_id=NEW.merchant_id AND p.id=NEW.payment_object_id FOR UPDATE;
            IF NOT FOUND OR parent.state<>'succeeded' OR parent.amount_minor<=0 OR
                parent.amount_minor<>NEW.amount_minor OR parent.currency<>NEW.currency THEN
                RAISE EXCEPTION 'Synthetic provider dispute requires exact succeeded parent' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""",
}

SEALED_FUNCTIONS = (
    "billing_refund_attempt_guard", "billing_refund_fact_guard", "billing_refund_fact_pair_guard",
    "billing_dispute_fact_guard", "billing_financial_block_guard",
)


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", runtime):
        raise ValueError("unsafe runtime role identifier")
    for role in ("messenger_billing_fake", "messenger_billing_ingress"):
        op.execute(sa.text(f"""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') OR
                EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}' AND
                    (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)) OR
                EXISTS (SELECT 1 FROM pg_auth_members member JOIN pg_roles role ON role.oid=member.member
                    WHERE role.rolname='{role}') THEN
                RAISE EXCEPTION 'Unsafe isolated billing role';
            END IF;
        END $$"""))
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.drop_constraint("ck_billing_fake_event_evidence", "billing_fake_events", type_="check")
    op.create_check_constraint("ck_billing_fake_event_evidence", "billing_fake_events",
        "type IN ('payment.succeeded','payment.failed','refund.succeeded','refund.failed',"
        "'dispute.opened','dispute.won','dispute.lost') AND isfinite(occurred_at) AND "
        "jsonb_typeof(body)='object' AND pg_column_size(body) <= 65536")
    for name, statement in FUNCTION_SQL.items():
        op.execute(sa.text(statement))
        op.execute(sa.text(f'REVOKE ALL ON FUNCTION public."{name}"() FROM PUBLIC'))
    op.execute(sa.text("CREATE TRIGGER billing_refund_attempt_immutable BEFORE INSERT OR UPDATE OR DELETE "
        "ON billing_refund_attempts FOR EACH ROW EXECUTE FUNCTION public.billing_refund_attempt_guard()"))
    for table, guard in (("billing_refund_facts", "billing_refund_fact_guard"),
                         ("billing_dispute_facts", "billing_dispute_fact_guard"),
                         ("billing_financial_blocks", "billing_financial_block_guard")):
        op.execute(sa.text(f'CREATE TRIGGER "{guard}" BEFORE INSERT ON "{table}" '
            f'FOR EACH ROW EXECUTE FUNCTION public."{guard}"()'))
    for table, trigger in (("billing_refund_facts", "billing_refund_fact_immutable"),
                           ("billing_dispute_facts", "billing_dispute_fact_immutable"),
                           ("billing_financial_blocks", "billing_financial_block_immutable")):
        op.execute(sa.text(f'CREATE TRIGGER "{trigger}" BEFORE UPDATE OR DELETE ON "{table}" '
            'FOR EACH ROW EXECUTE FUNCTION public.billing_payment_evidence_immutable()'))
    op.execute(sa.text("CREATE CONSTRAINT TRIGGER billing_refund_fact_pair_guard AFTER INSERT ON billing_refund_facts "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.billing_refund_fact_pair_guard()"))
    for table, trigger, function in (
        ("billing_fake_refunds", "billing_fake_refund_immutable", "billing_fake_refund_guard"),
        ("billing_fake_disputes", "billing_fake_dispute_immutable", "billing_fake_dispute_guard"),
    ):
        op.execute(sa.text(f'CREATE TRIGGER "{trigger}" BEFORE INSERT OR UPDATE OR DELETE ON "{table}" '
            f'FOR EACH ROW EXECUTE FUNCTION public."{function}"()'))
    tenant = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    for table in ("billing_refund_attempts", "billing_refund_facts", "billing_dispute_facts", "billing_financial_blocks"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" TO "{runtime}" '
            f'USING ({tenant}) WITH CHECK ({tenant})'))
        grants = "SELECT, INSERT, UPDATE" if table == "billing_refund_attempts" else "SELECT, INSERT"
        op.execute(sa.text(f'GRANT {grants} ON "{table}" TO "{runtime}"'))
    merchant = "merchant_id = NULLIF(current_setting('app.billing_merchant_id',true),'')::uuid"
    for table in ("billing_fake_refunds", "billing_fake_disputes"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY merchant_boundary ON "{table}" TO "messenger_billing_fake" '
            f'USING ({merchant}) WITH CHECK ({merchant})'))
        op.execute(sa.text(f'GRANT SELECT, INSERT, UPDATE ON "{table}" TO "messenger_billing_fake"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
