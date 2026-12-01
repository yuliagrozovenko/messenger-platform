"""Immutable synthetic invoice evidence and isolated fake payment roles/truth.

Static SQL captured at0020. Existing0019 records are unchanged; no payment or
paid entitlement is backfilled. Credentials are provisioned outside migrations.
"""
import re

from alembic import context, op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

SCHEMA_SQL = (
    """CREATE TABLE billing_merchants (
	id UUID NOT NULL,
	provider TEXT DEFAULT 'fake' NOT NULL,
	code TEXT NOT NULL,
	key_version INTEGER NOT NULL,
	secret_ciphertext TEXT NOT NULL,
	revoked_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_billing_merchant_identity CHECK (provider='fake' AND length(code) BETWEEN 1 AND 96 AND key_version > 0 AND length(secret_ciphertext) BETWEEN 1 AND 4096 AND (revoked_at IS NULL OR isfinite(revoked_at))),
	CONSTRAINT ck_billing_merchant_synthetic CHECK (synthetic),
	UNIQUE (code)
)""",
    """CREATE TABLE billing_invoices (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	predecessor_period_id UUID NOT NULL,
	target_period_id UUID NOT NULL,
	kind TEXT NOT NULL,
	plan_version_id UUID NOT NULL,
	price_version_id UUID NOT NULL,
	currency TEXT NOT NULL,
	precision SMALLINT NOT NULL,
	amount_minor BIGINT NOT NULL,
	account_slot_limit INTEGER NOT NULL,
	operator_seat_limit INTEGER NOT NULL,
	send_limit BIGINT NOT NULL,
	storage_bytes_limit BIGINT NOT NULL,
	price_snapshot JSONB NOT NULL,
	target_begins_at TIMESTAMP WITH TIME ZONE NOT NULL,
	target_ends_at TIMESTAMP WITH TIME ZONE NOT NULL,
	expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
	actor_user_id UUID,
	actor_membership_id UUID,
	actor_session_id UUID,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_invoice_tenant_id UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_invoice_subscription_scope UNIQUE (tenant_id, subscription_id, id),
	CONSTRAINT uq_billing_invoice_target_period UNIQUE (target_period_id),
	CONSTRAINT fk_billing_invoice_subscription FOREIGN KEY(tenant_id, subscription_id) REFERENCES billing_subscriptions (tenant_id, id),
	CONSTRAINT fk_billing_invoice_predecessor_period FOREIGN KEY(tenant_id, subscription_id, predecessor_period_id) REFERENCES billing_periods (tenant_id, subscription_id, id),
	CONSTRAINT ck_billing_invoice_money CHECK (kind IN ('purchase','renewal') AND currency IN ('RUB','USD') AND precision=2 AND amount_minor BETWEEN 0 AND 1000000000000),
	CONSTRAINT ck_billing_invoice_limits CHECK (account_slot_limit BETWEEN 1 AND 1000 AND operator_seat_limit BETWEEN 1 AND 1000 AND send_limit BETWEEN 0 AND 2147483647 AND storage_bytes_limit >= 0),
	CONSTRAINT ck_billing_invoice_dates CHECK (isfinite(target_begins_at) AND isfinite(target_ends_at) AND target_ends_at > target_begins_at AND target_ends_at <= target_begins_at + interval '366 days' AND isfinite(expires_at) AND expires_at > created_at AND expires_at <= created_at + interval '30 days'),
	CONSTRAINT ck_billing_invoice_price_snapshot CHECK (jsonb_typeof(price_snapshot)='object' AND pg_column_size(price_snapshot) <= 65536),
	CONSTRAINT ck_billing_invoice_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(plan_version_id) REFERENCES billing_plan_versions (id),
	FOREIGN KEY(price_version_id) REFERENCES billing_prices (id)
)""",
    """CREATE TABLE billing_payment_attempts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	invoice_id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	provider_key VARCHAR(128) NOT NULL,
	provider_object_id UUID,
	state TEXT DEFAULT 'created' NOT NULL,
	error_code TEXT,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_payment_attempt_tenant_id UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_payment_attempt_subscription_scope UNIQUE (tenant_id, subscription_id, id),
	CONSTRAINT uq_billing_payment_attempt_provider_key UNIQUE (merchant_id, provider_key),
	CONSTRAINT fk_billing_payment_attempt_invoice FOREIGN KEY(tenant_id, subscription_id, invoice_id) REFERENCES billing_invoices (tenant_id, subscription_id, id),
	CONSTRAINT ck_billing_payment_attempt_state CHECK (length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND state IN ('created','pending','unknown','applied','awaiting_period','awaiting_capacity','paid_unapplied','failed') AND (error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND isfinite(updated_at)),
	CONSTRAINT ck_billing_payment_attempt_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_payment_facts (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	attempt_id UUID NOT NULL,
	provider_event_id UUID NOT NULL,
	provider_object_id UUID NOT NULL,
	kind TEXT DEFAULT 'paid' NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	paid_at TIMESTAMP WITH TIME ZONE NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_payment_fact_attempt_kind UNIQUE (tenant_id, attempt_id, kind),
	CONSTRAINT fk_billing_payment_fact_attempt FOREIGN KEY(tenant_id, attempt_id) REFERENCES billing_payment_attempts (tenant_id, id),
	CONSTRAINT ck_billing_payment_fact_money CHECK (kind='paid' AND amount_minor BETWEEN 0 AND 1000000000000 AND currency IN ('RUB','USD') AND isfinite(paid_at)),
	CONSTRAINT ck_billing_payment_fact_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """CREATE TABLE billing_provider_object_mappings (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	attempt_id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	provider_object_id UUID NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_provider_object_identity UNIQUE (merchant_id, provider_object_id),
	CONSTRAINT uq_billing_provider_object_attempt UNIQUE (tenant_id, attempt_id),
	CONSTRAINT fk_billing_provider_object_attempt FOREIGN KEY(tenant_id, attempt_id) REFERENCES billing_payment_attempts (tenant_id, id),
	CONSTRAINT ck_billing_provider_object_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_fake_objects (
	id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	provider_key VARCHAR(128) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	amount_minor BIGINT NOT NULL,
	currency TEXT NOT NULL,
	state TEXT DEFAULT 'pending' NOT NULL,
	confirmed_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_fake_object_merchant_id UNIQUE (merchant_id, id),
	CONSTRAINT uq_billing_fake_object_provider_key UNIQUE (merchant_id, provider_key),
	CONSTRAINT ck_billing_fake_object_request CHECK (length(provider_key) BETWEEN 1 AND 128 AND provider_key ~ '^[!-~]+$' AND request_hash ~ '^[0-9a-f]{64}$' AND amount_minor BETWEEN 0 AND 1000000000000 AND currency IN ('RUB','USD')),
	CONSTRAINT ck_billing_fake_object_state CHECK ((state='pending' AND confirmed_at IS NULL) OR (state IN ('succeeded','failed') AND confirmed_at IS NOT NULL AND isfinite(confirmed_at))),
	CONSTRAINT ck_billing_fake_object_synthetic CHECK (synthetic),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_fake_events (
	id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	object_id UUID NOT NULL,
	type TEXT NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE NOT NULL,
	body JSONB NOT NULL,
	delivery_state TEXT DEFAULT 'pending' NOT NULL,
	delivery_attempts INTEGER DEFAULT '0' NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT fk_billing_fake_event_object FOREIGN KEY(merchant_id, object_id) REFERENCES billing_fake_objects (merchant_id, id),
	CONSTRAINT ck_billing_fake_event_evidence CHECK (type IN ('payment.succeeded','payment.failed') AND isfinite(occurred_at) AND jsonb_typeof(body)='object' AND pg_column_size(body) <= 65536),
	CONSTRAINT ck_billing_fake_event_delivery CHECK (delivery_state IN ('pending','delivered') AND delivery_attempts BETWEEN 0 AND 1000),
	CONSTRAINT ck_billing_fake_event_synthetic CHECK (synthetic),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE TABLE billing_payment_raw_receipts (
	id UUID NOT NULL,
	merchant_id UUID NOT NULL,
	key_version INTEGER NOT NULL,
	provider_event_id UUID NOT NULL,
	provider_object_id UUID NOT NULL,
	raw_sha256 VARCHAR(64) NOT NULL,
	raw_ciphertext TEXT NOT NULL,
	raw_size INTEGER NOT NULL,
	state TEXT DEFAULT 'pending' NOT NULL,
	error_code TEXT,
	processed_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	next_attempt_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	processing_attempts INTEGER DEFAULT '0' NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_payment_raw_delivery UNIQUE (merchant_id, provider_event_id, raw_sha256),
	CONSTRAINT ck_billing_payment_raw_evidence CHECK (key_version > 0 AND raw_sha256 ~ '^[0-9a-f]{64}$' AND raw_size BETWEEN 0 AND 65536 AND length(raw_ciphertext) BETWEEN 1 AND 131072),
	CONSTRAINT ck_billing_payment_raw_state CHECK (state IN ('pending','processed','quarantined') AND (error_code IS NULL OR length(error_code) BETWEEN 1 AND 128) AND (processed_at IS NULL OR isfinite(processed_at)) AND isfinite(next_attempt_at) AND processing_attempts BETWEEN 0 AND 1000),
	CONSTRAINT ck_billing_payment_raw_synthetic CHECK (synthetic),
	FOREIGN KEY(merchant_id) REFERENCES billing_merchants (id)
)""",
    """CREATE INDEX ix_billing_payment_attempt_pending ON billing_payment_attempts (tenant_id, state, updated_at)""",
    """CREATE INDEX ix_billing_fake_event_pending ON billing_fake_events (merchant_id, delivery_state, created_at)""",
    """CREATE INDEX ix_billing_payment_raw_pending ON billing_payment_raw_receipts (merchant_id, state, next_attempt_at, created_at)""",
)


def upgrade():
    runtime = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", runtime):
        raise ValueError("unsafe runtime role identifier")
    # Role identities exist before grants; LOGIN/password are only local
    # provisioning concerns. An existing privileged role is never silently used.
    for role in ("messenger_billing_fake", "messenger_billing_ingress"):
        op.execute(sa.text(f"""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN
                CREATE ROLE {role} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}' AND
                (rolsuper OR rolcreatedb OR rolcreaterole OR rolinherit OR rolbypassrls)) OR
                EXISTS (SELECT 1 FROM pg_auth_members member JOIN pg_roles role ON role.oid=member.member
                    WHERE role.rolname='{role}') THEN
                RAISE EXCEPTION 'Unsafe isolated billing role';
            END IF;
        END $$"""))
        op.execute(sa.text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))
    op.add_column("billing_subscriptions", sa.Column("current_intent_id", sa.UUID))
    op.create_foreign_key("fk_billing_subscription_current_intent", "billing_subscriptions", "billing_payment_attempts",
        ["tenant_id", "id", "current_intent_id"], ["tenant_id", "subscription_id", "id"],
        deferrable=True, initially="DEFERRED")

    op.execute(sa.text("""CREATE FUNCTION billing_payment_evidence_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'Synthetic payment evidence is immutable' USING ERRCODE='23514';
        END $$"""))
    for table, trigger in (("billing_invoices", "billing_invoice_immutable"),
                           ("billing_payment_facts", "billing_payment_fact_immutable"),
                           ("billing_provider_object_mappings", "billing_provider_mapping_immutable")):
        op.execute(sa.text(f'CREATE TRIGGER "{trigger}" BEFORE UPDATE OR DELETE ON "{table}" '
            'FOR EACH ROW EXECUTE FUNCTION billing_payment_evidence_immutable()'))
    op.execute(sa.text("""CREATE FUNCTION billing_payment_attempt_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Payment intent evidence cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF (to_jsonb(NEW)-ARRAY['state','error_code','provider_object_id','updated_at']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','error_code','provider_object_id','updated_at']) OR
                (OLD.provider_object_id IS NOT NULL AND NEW.provider_object_id IS DISTINCT FROM OLD.provider_object_id) THEN
                RAISE EXCEPTION 'Payment intent provenance is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER billing_payment_attempt_immutable BEFORE UPDATE OR DELETE ON billing_payment_attempts "
        "FOR EACH ROW EXECUTE FUNCTION billing_payment_attempt_guard()"))
    op.execute(sa.text("""CREATE FUNCTION billing_fake_object_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Fake payment truth cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF (to_jsonb(NEW)-ARRAY['state','confirmed_at']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','confirmed_at']) OR
                (OLD.state<>'pending' AND (NEW.state IS DISTINCT FROM OLD.state OR
                    NEW.confirmed_at IS DISTINCT FROM OLD.confirmed_at)) THEN
                RAISE EXCEPTION 'Fake payment request or terminal truth is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER billing_fake_object_immutable BEFORE UPDATE OR DELETE ON billing_fake_objects "
        "FOR EACH ROW EXECUTE FUNCTION billing_fake_object_guard()"))
    op.execute(sa.text("""CREATE FUNCTION billing_fake_event_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Fake payment event evidence cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF (to_jsonb(NEW)-ARRAY['delivery_state','delivery_attempts']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['delivery_state','delivery_attempts']) OR
                NEW.delivery_attempts<OLD.delivery_attempts OR
                (OLD.delivery_state='delivered' AND NEW.delivery_state<>'delivered') THEN
                RAISE EXCEPTION 'Fake payment event evidence is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER billing_fake_event_immutable BEFORE UPDATE OR DELETE ON billing_fake_events "
        "FOR EACH ROW EXECUTE FUNCTION billing_fake_event_guard()"))
    op.execute(sa.text("""CREATE FUNCTION billing_payment_raw_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF TG_OP='DELETE' THEN
                RAISE EXCEPTION 'Payment receipt evidence cannot be deleted' USING ERRCODE='23514';
            END IF;
            IF (to_jsonb(NEW)-ARRAY['state','error_code','processed_at','next_attempt_at','processing_attempts']) IS DISTINCT FROM
                (to_jsonb(OLD)-ARRAY['state','error_code','processed_at','next_attempt_at','processing_attempts']) OR
                NEW.processing_attempts<OLD.processing_attempts THEN
                RAISE EXCEPTION 'Payment receipt evidence is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER billing_payment_raw_immutable BEFORE UPDATE OR DELETE ON billing_payment_raw_receipts "
        "FOR EACH ROW EXECUTE FUNCTION billing_payment_raw_guard()"))

    tenant = "tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid"
    for table in ("billing_invoices", "billing_payment_attempts", "billing_payment_facts", "billing_provider_object_mappings"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" TO "{runtime}" '
            f'USING ({tenant}) WITH CHECK ({tenant})'))
        grants = "SELECT, INSERT, UPDATE" if table == "billing_payment_attempts" else "SELECT, INSERT"
        op.execute(sa.text(f'GRANT {grants} ON "{table}" TO "{runtime}"'))
    merchant = "NULLIF(current_setting('app.billing_merchant_id',true),'')::uuid"
    for table, column in (("billing_merchants", "id"), ("billing_fake_objects", "merchant_id"),
                          ("billing_fake_events", "merchant_id"), ("billing_payment_raw_receipts", "merchant_id")):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        role = '"messenger_billing_fake", "messenger_billing_ingress"' if table == "billing_merchants" else (
            '"messenger_billing_ingress"' if table == "billing_payment_raw_receipts" else '"messenger_billing_fake"')
        op.execute(sa.text(f'CREATE POLICY merchant_boundary ON "{table}" TO {role} '
            f'USING ({column}={merchant}) WITH CHECK ({column}={merchant})'))
    op.execute(sa.text("CREATE POLICY merchant_ingress_read ON billing_provider_object_mappings FOR SELECT "
        f"TO messenger_billing_ingress USING (merchant_id={merchant})"))
    op.execute(sa.text("GRANT SELECT ON billing_merchants TO messenger_billing_fake, messenger_billing_ingress"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE ON billing_fake_objects, billing_fake_events TO messenger_billing_fake"))
    op.execute(sa.text("GRANT SELECT, INSERT, UPDATE ON billing_payment_raw_receipts TO messenger_billing_ingress"))
    op.execute(sa.text("GRANT SELECT ON billing_provider_object_mappings TO messenger_billing_ingress"))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
