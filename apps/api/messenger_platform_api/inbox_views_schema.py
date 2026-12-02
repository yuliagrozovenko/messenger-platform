"""Additive Inbox storage on either supported core schema checkpoint."""
import re

from sqlalchemy.ext.asyncio import create_async_engine

SCHEMA = "messenger_inbox_views"
TABLE = f"{SCHEMA}.saved_views"
FAVORITES = f"{SCHEMA}.favorites"
FOLLOWS = f"{SCHEMA}.conversation_follows"
FOLLOW_MAIL = f"{SCHEMA}.follow_mail_preferences"
CONTACT_PROFILES = f"{SCHEMA}.contact_profiles"
CONTACT_SEGMENTS = f"{SCHEMA}.contact_segments"
CONTACT_CONSENTS = f"{SCHEMA}.contact_campaign_consents"
CAMPAIGNS = f"{SCHEMA}.contact_campaigns"
CAMPAIGN_SENDS = f"{SCHEMA}.contact_campaign_sends"
PRIORITIES = f"{SCHEMA}.conversation_priorities"
SNOOZES = f"{SCHEMA}.conversation_snoozes"
CONTACT_LINKS = f"{SCHEMA}.conversation_contact_links"
MERGES = f"{SCHEMA}.conversation_merges"
TRANSFERS = f"{SCHEMA}.conversation_transfers"
TEAMS = f"{SCHEMA}.routing_teams"
TEAM_MEMBERS = f"{SCHEMA}.routing_team_members"
TEAM_ASSIGNMENTS = f"{SCHEMA}.conversation_team_assignments"
ROUTING_SETTINGS = f"{SCHEMA}.routing_settings"
ROUTING_OPERATORS = f"{SCHEMA}.routing_operators"
WORKING_CALENDARS = f"{SCHEMA}.working_calendars"
FIRST_REPLY_POLICIES = f"{SCHEMA}.first_reply_policies"
FIRST_REPLY_CLOCKS = f"{SCHEMA}.conversation_first_replies"
ESCALATION_POLICIES = f"{SCHEMA}.first_reply_escalation_policies"
ESCALATIONS = f"{SCHEMA}.first_reply_escalations"
RULE_SETS = f"{SCHEMA}.routing_rule_sets"
RULE_HITS = f"{SCHEMA}.conversation_routing_rules"
AUTO_REPLY_POLICIES = f"{SCHEMA}.auto_reply_policies"
AUTO_REPLY_SENDS = f"{SCHEMA}.auto_reply_sends"
WEB_CHAT_SITES = f"{SCHEMA}.web_chat_sites"
WEB_CHAT_SESSIONS = f"{SCHEMA}.web_chat_sessions"
WEB_CHAT_REQUESTS = f"{SCHEMA}.web_chat_requests"
WEB_CHAT_FEEDBACK = f"{SCHEMA}.web_chat_feedback_settings"
WEB_CHAT_RATINGS = f"{SCHEMA}.web_chat_ratings"
HELP_ARTICLES = f"{SCHEMA}.help_articles"


