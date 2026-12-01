"""Synthetic billing foundation; preserve legacy ledgers in a bounded period.

Owned writers must be stopped. Old messages, dispatch outcomes, hashes and usage
states are unchanged; lifetime quotas become an explicitly synthetic period.
The fixed catalog below is frozen migration data, never a commercial offer.
"""
import re

from alembic import context, op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

# Static SQL captured from this revision's schema. Do not import live metadata.
SCHEMA_SQL = (
    """CREATE TABLE billing_plan_versions (
	id UUID NOT NULL,
	code TEXT NOT NULL,
	version INTEGER NOT NULL,
	name TEXT NOT NULL,
	included_account_slots INTEGER NOT NULL,
	included_operator_seats INTEGER NOT NULL,
	send_limit BIGINT NOT NULL,
	storage_bytes_limit BIGINT NOT NULL,
	trial_days SMALLINT NOT NULL,
	period_days SMALLINT NOT NULL,
	effective_from TIMESTAMP WITH TIME ZONE NOT NULL,
	effective_until TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_plan_version UNIQUE (code, version),
	CONSTRAINT ck_billing_plan_identity CHECK (length(code) BETWEEN 1 AND 64 AND version > 0 AND length(name) BETWEEN 1 AND 128),
	CONSTRAINT ck_billing_plan_limits CHECK (included_account_slots BETWEEN 1 AND 1000 AND included_operator_seats BETWEEN 1 AND 1000 AND send_limit >= 0 AND storage_bytes_limit >= 0 AND trial_days BETWEEN 0 AND 30 AND period_days BETWEEN 1 AND 366),
	CONSTRAINT ck_billing_plan_dates CHECK (isfinite(effective_from) AND (effective_until IS NULL OR (isfinite(effective_until) AND effective_until > effective_from))),
	CONSTRAINT ck_billing_plan_synthetic CHECK (synthetic)
)""",
    """CREATE TABLE billing_prices (
	id UUID NOT NULL,
	plan_version_id UUID NOT NULL,
	currency TEXT NOT NULL,
	precision SMALLINT NOT NULL,
	base_amount_minor BIGINT NOT NULL,
	extra_slot_amount_minor BIGINT NOT NULL,
	extra_seat_amount_minor BIGINT NOT NULL,
	effective_from TIMESTAMP WITH TIME ZONE NOT NULL,
	effective_until TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_price_version UNIQUE (plan_version_id, currency, effective_from),
	CONSTRAINT ck_billing_price_currency CHECK (currency IN ('RUB','USD') AND precision=2),
	CONSTRAINT ck_billing_price_amounts CHECK (base_amount_minor BETWEEN 0 AND 1000000000000 AND extra_slot_amount_minor BETWEEN 0 AND 1000000000000 AND extra_seat_amount_minor BETWEEN 0 AND 1000000000000),
	CONSTRAINT ck_billing_price_dates CHECK (isfinite(effective_from) AND (effective_until IS NULL OR (isfinite(effective_until) AND effective_until > effective_from))),
	CONSTRAINT ck_billing_price_synthetic CHECK (synthetic),
	FOREIGN KEY(plan_version_id) REFERENCES billing_plan_versions (id)
)""",
    """CREATE TABLE billing_subscriptions (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	plan_version_id UUID NOT NULL,
	current_period_id UUID NOT NULL,
	billing_mode TEXT NOT NULL,
	state TEXT NOT NULL,
	currency TEXT,
	control_version BIGINT DEFAULT '1' NOT NULL,
	account_slot_limit INTEGER NOT NULL,
	operator_seat_limit INTEGER NOT NULL,
	storage_bytes_limit BIGINT NOT NULL,
	cancel_at_period_end BOOLEAN DEFAULT false NOT NULL,
	grace_ends_at TIMESTAMP WITH TIME ZONE,
	scheduled_plan_version_id UUID,
	scheduled_account_slot_limit INTEGER,
	scheduled_operator_seat_limit INTEGER,
	scheduled_currency TEXT,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_subscription_tenant UNIQUE (tenant_id),
	CONSTRAINT uq_billing_subscription_scope UNIQUE (tenant_id, id),
	CONSTRAINT ck_billing_subscription_state CHECK (billing_mode IN ('fake','legacy_synthetic') AND state IN ('trialing','active','past_due','grace_period','suspended','canceled')),
	CONSTRAINT ck_billing_subscription_limits CHECK (control_version > 0 AND account_slot_limit BETWEEN 1 AND 1000 AND operator_seat_limit BETWEEN 1 AND 1000 AND storage_bytes_limit >= 0),
	CONSTRAINT ck_billing_subscription_currency_dates CHECK ((currency IS NULL OR currency IN ('RUB','USD')) AND (grace_ends_at IS NULL OR isfinite(grace_ends_at))),
	CONSTRAINT ck_billing_subscription_schedule CHECK ((scheduled_plan_version_id IS NULL AND scheduled_account_slot_limit IS NULL AND scheduled_operator_seat_limit IS NULL AND scheduled_currency IS NULL) OR (scheduled_plan_version_id IS NOT NULL AND scheduled_account_slot_limit IS NOT NULL AND scheduled_operator_seat_limit IS NOT NULL AND scheduled_currency IS NOT NULL AND scheduled_account_slot_limit BETWEEN 1 AND 1000 AND scheduled_operator_seat_limit BETWEEN 1 AND 1000 AND scheduled_currency IN ('RUB','USD'))),
	CONSTRAINT ck_billing_subscription_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id),
	FOREIGN KEY(plan_version_id) REFERENCES billing_plan_versions (id),
	FOREIGN KEY(scheduled_plan_version_id) REFERENCES billing_plan_versions (id)
)""",
    """CREATE TABLE billing_periods (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	kind TEXT NOT NULL,
	begins_at TIMESTAMP WITH TIME ZONE NOT NULL,
	ends_at TIMESTAMP WITH TIME ZONE NOT NULL,
	send_limit BIGINT NOT NULL,
	reserved BIGINT DEFAULT '0' NOT NULL,
	committed BIGINT DEFAULT '0' NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_period_scope UNIQUE (tenant_id, id),
	CONSTRAINT uq_billing_period_subscription_scope UNIQUE (tenant_id, subscription_id, id),
	CONSTRAINT fk_billing_period_subscription FOREIGN KEY(tenant_id, subscription_id) REFERENCES billing_subscriptions (tenant_id, id),
	CONSTRAINT ck_billing_period_kind CHECK (kind IN ('legacy_synthetic','trial','subscription')),
	CONSTRAINT ck_billing_period_dates CHECK (isfinite(begins_at) AND isfinite(ends_at) AND ends_at > begins_at AND ends_at <= begins_at + interval '366 days'),
	CONSTRAINT ck_billing_period_usage CHECK (send_limit >= 0 AND reserved >= 0 AND committed >= 0),
	CONSTRAINT ck_billing_period_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """CREATE TABLE billing_account_allocations (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	account_id UUID NOT NULL,
	state TEXT NOT NULL,
	reserved_at TIMESTAMP WITH TIME ZONE,
	reservation_expires_at TIMESTAMP WITH TIME ZONE,
	allocated_at TIMESTAMP WITH TIME ZONE,
	released_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_account_allocation UNIQUE (tenant_id, account_id),
	CONSTRAINT fk_billing_account_allocation_account FOREIGN KEY(tenant_id, account_id) REFERENCES messenger_accounts (tenant_id, id),
	CONSTRAINT ck_billing_account_allocation_state CHECK (state IN ('reserved','allocated','released')),
	CONSTRAINT ck_billing_account_allocation_dates CHECK ((state='reserved' AND reserved_at IS NOT NULL AND isfinite(reserved_at) AND reservation_expires_at IS NOT NULL AND isfinite(reservation_expires_at) AND reservation_expires_at > reserved_at AND reservation_expires_at <= reserved_at + interval '30 days' AND allocated_at IS NULL AND released_at IS NULL) OR (state='allocated' AND reservation_expires_at IS NULL AND allocated_at IS NOT NULL AND isfinite(allocated_at) AND released_at IS NULL) OR (state='released' AND reservation_expires_at IS NULL AND released_at IS NOT NULL AND isfinite(released_at))),
	CONSTRAINT ck_billing_account_allocation_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """CREATE TABLE billing_seat_allocations (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	membership_id UUID,
	invitation_id UUID,
	state TEXT NOT NULL,
	reserved_at TIMESTAMP WITH TIME ZONE,
	reservation_expires_at TIMESTAMP WITH TIME ZONE,
	allocated_at TIMESTAMP WITH TIME ZONE,
	released_at TIMESTAMP WITH TIME ZONE,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT fk_billing_seat_allocation_membership FOREIGN KEY(tenant_id, membership_id) REFERENCES memberships (tenant_id, id),
	CONSTRAINT fk_billing_seat_allocation_invitation FOREIGN KEY(tenant_id, invitation_id) REFERENCES workspace_invitations (tenant_id, id),
	CONSTRAINT ck_billing_seat_allocation_target CHECK ((membership_id IS NOT NULL AND invitation_id IS NULL) OR (membership_id IS NULL AND invitation_id IS NOT NULL)),
	CONSTRAINT ck_billing_seat_allocation_state CHECK (state IN ('reserved','allocated','released')),
	CONSTRAINT ck_billing_seat_allocation_dates CHECK ((state='reserved' AND reserved_at IS NOT NULL AND isfinite(reserved_at) AND reservation_expires_at IS NOT NULL AND isfinite(reservation_expires_at) AND reservation_expires_at > reserved_at AND reservation_expires_at <= reserved_at + interval '30 days' AND allocated_at IS NULL AND released_at IS NULL) OR (state='allocated' AND reservation_expires_at IS NULL AND allocated_at IS NOT NULL AND isfinite(allocated_at) AND released_at IS NULL) OR (state='released' AND reservation_expires_at IS NULL AND released_at IS NOT NULL AND isfinite(released_at))),
	CONSTRAINT ck_billing_seat_allocation_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """CREATE TABLE billing_changes (
	id UUID NOT NULL,
	tenant_id UUID NOT NULL,
	subscription_id UUID NOT NULL,
	control_version BIGINT NOT NULL,
	actor_user_id UUID,
	actor_membership_id UUID,
	actor_session_id UUID,
	actor_key_id UUID,
	action TEXT NOT NULL,
	idempotency_key VARCHAR(128) NOT NULL,
	request_hash VARCHAR(64) NOT NULL,
	response_snapshot JSONB NOT NULL,
	occurred_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	synthetic BOOLEAN DEFAULT true NOT NULL,
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_billing_change_idempotency UNIQUE (tenant_id, action, idempotency_key),
	CONSTRAINT fk_billing_change_subscription FOREIGN KEY(tenant_id, subscription_id) REFERENCES billing_subscriptions (tenant_id, id),
	CONSTRAINT ck_billing_change_request CHECK (control_version > 0 AND length(action) BETWEEN 1 AND 96 AND length(idempotency_key) BETWEEN 1 AND 128 AND request_hash ~ '^[0-9a-f]{64}$'),
	CONSTRAINT ck_billing_change_response CHECK (jsonb_typeof(response_snapshot)='object' AND pg_column_size(response_snapshot) <= 65536),
	CONSTRAINT ck_billing_change_synthetic CHECK (synthetic),
	FOREIGN KEY(tenant_id) REFERENCES workspaces (id)
)""",
    """ALTER TABLE billing_subscriptions ADD CONSTRAINT fk_billing_subscription_current_period FOREIGN KEY(tenant_id, id, current_period_id) REFERENCES billing_periods (tenant_id, subscription_id, id) DEFERRABLE INITIALLY DEFERRED""",
    """CREATE INDEX ix_billing_period_subscription ON billing_periods (tenant_id, subscription_id, begins_at)""",
    """CREATE INDEX ix_billing_account_allocation_state ON billing_account_allocations (tenant_id, state, reservation_expires_at)""",
    """CREATE INDEX ix_billing_seat_allocation_state ON billing_seat_allocations (tenant_id, state, reservation_expires_at)""",
    """CREATE UNIQUE INDEX uq_billing_seat_active_invitation ON billing_seat_allocations (tenant_id, invitation_id) WHERE invitation_id IS NOT NULL AND state <> 'released'""",
    """CREATE UNIQUE INDEX uq_billing_seat_active_member ON billing_seat_allocations (tenant_id, membership_id) WHERE membership_id IS NOT NULL AND state <> 'released'""",
)


def upgrade():
    role = context.config.get_main_option("runtime_role", "messenger_runtime")
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", role):
        raise ValueError("unsafe runtime role identifier")
    # Stopped writers and one transaction give a stable old-counter snapshot.
    op.execute(sa.text("LOCK TABLE workspaces, messenger_accounts, memberships, workspace_invitations, "
        "workspace_quotas, usage_ledger IN ACCESS EXCLUSIVE MODE"))
    op.execute(sa.text("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM workspaces workspace WHERE
            (SELECT count(*) FROM messenger_accounts account WHERE account.tenant_id=workspace.id)>1000 OR
            ((SELECT count(*) FROM memberships member WHERE member.tenant_id=workspace.id
                AND member.revoked_at IS NULL AND member.role IN ('owner','admin','supervisor','operator'))+
             (SELECT count(*) FROM workspace_invitations invitation WHERE invitation.tenant_id=workspace.id
                AND invitation.used_at IS NULL AND invitation.revoked_at IS NULL AND invitation.expires_at>now()
                AND invitation.role IN ('owner','admin','supervisor','operator')))>1000) THEN
            RAISE EXCEPTION 'Synthetic migration resource cap exceeded; explicit owner plan required';
        END IF;
    END $$"""))
    op.create_unique_constraint("uq_invitation_tenant_id", "workspace_invitations", ["tenant_id", "id"])
    for statement in SCHEMA_SQL:
        op.execute(sa.text(statement))

    # Immutable local fixtures, precision2 integer minor units. These numbers are
    # intentionally synthetic and do not express a commercial price or tax rule.
    op.execute(sa.text("""INSERT INTO billing_plan_versions
        (id,code,version,name,included_account_slots,included_operator_seats,send_limit,
         storage_bytes_limit,trial_days,period_days,effective_from,synthetic)
        VALUES
        ('00000000-0000-4000-8000-000000000100','legacy_synthetic',1,'Synthetic legacy preservation',2,3,0,10485760,30,30,'2026-10-11T00:00:00Z',true),
        ('00000000-0000-4000-8000-000000000101','basic',1,'Synthetic demo Basic',2,3,10000,10485760,7,30,'2026-10-11T00:00:00Z',true),
        ('00000000-0000-4000-8000-000000000102','team',1,'Synthetic demo Team',10,10,100000,104857600,7,30,'2026-10-11T00:00:00Z',true)"""))
    op.execute(sa.text("""INSERT INTO billing_prices
        (id,plan_version_id,currency,precision,base_amount_minor,extra_slot_amount_minor,
         extra_seat_amount_minor,effective_from,synthetic)
        VALUES
        ('00000000-0000-4000-8000-000000000201','00000000-0000-4000-8000-000000000101','RUB',2,10000,1000,500,'2026-10-11T00:00:00Z',true),
        ('00000000-0000-4000-8000-000000000202','00000000-0000-4000-8000-000000000101','USD',2,1000,100,50,'2026-10-11T00:00:00Z',true),
        ('00000000-0000-4000-8000-000000000203','00000000-0000-4000-8000-000000000102','RUB',2,50000,1000,500,'2026-10-11T00:00:00Z',true),
        ('00000000-0000-4000-8000-000000000204','00000000-0000-4000-8000-000000000102','USD',2,5000,100,50,'2026-10-11T00:00:00Z',true)"""))
    op.execute(sa.text("""CREATE FUNCTION billing_catalog_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'Billing catalog versions are immutable' USING ERRCODE='23514';
        END $$"""))
    for table in ("billing_plan_versions", "billing_prices"):
        op.execute(sa.text(f'CREATE TRIGGER billing_catalog_immutable BEFORE UPDATE OR DELETE ON "{table}" '
            'FOR EACH ROW EXECUTE FUNCTION billing_catalog_immutable()'))
        op.execute(sa.text(f'GRANT SELECT ON "{table}" TO "{role}"'))

    # Every old workspace gets its own bounded30day synthetic period. No invoice
    # or provider/payment object is created and no paid entitlement is inferred.
    op.execute(sa.text("""INSERT INTO billing_subscriptions
        (id,tenant_id,plan_version_id,current_period_id,billing_mode,state,
         account_slot_limit,operator_seat_limit,storage_bytes_limit,synthetic)
        SELECT gen_random_uuid(),workspace.id,'00000000-0000-4000-8000-000000000100',gen_random_uuid(),
            'legacy_synthetic','active',
            greatest(2,(SELECT count(*) FROM messenger_accounts account WHERE account.tenant_id=workspace.id)),
            greatest(3,(SELECT count(*) FROM memberships member WHERE member.tenant_id=workspace.id
                AND member.revoked_at IS NULL AND member.role IN ('owner','admin','supervisor','operator'))+
             (SELECT count(*) FROM workspace_invitations invitation WHERE invitation.tenant_id=workspace.id
                AND invitation.used_at IS NULL AND invitation.revoked_at IS NULL AND invitation.expires_at>now()
                AND invitation.role IN ('owner','admin','supervisor','operator'))),10485760,true
        FROM workspaces workspace"""))
    op.execute(sa.text("""INSERT INTO billing_periods
        (id,tenant_id,subscription_id,kind,begins_at,ends_at,send_limit,reserved,committed,synthetic)
        SELECT subscription.current_period_id,subscription.tenant_id,subscription.id,'legacy_synthetic',
            now(),now()+interval '30 days',coalesce(quota.send_limit,0),coalesce(quota.reserved,0),
            coalesce(quota.committed,0),true FROM billing_subscriptions subscription
        LEFT JOIN workspace_quotas quota ON quota.tenant_id=subscription.tenant_id"""))
    op.add_column("workspace_quotas", sa.Column("current_billing_period_id", sa.UUID))
    op.add_column("usage_ledger", sa.Column("billing_period_id", sa.UUID))
    op.execute(sa.text("""UPDATE workspace_quotas quota SET current_billing_period_id=subscription.current_period_id
        FROM billing_subscriptions subscription WHERE subscription.tenant_id=quota.tenant_id"""))
    op.execute(sa.text("""INSERT INTO workspace_quotas
        (tenant_id,send_limit,reserved,committed,current_billing_period_id)
        SELECT subscription.tenant_id,period.send_limit,period.reserved,period.committed,period.id
        FROM billing_subscriptions subscription JOIN billing_periods period ON period.id=subscription.current_period_id
        WHERE NOT EXISTS (SELECT 1 FROM workspace_quotas quota WHERE quota.tenant_id=subscription.tenant_id)"""))
    op.execute(sa.text("""UPDATE usage_ledger usage SET billing_period_id=subscription.current_period_id
        FROM billing_subscriptions subscription WHERE subscription.tenant_id=usage.tenant_id"""))
    op.alter_column("workspace_quotas", "current_billing_period_id", nullable=False)
    op.alter_column("usage_ledger", "billing_period_id", nullable=False)
    op.create_foreign_key("fk_workspace_quota_billing_period", "workspace_quotas", "billing_periods",
        ["tenant_id", "current_billing_period_id"], ["tenant_id", "id"])
    op.create_foreign_key("fk_usage_billing_period", "usage_ledger", "billing_periods",
        ["tenant_id", "billing_period_id"], ["tenant_id", "id"])
    # Installed only after legacy linkage; future outcome updates retain the
    # original period, including late results after a renewal.
    op.execute(sa.text("""CREATE FUNCTION usage_billing_period_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.billing_period_id IS DISTINCT FROM OLD.billing_period_id THEN
                RAISE EXCEPTION 'Usage billing period is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER usage_billing_period_immutable BEFORE UPDATE ON usage_ledger "
        "FOR EACH ROW EXECUTE FUNCTION usage_billing_period_immutable()"))
    op.execute(sa.text("""INSERT INTO billing_account_allocations
        (id,tenant_id,account_id,state,allocated_at,synthetic)
        SELECT gen_random_uuid(),tenant_id,id,'allocated',now(),true FROM messenger_accounts"""))
    op.execute(sa.text("""INSERT INTO billing_seat_allocations
        (id,tenant_id,membership_id,state,allocated_at,synthetic)
        SELECT gen_random_uuid(),tenant_id,id,'allocated',now(),true FROM memberships
        WHERE revoked_at IS NULL AND role IN ('owner','admin','supervisor','operator')"""))
    op.execute(sa.text("""INSERT INTO billing_seat_allocations
        (id,tenant_id,invitation_id,state,reserved_at,reservation_expires_at,synthetic)
        SELECT gen_random_uuid(),tenant_id,id,'reserved',now(),least(expires_at,now()+interval '30 days'),true
        FROM workspace_invitations WHERE used_at IS NULL AND revoked_at IS NULL AND expires_at>now()
          AND role IN ('owner','admin','supervisor','operator')"""))
    # Validate and flush deferred subscription references before ALTER enables
    # RLS. PostgreSQL forbids ALTER while deferred trigger events are pending.
    op.execute(sa.text("SET CONSTRAINTS fk_billing_subscription_current_period IMMEDIATE"))
    predicate = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
    op.execute(sa.text("""CREATE FUNCTION billing_change_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'Billing operation evidence is append-only' USING ERRCODE='23514';
        END $$"""))
    op.execute(sa.text("CREATE TRIGGER billing_change_immutable BEFORE UPDATE OR DELETE ON billing_changes "
        "FOR EACH ROW EXECUTE FUNCTION billing_change_immutable()"))
    for table in ("billing_subscriptions", "billing_periods", "billing_account_allocations",
                  "billing_seat_allocations", "billing_changes"):
        op.execute(sa.text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        op.execute(sa.text(f'CREATE POLICY tenant_boundary ON "{table}" USING ({predicate}) WITH CHECK ({predicate})'))
        permissions = "SELECT, INSERT" if table == "billing_changes" else "SELECT, INSERT, UPDATE, DELETE"
        op.execute(sa.text(f'GRANT {permissions} ON "{table}" TO "{role}"'))


def downgrade():
    raise RuntimeError("Destructive downgrade disabled; use a separately verified backup")