async def install(url: str, runtime_role: str) -> None:
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", runtime_role):
        raise ValueError("invalid_runtime_role")
    engine = create_async_engine(url, hide_parameters=True)
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql("SELECT pg_advisory_xact_lock(1795636284, 1)")
            revisions = (await connection.exec_driver_sql("SELECT version_num FROM public.alembic_version")).scalars().all()
            if revisions not in (["0030"], ["0031"]):
                raise ValueError("saved_views_requires_core_checkpoint")
            await connection.exec_driver_sql(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
            exists = (await connection.exec_driver_sql(f"SELECT to_regclass('{TABLE}') IS NOT NULL")).scalar_one()
            if not exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {TABLE} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        membership_id uuid,
                        membership_generation bigint,
                        name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
                        queue text NOT NULL CHECK (queue IN ('all', 'mine', 'unassigned')),
                        status text CHECK (status IN ('open', 'resolved')),
                        sort text NOT NULL CHECK (sort IN ('newest', 'oldest')),
                        unread boolean NOT NULL,
                        needs_reply boolean NOT NULL,
                        label_id uuid,
                        PRIMARY KEY (tenant_id, account_id, id),
                        CHECK ((membership_id IS NULL AND membership_generation IS NULL)
                            OR (membership_id IS NOT NULL AND membership_generation IS NOT NULL AND membership_generation > 0)),
                        FOREIGN KEY (tenant_id, account_id) REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, membership_id) REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, label_id) REFERENCES public.inbox_labels (tenant_id, account_id, id)
                            ON DELETE SET NULL (label_id)
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {TABLE} FORCE ROW LEVEL SECURITY")
                tenant = "NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                account = "NULLIF(current_setting('app.saved_view_account', true), '')::uuid"
                member = "NULLIF(current_setting('app.saved_view_member', true), '')::uuid"
                generation = "NULLIF(current_setting('app.saved_view_generation', true), '')::bigint"
                manager = "current_setting('app.saved_view_manager', true) = 'true'"
                base = f"tenant_id = {tenant} AND account_id = {account}"
                personal = f"membership_id = {member} AND membership_generation = {generation}"
                visible = f"{base} AND (membership_id IS NULL OR ({personal}))"
                writable = f"{base} AND ((membership_id IS NULL AND {manager}) OR ({personal}))"
                await connection.exec_driver_sql(f"CREATE POLICY read_views ON {TABLE} FOR SELECT USING ({visible})")
                await connection.exec_driver_sql(f"CREATE POLICY add_views ON {TABLE} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(f"CREATE POLICY delete_views ON {TABLE} FOR DELETE USING ({writable})")
                await connection.exec_driver_sql(f'GRANT USAGE ON SCHEMA {SCHEMA} TO "{runtime_role}"')
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, DELETE ON {TABLE} TO "{runtime_role}"')
            personal_scope = """tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                AND account_id = NULLIF(current_setting('app.saved_view_account', true), '')::uuid
                AND membership_id = NULLIF(current_setting('app.saved_view_member', true), '')::uuid
                AND membership_generation = NULLIF(current_setting('app.saved_view_generation', true), '')::bigint"""
            favorites_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{FAVORITES}') IS NOT NULL")).scalar_one()
            if not favorites_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {FAVORITES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        membership_id uuid NOT NULL,
                        membership_generation bigint NOT NULL CHECK (membership_generation > 0),
                        conversation_id uuid NOT NULL,
                        PRIMARY KEY (tenant_id, account_id, membership_id, membership_generation, conversation_id),
                        FOREIGN KEY (tenant_id, membership_id) REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {FAVORITES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {FAVORITES} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY personal_favorites ON {FAVORITES} USING ({personal_scope}) WITH CHECK ({personal_scope})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, DELETE ON {FAVORITES} TO "{runtime_role}"')
            follows_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{FOLLOWS}') IS NOT NULL")).scalar_one()
            if not follows_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {FOLLOWS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        membership_id uuid NOT NULL,
                        membership_generation bigint NOT NULL CHECK (membership_generation > 0),
                        conversation_id uuid NOT NULL,
                        after_inbound_sequence bigint NOT NULL CHECK (after_inbound_sequence >= 0),
                        PRIMARY KEY (tenant_id, account_id, membership_id, membership_generation, conversation_id),
                        FOREIGN KEY (tenant_id, membership_id) REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {FOLLOWS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {FOLLOWS} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY personal_follows ON {FOLLOWS} USING ({personal_scope}) WITH CHECK ({personal_scope})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, DELETE ON {FOLLOWS} TO "{runtime_role}"')
            mail_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{FOLLOW_MAIL}') IS NOT NULL")).scalar_one()
            if not mail_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {FOLLOW_MAIL} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        membership_id uuid NOT NULL,
                        membership_generation bigint NOT NULL CHECK (membership_generation > 0),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        enabled boolean NOT NULL,
                        recipient_ciphertext text CHECK (char_length(recipient_ciphertext) BETWEEN 1 AND 8192),
                        locale text NOT NULL CHECK (locale IN ('ru', 'en')),
                        last_sequence bigint NOT NULL CHECK (last_sequence >= 0),
                        due_at timestamptz NOT NULL,
                        last_delivered_at timestamptz,
                        mail_id uuid,
                        target_sequence bigint CHECK (target_sequence > last_sequence),
                        attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 6),
                        claim_id uuid,
                        claim_expires_at timestamptz,
                        PRIMARY KEY (tenant_id, account_id, membership_id, membership_generation),
                        FOREIGN KEY (tenant_id, membership_id) REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        CHECK (enabled = (recipient_ciphertext IS NOT NULL)),
                        CHECK ((mail_id IS NULL) = (target_sequence IS NULL)),
                        CHECK ((claim_id IS NULL) = (claim_expires_at IS NULL)),
                        CHECK (mail_id IS NOT NULL OR (claim_id IS NULL AND attempts = 0)),
                        CHECK (enabled OR mail_id IS NULL)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_follow_mail_due ON {FOLLOW_MAIL} (tenant_id, due_at, account_id, membership_id)
                    WHERE enabled
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {FOLLOW_MAIL} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {FOLLOW_MAIL} FORCE ROW LEVEL SECURITY")
                worker_scope = """tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND current_setting('app.follow_mail_worker', true) = 'true'"""
                await connection.exec_driver_sql(f"""
                    CREATE POLICY follow_mail_read ON {FOLLOW_MAIL} FOR SELECT USING (({personal_scope}) OR ({worker_scope}))
                """)
                await connection.exec_driver_sql(f"""
                    CREATE POLICY follow_mail_add ON {FOLLOW_MAIL} FOR INSERT WITH CHECK ({personal_scope})
                """)
                await connection.exec_driver_sql(f"""
                    CREATE POLICY follow_mail_update ON {FOLLOW_MAIL} FOR UPDATE
                    USING (({personal_scope}) OR ({worker_scope})) WITH CHECK (({personal_scope}) OR ({worker_scope}))
                """)
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {FOLLOW_MAIL} TO "{runtime_role}"')
            profiles_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{CONTACT_PROFILES}') IS NOT NULL")).scalar_one()
            if not profiles_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CONTACT_PROFILES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        contact_id uuid NOT NULL,
                        name text NOT NULL CHECK (char_length(name) <= 120),
                        organization text NOT NULL CHECK (char_length(organization) <= 120),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, contact_id),
                        FOREIGN KEY (tenant_id, account_id, contact_id)
                            REFERENCES public.contacts (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_PROFILES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_PROFILES} FORCE ROW LEVEL SECURITY")
                scope = """tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND account_id = NULLIF(current_setting('app.saved_view_account', true), '')::uuid"""
                manage = f"{scope} AND current_setting('app.saved_view_manager', true) = 'true'"
                await connection.exec_driver_sql(
                    f"CREATE POLICY read_contact_profile ON {CONTACT_PROFILES} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY add_contact_profile ON {CONTACT_PROFILES} FOR INSERT WITH CHECK ({manage})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY update_contact_profile ON {CONTACT_PROFILES} FOR UPDATE USING ({manage}) WITH CHECK ({manage})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {CONTACT_PROFILES} TO "{runtime_role}"')
            attributes_exist = (await connection.exec_driver_sql(f"""
                SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                    WHERE attrelid='{CONTACT_PROFILES}'::regclass
                    AND attname='attributes' AND NOT attisdropped)
            """)).scalar_one()
            if not attributes_exist:
                await connection.exec_driver_sql(f"""
                    ALTER TABLE {CONTACT_PROFILES}
                    ADD COLUMN attributes jsonb NOT NULL DEFAULT '[]'::jsonb
                    CHECK (CASE WHEN jsonb_typeof(attributes) = 'array'
                        THEN jsonb_array_length(attributes) <= 8 ELSE false END)
                """)
            segments_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{CONTACT_SEGMENTS}') IS NOT NULL")).scalar_one()
            if not segments_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CONTACT_SEGMENTS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
                        filters jsonb NOT NULL CHECK (jsonb_typeof(filters)='object' AND pg_column_size(filters)<=2048),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        archived_at timestamptz,
                        updated_at timestamptz NOT NULL,
                        PRIMARY KEY (tenant_id, account_id, id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE UNIQUE INDEX uq_live_contact_segment_name ON {CONTACT_SEGMENTS} (tenant_id, account_id, lower(name))
                    WHERE archived_at IS NULL
                """)
                segment_scope = """tenant_id=NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND account_id=NULLIF(current_setting('app.contact_segment_account', true), '')::uuid"""
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_SEGMENTS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_SEGMENTS} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY segment_scope ON {CONTACT_SEGMENTS} USING ({segment_scope}) WITH CHECK ({segment_scope})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {CONTACT_SEGMENTS} TO "{runtime_role}"')
            consents_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{CONTACT_CONSENTS}') IS NOT NULL")).scalar_one()
            if not consents_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CONTACT_CONSENTS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        contact_id uuid NOT NULL,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        status text NOT NULL CHECK (status IN ('granted', 'withdrawn')),
                        source text CHECK (source IN ('conversation', 'form', 'written')),
                        reference text CHECK (char_length(btrim(reference)) BETWEEN 1 AND 200),
                        recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
                        actor_membership_id uuid NOT NULL,
                        actor_user_id uuid NOT NULL,
                        synthetic boolean NOT NULL,
                        CHECK (status<>'granted' OR (source IS NOT NULL AND reference IS NOT NULL)),
                        PRIMARY KEY (tenant_id, account_id, contact_id, version),
                        FOREIGN KEY (tenant_id, account_id, contact_id)
                            REFERENCES public.contacts (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id)
                            REFERENCES public.memberships (tenant_id, id, user_id)
                    )
                """)
                consent_scope = """tenant_id=NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND account_id=NULLIF(current_setting('app.contact_consent_account', true), '')::uuid"""
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_CONSENTS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_CONSENTS} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY consent_read ON {CONTACT_CONSENTS} FOR SELECT USING ({consent_scope})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY consent_append ON {CONTACT_CONSENTS} FOR INSERT WITH CHECK ({consent_scope})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {CONTACT_CONSENTS} TO "{runtime_role}"')
            priorities_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{PRIORITIES}') IS NOT NULL")).scalar_one()
            if not priorities_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {PRIORITIES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        priority text NOT NULL CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {PRIORITIES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {PRIORITIES} FORCE ROW LEVEL SECURITY")
                scope = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{scope}
                    AND account_id = NULLIF(current_setting('app.conversation_priority_account', true), '')::uuid"""
                await connection.exec_driver_sql(
                    f"CREATE POLICY read_priority ON {PRIORITIES} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY add_priority ON {PRIORITIES} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY update_priority ON {PRIORITIES} FOR UPDATE USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {PRIORITIES} TO "{runtime_role}"')
            snooze_filter_exists = (await connection.exec_driver_sql(f"""
                SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                    WHERE attrelid='{TABLE}'::regclass
                    AND attname='snoozed' AND NOT attisdropped)
            """)).scalar_one()
            if not snooze_filter_exists:
                await connection.exec_driver_sql(f"ALTER TABLE {TABLE} ADD COLUMN snoozed boolean NOT NULL DEFAULT false")
            snoozes_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{SNOOZES}') IS NOT NULL")).scalar_one()
            if not snoozes_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {SNOOZES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        wake_at timestamptz,
                        inbound_sequence bigint NOT NULL CHECK (inbound_sequence >= 0),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {SNOOZES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {SNOOZES} FORCE ROW LEVEL SECURITY")
                scope = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{scope}
                    AND account_id = NULLIF(current_setting('app.conversation_snooze_account', true), '')::uuid"""
                await connection.exec_driver_sql(
                    f"CREATE POLICY read_snooze ON {SNOOZES} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY add_snooze ON {SNOOZES} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY update_snooze ON {SNOOZES} FOR UPDATE USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {SNOOZES} TO "{runtime_role}"')
            links_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{CONTACT_LINKS}') IS NOT NULL")).scalar_one()
            if not links_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CONTACT_LINKS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        contact_id uuid,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, contact_id)
                            REFERENCES public.contacts (tenant_id, account_id, id) ON DELETE SET NULL (contact_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_inbox_contact_links ON {CONTACT_LINKS} (tenant_id, account_id, contact_id)
                    WHERE contact_id IS NOT NULL
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_LINKS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {CONTACT_LINKS} FORCE ROW LEVEL SECURITY")
                scope = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{scope}
                    AND account_id = NULLIF(current_setting('app.conversation_contact_link_account', true), '')::uuid"""
                await connection.exec_driver_sql(
                    f"CREATE POLICY read_contact_link ON {CONTACT_LINKS} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY add_contact_link ON {CONTACT_LINKS} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY update_contact_link ON {CONTACT_LINKS} "
                    f"FOR UPDATE USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {CONTACT_LINKS} TO "{runtime_role}"')
            merges_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{MERGES}') IS NOT NULL")).scalar_one()
            if not merges_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {MERGES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        source_id uuid NOT NULL,
                        target_id uuid NOT NULL,
                        source_version bigint NOT NULL CHECK (source_version > 0),
                        source_inbound_sequence bigint NOT NULL CHECK (source_inbound_sequence >= 0),
                        target_version bigint NOT NULL CHECK (target_version > 0),
                        actor_user_id uuid NOT NULL,
                        actor_membership_id uuid NOT NULL,
                        merged_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                        released_at timestamptz,
                        release_reason text,
                        PRIMARY KEY (tenant_id, account_id, id),
                        CHECK (source_id <> target_id),
                        CHECK ((released_at IS NULL AND release_reason IS NULL) OR
                            (released_at IS NOT NULL AND release_reason IS NOT NULL
                                AND release_reason IN ('reopened', 'incoming'))),
                        FOREIGN KEY (tenant_id, account_id, source_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, target_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id)
                            REFERENCES public.memberships (tenant_id, id, user_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE UNIQUE INDEX uq_live_merge_source ON {MERGES} (tenant_id, account_id, source_id)
                    WHERE released_at IS NULL
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_live_merge_target ON {MERGES} (tenant_id, account_id, target_id, merged_at, id)
                    WHERE released_at IS NULL
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {MERGES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {MERGES} FORCE ROW LEVEL SECURITY")
                scope = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{scope}
                    AND account_id = NULLIF(current_setting('app.conversation_merge_account', true), '')::uuid"""
                await connection.exec_driver_sql(f"CREATE POLICY read_merge ON {MERGES} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(f"CREATE POLICY add_merge ON {MERGES} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(f"""
                    CREATE POLICY release_merge ON {MERGES} FOR UPDATE
                    USING ({writable} AND released_at IS NULL) WITH CHECK ({writable} AND released_at IS NOT NULL)
                """)
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {MERGES} TO "{runtime_role}"')
                await connection.exec_driver_sql(
                    f'GRANT UPDATE (released_at, release_reason) ON {MERGES} TO "{runtime_role}"')
            transfers_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{TRANSFERS}') IS NOT NULL")).scalar_one()
            if not transfers_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {TRANSFERS} (
                        tenant_id uuid NOT NULL,
                        source_account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        source_id uuid NOT NULL,
                        target_account_id uuid NOT NULL,
                        target_id uuid NOT NULL,
                        source_version bigint NOT NULL CHECK (source_version > 0),
                        source_inbound_sequence bigint NOT NULL CHECK (source_inbound_sequence >= 0),
                        target_version bigint NOT NULL CHECK (target_version > 0),
                        actor_user_id uuid NOT NULL,
                        actor_membership_id uuid NOT NULL,
                        transferred_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                        released_at timestamptz,
                        release_reason text,
                        PRIMARY KEY (tenant_id, source_account_id, id),
                        CHECK (source_account_id <> target_account_id),
                        CHECK ((released_at IS NULL AND release_reason IS NULL) OR
                            (released_at IS NOT NULL AND release_reason IS NOT NULL
                                AND release_reason IN ('reopened', 'incoming'))),
                        FOREIGN KEY (tenant_id, source_account_id, source_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, target_account_id, target_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, actor_membership_id, actor_user_id)
                            REFERENCES public.memberships (tenant_id, id, user_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE UNIQUE INDEX uq_live_transfer_source ON {TRANSFERS} (tenant_id, source_account_id, source_id)
                    WHERE released_at IS NULL
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_live_transfer_target ON {TRANSFERS} (tenant_id, target_account_id, target_id)
                    WHERE released_at IS NULL
                """)
                await connection.exec_driver_sql(f"ALTER TABLE {TRANSFERS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {TRANSFERS} FORCE ROW LEVEL SECURITY")
                scope = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{scope}
                    AND source_account_id = NULLIF(current_setting('app.conversation_transfer_source', true), '')::uuid"""
                target_scope = """target_account_id =
                    NULLIF(current_setting('app.conversation_transfer_target', true), '')::uuid"""
                await connection.exec_driver_sql(f"CREATE POLICY read_transfer ON {TRANSFERS} FOR SELECT USING ({scope})")
                await connection.exec_driver_sql(f"""
                    CREATE POLICY add_transfer ON {TRANSFERS} FOR INSERT WITH CHECK ({writable} AND {target_scope})
                """)
                await connection.exec_driver_sql(f"""
                    CREATE POLICY release_transfer ON {TRANSFERS} FOR UPDATE
                    USING ({writable} AND released_at IS NULL) WITH CHECK ({writable} AND released_at IS NOT NULL)
                """)
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {TRANSFERS} TO "{runtime_role}"')
                await connection.exec_driver_sql(
                    f'GRANT UPDATE (released_at, release_reason) ON {TRANSFERS} TO "{runtime_role}"')
            teams_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{TEAMS}') IS NOT NULL")).scalar_one()
            if not teams_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {TEAMS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
                        archived boolean NOT NULL DEFAULT false,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                        PRIMARY KEY (tenant_id, account_id, id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE UNIQUE INDEX uq_routing_team_name ON {TEAMS} (tenant_id, account_id, lower(name))
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {TEAM_MEMBERS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        team_id uuid NOT NULL,
                        membership_id uuid NOT NULL,
                        membership_generation bigint NOT NULL CHECK (membership_generation > 0),
                        PRIMARY KEY (tenant_id, account_id, team_id, membership_id),
                        FOREIGN KEY (tenant_id, account_id, team_id)
                            REFERENCES {TEAMS} (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, membership_id)
                            REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {TEAM_ASSIGNMENTS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        team_id uuid,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, team_id)
                            REFERENCES {TEAMS} (tenant_id, account_id, id) ON DELETE SET NULL (team_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_inbox_team_assignment ON {TEAM_ASSIGNMENTS} (tenant_id, account_id, team_id)
                    WHERE team_id IS NOT NULL
                """)
                for resource, permission in (
                    (TEAMS, "SELECT, INSERT, UPDATE"), (TEAM_MEMBERS, "SELECT, INSERT, DELETE"),
                    (TEAM_ASSIGNMENTS, "SELECT, INSERT, UPDATE"),
                ):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                    write_scope = f"""{tenant}
                        AND account_id = NULLIF(current_setting('app.routing_team_account', true), '')::uuid"""
                    await connection.exec_driver_sql(f"CREATE POLICY routing_team_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY routing_team_insert ON {resource} FOR INSERT WITH CHECK ({write_scope})")
                    if resource == TEAM_MEMBERS:
                        await connection.exec_driver_sql(
                            f"CREATE POLICY routing_team_delete ON {resource} FOR DELETE USING ({write_scope})")
                    else:
                        await connection.exec_driver_sql(f"CREATE POLICY routing_team_update ON {resource} FOR UPDATE "
                                                        f"USING ({write_scope}) WITH CHECK ({write_scope})")
                    await connection.exec_driver_sql(f'GRANT {permission} ON {resource} TO "{runtime_role}"')
            team_view_exists = (await connection.exec_driver_sql(f"""
                SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_attribute
                    WHERE attrelid='{TABLE}'::regclass AND attname='team_id' AND NOT attisdropped)
            """)).scalar_one()
            if not team_view_exists:
                await connection.exec_driver_sql(f"""
                    ALTER TABLE {TABLE} ADD COLUMN team_id uuid,
                    ADD FOREIGN KEY (tenant_id, account_id, team_id)
                        REFERENCES {TEAMS} (tenant_id, account_id, id) ON DELETE SET NULL (team_id)
                """)
            routing_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{ROUTING_SETTINGS}') IS NOT NULL")).scalar_one()
            if not routing_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {ROUTING_SETTINGS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        enabled boolean NOT NULL,
                        default_team_id uuid,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, default_team_id)
                            REFERENCES {TEAMS} (tenant_id, account_id, id) ON DELETE SET NULL (default_team_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {ROUTING_OPERATORS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        membership_id uuid NOT NULL,
                        membership_generation bigint NOT NULL CHECK (membership_generation > 0),
                        available_until timestamptz,
                        capacity integer NOT NULL CHECK (capacity BETWEEN 1 AND 100),
                        last_assigned_at timestamptz,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id, membership_id, membership_generation),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, membership_id)
                            REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                account_scope = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.routing_team_account', true), '')::uuid"""
                member_scope = f"""{account_scope}
                    AND membership_id = NULLIF(current_setting('app.routing_operator_member', true), '')::uuid
                    AND membership_generation =
                        NULLIF(current_setting('app.routing_operator_generation', true), '')::bigint"""
                for resource, writable in ((ROUTING_SETTINGS, account_scope), (ROUTING_OPERATORS, member_scope)):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"CREATE POLICY routing_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY routing_add ON {resource} FOR INSERT WITH CHECK ({writable})")
                    await connection.exec_driver_sql(f"CREATE POLICY routing_update ON {resource} FOR UPDATE "
                                                    f"USING ({writable}) WITH CHECK ({writable})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {resource} TO "{runtime_role}"')
            calendar_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{WORKING_CALENDARS}') IS NOT NULL")).scalar_one()
            if not calendar_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WORKING_CALENDARS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        calendar jsonb NOT NULL CHECK (jsonb_typeof(calendar) = 'object'),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.inbox_calendar_account', true), '')::uuid"""
                await connection.exec_driver_sql(f"ALTER TABLE {WORKING_CALENDARS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {WORKING_CALENDARS} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY calendar_read ON {WORKING_CALENDARS} FOR SELECT USING ({tenant})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY calendar_add ON {WORKING_CALENDARS} FOR INSERT WITH CHECK ({writable})")
                await connection.exec_driver_sql(f"CREATE POLICY calendar_update ON {WORKING_CALENDARS} FOR UPDATE "
                                                f"USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {WORKING_CALENDARS} TO "{runtime_role}"')
            sla_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{FIRST_REPLY_CLOCKS}') IS NOT NULL")).scalar_one()
            if not sla_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {FIRST_REPLY_POLICIES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        working_minutes integer CHECK (working_minutes BETWEEN 1 AND 10080),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {FIRST_REPLY_CLOCKS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        inbound_sequence bigint NOT NULL CHECK (inbound_sequence > 0),
                        working_minutes integer NOT NULL CHECK (working_minutes BETWEEN 1 AND 10080),
                        policy_version bigint NOT NULL CHECK (policy_version > 0),
                        calendar_version bigint NOT NULL CHECK (calendar_version >= 0),
                        received_at timestamptz NOT NULL,
                        starts_at timestamptz NOT NULL,
                        due_at timestamptz NOT NULL,
                        answered_at timestamptz,
                        reply_message_id uuid,
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        CHECK (isfinite(received_at) AND isfinite(due_at) AND received_at <= starts_at AND starts_at < due_at),
                        CHECK ((answered_at IS NULL) = (reply_message_id IS NULL)
                            AND (answered_at IS NULL OR (isfinite(answered_at) AND answered_at >= received_at))),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_inbox_first_reply_due ON {FIRST_REPLY_CLOCKS} (tenant_id, account_id, due_at)
                    WHERE answered_at IS NULL
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.inbox_first_reply_account', true), '')::uuid"""
                for resource in (FIRST_REPLY_POLICIES, FIRST_REPLY_CLOCKS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY first_reply_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY first_reply_add ON {resource} FOR INSERT WITH CHECK ({writable})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"CREATE POLICY first_reply_policy_update ON {FIRST_REPLY_POLICIES} "
                                                f"FOR UPDATE USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f"CREATE POLICY first_reply_clock_update ON {FIRST_REPLY_CLOCKS} "
                    f"FOR UPDATE USING ({writable} AND answered_at IS NULL) "
                    f"WITH CHECK ({writable} AND answered_at IS NOT NULL)")
                await connection.exec_driver_sql(f'GRANT UPDATE ON {FIRST_REPLY_POLICIES} TO "{runtime_role}"')
                await connection.exec_driver_sql(
                    f'GRANT UPDATE (answered_at, reply_message_id) ON {FIRST_REPLY_CLOCKS} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"ALTER TABLE {TABLE} ADD COLUMN sla_overdue boolean NOT NULL DEFAULT false")
            escalations_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{ESCALATIONS}') IS NOT NULL")).scalar_one()
            if not escalations_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {ESCALATION_POLICIES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        team_id uuid,
                        delay_minutes integer NOT NULL CHECK (delay_minutes BETWEEN 0 AND 1440),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, team_id)
                            REFERENCES {TEAMS} (tenant_id, account_id, id) ON DELETE SET NULL (team_id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {ESCALATIONS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        team_id uuid NOT NULL,
                        team_name text NOT NULL CHECK (char_length(btrim(team_name)) BETWEEN 1 AND 80),
                        policy_version bigint NOT NULL CHECK (policy_version > 0),
                        escalated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES {FIRST_REPLY_CLOCKS} (tenant_id, account_id, conversation_id) ON DELETE CASCADE
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                writable = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.inbox_escalation_account', true), '')::uuid"""
                for resource in (ESCALATION_POLICIES, ESCALATIONS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"CREATE POLICY escalation_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(f"CREATE POLICY escalation_add ON {resource} FOR INSERT WITH CHECK ({writable})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"CREATE POLICY escalation_policy_update ON {ESCALATION_POLICIES} "
                                                f"FOR UPDATE USING ({writable}) WITH CHECK ({writable})")
                await connection.exec_driver_sql(f'GRANT UPDATE ON {ESCALATION_POLICIES} TO "{runtime_role}"')
            rules_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{RULE_SETS}') IS NOT NULL")).scalar_one()
            if not rules_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {RULE_SETS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        rules jsonb NOT NULL CHECK (jsonb_typeof(rules)='array' AND jsonb_array_length(rules)<=30),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {RULE_HITS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        rule_id uuid NOT NULL,
                        rule_name text NOT NULL CHECK (char_length(btrim(rule_name)) BETWEEN 1 AND 80),
                        rule_version bigint NOT NULL CHECK (rule_version > 0),
                        inbound_sequence bigint NOT NULL CHECK (inbound_sequence > 0),
                        team_name text CHECK (char_length(btrim(team_name)) BETWEEN 1 AND 80),
                        priority text CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
                        applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                        CHECK (team_name IS NOT NULL OR priority IS NOT NULL),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                scoped = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.inbox_routing_rule_account', true), '')::uuid"""
                for resource in (RULE_SETS, RULE_HITS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"CREATE POLICY rule_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(f"CREATE POLICY rule_add ON {resource} FOR INSERT WITH CHECK ({scoped})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"CREATE POLICY rule_set_update ON {RULE_SETS} "
                                                f"FOR UPDATE USING ({scoped}) WITH CHECK ({scoped})")
                await connection.exec_driver_sql(f'GRANT UPDATE ON {RULE_SETS} TO "{runtime_role}"')
            auto_reply_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{AUTO_REPLY_SENDS}') IS NOT NULL")).scalar_one()
            if not auto_reply_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {AUTO_REPLY_POLICIES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        enabled boolean NOT NULL,
                        schedule text NOT NULL CHECK (schedule IN ('always', 'outside')),
                        reply_text text CHECK (char_length(btrim(reply_text)) BETWEEN 1 AND 4000),
                        manager_id uuid NOT NULL,
                        manager_generation bigint NOT NULL CHECK (manager_generation > 0),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        CHECK (NOT enabled OR reply_text IS NOT NULL),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, manager_id)
                            REFERENCES public.memberships (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {AUTO_REPLY_SENDS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        inbound_id uuid NOT NULL,
                        outbound_id uuid NOT NULL,
                        account_generation integer NOT NULL CHECK (account_generation > 0),
                        policy_version bigint NOT NULL CHECK (policy_version > 0),
                        PRIMARY KEY (tenant_id, account_id, conversation_id),
                        UNIQUE (tenant_id, account_id, outbound_id),
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, inbound_id)
                            REFERENCES public.messages (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, outbound_id)
                            REFERENCES public.messages (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                scoped = f"""{tenant}
                    AND account_id = NULLIF(current_setting('app.inbox_auto_reply_account', true), '')::uuid"""
                for resource in (AUTO_REPLY_POLICIES, AUTO_REPLY_SENDS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"CREATE POLICY auto_reply_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY auto_reply_add ON {resource} FOR INSERT WITH CHECK ({scoped})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"CREATE POLICY auto_reply_policy_update ON {AUTO_REPLY_POLICIES} "
                                                f"FOR UPDATE USING ({scoped}) WITH CHECK ({scoped})")
                await connection.exec_driver_sql(f'GRANT UPDATE ON {AUTO_REPLY_POLICIES} TO "{runtime_role}"')
            web_chat_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{WEB_CHAT_SITES}') IS NOT NULL")).scalar_one()
            if not web_chat_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WEB_CHAT_SITES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        publication_id uuid,
                        generation integer NOT NULL CHECK (generation > 0),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        inbound_window timestamptz,
                        inbound_count integer NOT NULL DEFAULT 0 CHECK (inbound_count BETWEEN 0 AND 300),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WEB_CHAT_SESSIONS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        publication_id uuid NOT NULL,
                        verifier text NOT NULL CHECK (char_length(verifier)=64),
                        created_at timestamptz NOT NULL,
                        expires_at timestamptz NOT NULL CHECK (expires_at>created_at),
                        inbound_window timestamptz,
                        inbound_count integer NOT NULL DEFAULT 0 CHECK (inbound_count BETWEEN 0 AND 30),
                        PRIMARY KEY (tenant_id, account_id, id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES {WEB_CHAT_SITES} (tenant_id, account_id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_web_chat_session_window ON {WEB_CHAT_SESSIONS} (tenant_id, account_id, created_at)
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                scope = f"""{tenant}
                    AND account_id=NULLIF(current_setting('app.web_chat_account', true), '')::uuid"""
                for resource in (WEB_CHAT_SITES, WEB_CHAT_SESSIONS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"CREATE POLICY web_chat_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(f"CREATE POLICY web_chat_insert ON {resource} FOR INSERT WITH CHECK ({scope})")
                    await connection.exec_driver_sql(f"CREATE POLICY web_chat_update ON {resource} FOR UPDATE "
                                                f"USING ({scope}) WITH CHECK ({scope})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(
                    f"CREATE POLICY web_chat_delete ON {WEB_CHAT_SESSIONS} FOR DELETE USING ({scope})")
                await connection.exec_driver_sql(f'GRANT DELETE ON {WEB_CHAT_SESSIONS} TO "{runtime_role}"')
            requests_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{WEB_CHAT_REQUESTS}') IS NOT NULL")).scalar_one()
            if not requests_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WEB_CHAT_REQUESTS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        visitor_id uuid NOT NULL,
                        creation_key uuid NOT NULL,
                        PRIMARY KEY (tenant_id, account_id, id),
                        UNIQUE (tenant_id, account_id, visitor_id, creation_key),
                        FOREIGN KEY (tenant_id, account_id, visitor_id)
                            REFERENCES {WEB_CHAT_SESSIONS} (tenant_id, account_id, id) ON DELETE CASCADE,
                        CHECK (visitor_id <> id)
                    )
                """)
                tenant = "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                scope = f"{tenant} AND account_id=NULLIF(current_setting('app.web_chat_account', true), '')::uuid"
                await connection.exec_driver_sql(f"ALTER TABLE {WEB_CHAT_REQUESTS} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {WEB_CHAT_REQUESTS} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(
                    f"CREATE POLICY web_chat_request_read ON {WEB_CHAT_REQUESTS} FOR SELECT USING ({tenant})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY web_chat_request_insert ON {WEB_CHAT_REQUESTS} FOR INSERT WITH CHECK ({scope})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {WEB_CHAT_REQUESTS} TO "{runtime_role}"')
            feedback_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{WEB_CHAT_RATINGS}') IS NOT NULL")).scalar_one()
            if not feedback_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WEB_CHAT_FEEDBACK} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        enabled boolean NOT NULL,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        PRIMARY KEY (tenant_id, account_id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {WEB_CHAT_RATINGS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        conversation_id uuid NOT NULL,
                        inbound_sequence bigint NOT NULL CHECK (inbound_sequence > 0),
                        resolution_version bigint NOT NULL CHECK (resolution_version > 1),
                        score smallint NOT NULL CHECK (score BETWEEN 1 AND 5),
                        synthetic boolean NOT NULL,
                        submitted_at timestamptz NOT NULL DEFAULT statement_timestamp(),
                        PRIMARY KEY (tenant_id, account_id, conversation_id, inbound_sequence),
                        FOREIGN KEY (tenant_id, account_id, conversation_id, resolution_version)
                            REFERENCES public.conversation_changes (tenant_id, account_id, conversation_id, control_version)
                            ON DELETE CASCADE
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE INDEX ix_web_chat_rating_period ON {WEB_CHAT_RATINGS}
                        (tenant_id, account_id, synthetic, submitted_at)
                """)
                tenant = "tenant_id=NULLIF(current_setting('app.tenant_id', true), '')::uuid"
                for resource, setting in ((WEB_CHAT_FEEDBACK, "web_chat_feedback_account"),
                                          (WEB_CHAT_RATINGS, "web_chat_rating_account")):
                    scope = f"{tenant} AND account_id=NULLIF(current_setting('app.{setting}', true), '')::uuid"
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY feedback_read ON {resource} FOR SELECT USING ({tenant})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY feedback_insert ON {resource} FOR INSERT WITH CHECK ({scope})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                    if resource == WEB_CHAT_FEEDBACK:
                        await connection.exec_driver_sql(f"CREATE POLICY feedback_update ON {resource} FOR UPDATE "
                                                        f"USING ({scope}) WITH CHECK ({scope})")
                        await connection.exec_driver_sql(f'GRANT UPDATE ON {resource} TO "{runtime_role}"')
            help_exists = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{HELP_ARTICLES}') IS NOT NULL")).scalar_one()
            if not help_exists:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {HELP_ARTICLES} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        title text NOT NULL CHECK (char_length(btrim(title)) BETWEEN 1 AND 120),
                        body text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 12000),
                        published_title text CHECK (char_length(btrim(published_title)) BETWEEN 1 AND 120),
                        published_body text CHECK (char_length(btrim(published_body)) BETWEEN 1 AND 12000),
                        published_at timestamptz,
                        updated_at timestamptz NOT NULL,
                        CHECK ((published_at IS NULL) = (published_title IS NULL)
                           AND (published_at IS NULL) = (published_body IS NULL)),
                        PRIMARY KEY (tenant_id, account_id, id),
                        FOREIGN KEY (tenant_id, account_id)
                            REFERENCES public.messenger_accounts (tenant_id, id) ON DELETE CASCADE
                    )
                """)
                scope = """tenant_id=NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND account_id=NULLIF(current_setting('app.help_account', true), '')::uuid"""
                editor = f"({scope}) AND current_setting('app.help_editor', true)='1'"
                await connection.exec_driver_sql(f"ALTER TABLE {HELP_ARTICLES} ENABLE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"ALTER TABLE {HELP_ARTICLES} FORCE ROW LEVEL SECURITY")
                await connection.exec_driver_sql(f"CREATE POLICY help_read ON {HELP_ARTICLES} FOR SELECT "
                    f"USING (({scope}) AND (published_at IS NOT NULL OR current_setting('app.help_editor', true)='1'))")
                await connection.exec_driver_sql(
                    f"CREATE POLICY help_insert ON {HELP_ARTICLES} FOR INSERT WITH CHECK ({editor})")
                await connection.exec_driver_sql(
                    f"CREATE POLICY help_update ON {HELP_ARTICLES} FOR UPDATE USING ({editor}) WITH CHECK ({editor})")
                await connection.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE ON {HELP_ARTICLES} TO "{runtime_role}"')
            campaigns_exist = (await connection.exec_driver_sql(
                f"SELECT to_regclass('{CAMPAIGNS}') IS NOT NULL")).scalar_one()
            if not campaigns_exist:
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CAMPAIGNS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        id uuid NOT NULL,
                        segment_id uuid NOT NULL,
                        name text NOT NULL CHECK (char_length(btrim(name)) BETWEEN 1 AND 80),
                        body text NOT NULL CHECK (char_length(btrim(body)) BETWEEN 1 AND 4000),
                        version bigint NOT NULL CHECK (version BETWEEN 1 AND 9007199254740991),
                        updated_at timestamptz NOT NULL,
                        launched_at timestamptz,
                        launch_token text CHECK (launch_token ~ '^[0-9a-f]{{64}}$'),
                        account_generation integer CHECK (account_generation>0),
                        manager_id uuid,
                        manager_generation bigint CHECK (manager_generation>0),
                        CHECK ((launched_at IS NULL) = (launch_token IS NULL)
                           AND (launched_at IS NULL) = (account_generation IS NULL)
                           AND (launched_at IS NULL) = (manager_id IS NULL)
                           AND (launched_at IS NULL) = (manager_generation IS NULL)),
                        PRIMARY KEY (tenant_id, account_id, id),
                        FOREIGN KEY (tenant_id, account_id, segment_id)
                            REFERENCES {CONTACT_SEGMENTS} (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, manager_id) REFERENCES public.memberships (tenant_id, id)
                    )
                """)
                await connection.exec_driver_sql(f"""
                    CREATE TABLE {CAMPAIGN_SENDS} (
                        tenant_id uuid NOT NULL,
                        account_id uuid NOT NULL,
                        campaign_id uuid NOT NULL,
                        contact_id uuid NOT NULL,
                        consent_version bigint NOT NULL,
                        conversation_id uuid NOT NULL,
                        message_id uuid NOT NULL,
                        PRIMARY KEY (tenant_id, account_id, campaign_id, contact_id),
                        UNIQUE (tenant_id, account_id, message_id),
                        FOREIGN KEY (tenant_id, account_id, campaign_id)
                            REFERENCES {CAMPAIGNS} (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, contact_id, consent_version)
                            REFERENCES {CONTACT_CONSENTS} (tenant_id, account_id, contact_id, version) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, conversation_id)
                            REFERENCES public.conversations (tenant_id, account_id, id) ON DELETE CASCADE,
                        FOREIGN KEY (tenant_id, account_id, message_id)
                            REFERENCES public.messages (tenant_id, account_id, id) ON DELETE CASCADE
                    )
                """)
                campaign_scope = """tenant_id=NULLIF(current_setting('app.tenant_id', true), '')::uuid
                    AND account_id=NULLIF(current_setting('app.contact_campaign_account', true), '')::uuid"""
                for resource in (CAMPAIGNS, CAMPAIGN_SENDS):
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} ENABLE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(f"ALTER TABLE {resource} FORCE ROW LEVEL SECURITY")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY campaign_read ON {resource} FOR SELECT USING ({campaign_scope})")
                    await connection.exec_driver_sql(
                        f"CREATE POLICY campaign_insert ON {resource} FOR INSERT WITH CHECK ({campaign_scope})")
                    await connection.exec_driver_sql(f'GRANT SELECT, INSERT ON {resource} TO "{runtime_role}"')
                await connection.exec_driver_sql(f"CREATE POLICY campaign_update ON {CAMPAIGNS} FOR UPDATE "
                    f"USING ({campaign_scope} AND launched_at IS NULL) WITH CHECK ({campaign_scope})")
                await connection.exec_driver_sql(f'GRANT UPDATE ON {CAMPAIGNS} TO "{runtime_role}"')
    finally:
        await engine.dispose()
