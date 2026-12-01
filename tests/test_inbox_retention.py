"""Separate-role retention capability and real bounded private payload cleanup.

Root owns all PostgreSQL/process/test execution. Tests create only exact
synthetic fixture rows; privileged expiry rewrites restore the same guard in
one transaction and never use a workspace-wide destructive operation.
"""
from datetime import timedelta
import hashlib
import os
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import inbox_collaboration_models as ic
from messenger_platform_api.config import Settings
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs import inbox_retention as retention
from test_billing_payment_migration import ROOT, _load
from test_identity import identity_case as _identity_fixture
from test_inbox_catalog import domain_snapshot
from test_inbox_control import control_case as _control_fixture
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
identity_case = _identity_fixture
control_case = _control_fixture

local = _load(ROOT / "scripts/local.py", "inbox_retention_local_contract")


class CapabilityConnection:
    def __init__(self, engine):
        self.engine = engine

    async def __aenter__(self):
        self.engine.entered += 1
        return self

    async def __aexit__(self, kind, value, traceback):
        if kind is not None:
            self.engine.rolled_back += 1

    async def scalar(self, statement):
        self.engine.statements.append((str(statement), None))
        return self.engine.safe

    async def execute(self, statement, values=None):
        self.engine.statements.append((str(statement), values))
        if self.engine.failure is not None:
            raise self.engine.failure
        return SimpleNamespace(one=lambda: SimpleNamespace(
            purged_revisions=self.engine.purged, released_bytes=self.engine.released))


class CapabilityEngine:
    def __init__(self, *, safe=True, purged=1, released=7):
        self.safe, self.purged, self.released = safe, purged, released
        self.statements, self.entered, self.rolled_back = [], 0, 0
        self.disposed, self.failure = False, None

    def connect(self):
        return CapabilityConnection(self)

    def begin(self):
        return CapabilityConnection(self)

    async def dispose(self):
        self.disposed = True


def capability_worker(monkeypatch, **values):
    engine = CapabilityEngine(**values)
    construction = []

    def make_engine(url, **bounds):
        construction.append((url, bounds))
        return engine

    monkeypatch.setattr(retention, "make_engine", make_engine)
    worker = retention.InboxRetention("synthetic-maintenance-credential")
    assert construction == [("synthetic-maintenance-credential", {"pool_size": 2, "max_overflow": 0})]
    return worker, engine


@pytest.mark.parametrize("decision", [False, None, 1, "true"])
async def test_retention_initialize_fails_closed_without_positive_role_capability(monkeypatch, decision):
    worker, engine = capability_worker(monkeypatch, safe=decision)
    try:
        with pytest.raises(RuntimeError, match="^unsafe_inbox_retention_role$"):
            await worker.initialize()
        assert len(engine.statements) == 1
    finally:
        await worker.close()
    assert engine.disposed


async def test_retention_turn_uses_one_bounded_call_and_monotonic_poll_deadline(monkeypatch):
    worker, engine = capability_worker(monkeypatch)
    monkeypatch.setattr(retention.time, "monotonic", lambda: 100.0)
    tenant = uuid4()
    try:
        assert await worker.turn(tenant)
        assert engine.statements == [("SET LOCAL statement_timeout = '2000ms'", None),
            ("SELECT purged_revisions,released_bytes FROM public.inbox_purge_expired(:tenant,100)", {"tenant": tenant})]
        assert not await worker.turn(tenant)
        assert len(engine.statements) == 2
        engine.purged, engine.released = 0, 0
        assert not await worker.turn(tenant, force=True)
        assert len(engine.statements) == 4
        assert worker._due[tenant] == 105.0
    finally:
        await worker.close()


async def test_retention_failed_transaction_does_not_record_a_successful_poll(monkeypatch):
    worker, engine = capability_worker(monkeypatch)
    tenant = uuid4()
    engine.failure = OSError("Synthetic storage interruption")
    try:
        with pytest.raises(OSError, match="Synthetic storage interruption"):
            await worker.turn(tenant)
        assert tenant not in worker._due and engine.rolled_back == 1
        engine.failure = None
        assert await worker.turn(tenant)
        assert tenant in worker._due
    finally:
        await worker.close()


def test_local_maintenance_credential_reaches_jobs_only():
    credential = "synthetic-inbox-maintenance-url"
    env = {"INBOX_MAINTENANCE_DATABASE_URL": credential, "TEST_INBOX_MAINTENANCE_DATABASE_URL": credential,
        "DATABASE_URL": "synthetic-runtime", "DATABASE_ADMIN_URL": "synthetic-admin", "TEST_DATABASE_URL": "synthetic-test",
        "IDENTITY_DATABASE_URL": "synthetic-identity", "BILLING_FAKE_DATABASE_URL": "synthetic-fake",
        "BILLING_INGRESS_DATABASE_URL": "synthetic-ingress", "APP_ENCRYPTION_KEY": "synthetic-encryption", "PATH": "synthetic-path"}
    for role in ("jobs", "api", "identitymail", "invitationmail", "console"):
        child = local.local_child_environment(env, role)
        assert (child.get("INBOX_MAINTENANCE_DATABASE_URL") == credential) is (role == "jobs")
        assert "TEST_INBOX_MAINTENANCE_DATABASE_URL" not in child
        assert "DATABASE_ADMIN_URL" not in child and "TEST_DATABASE_URL" not in child
        assert child["PATH"] == env["PATH"]
    with pytest.raises(ValueError, match="unknown_local_child_role"):
        local.local_child_environment(env, "browser")


def test_settings_repr_omits_every_role_url_and_encryption_key():
    fields = {"database_url": "synthetic-runtime-secret", "identity_database_url": "synthetic-identity-secret",
        "billing_fake_database_url": "synthetic-fake-secret", "billing_ingress_database_url": "synthetic-ingress-secret",
        "inbox_maintenance_database_url": "synthetic-maintenance-secret", "encryption_key": "synthetic-encryption-secret"}
    representation = repr(Settings(**fields))
    assert all(value not in representation for value in fields.values())
    assert all(field not in representation for field in fields)


async def test_actual_retention_uses_safe_login_without_direct_table_or_other_inbox_execute_grants(control_case):
    url = os.getenv("TEST_INBOX_MAINTENANCE_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated local Inbox maintenance role required")
    worker = retention.InboxRetention(url)
    wrong_worker = retention.InboxRetention(control_case.base.settings.database_url)
    try:
        await worker.initialize()
        with pytest.raises(RuntimeError, match="^unsafe_inbox_retention_role$"):
            await wrong_worker.initialize()
        async with worker.engine.connect() as connection:
            role = (await connection.execute(text("SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolinherit,rolbypassrls "
                "FROM pg_roles WHERE rolname=current_user"))).mappings().one()
            assert role["rolname"] == ic.MAINTENANCE_ROLE and role["rolcanlogin"]
            assert not any(role[field] for field in ("rolsuper", "rolcreatedb", "rolcreaterole", "rolinherit", "rolbypassrls"))
            assert not await connection.scalar(text("SELECT has_schema_privilege(current_user,'public','CREATE')"))
            for table in ic.TENANT_TABLES:
                assert not await connection.scalar(text("SELECT has_table_privilege(current_user,:name,"
                    "'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')"), {"name": table.name})
            for signature in ("public.inbox_note_guard()", "public.inbox_revision_guard()",
                    "public.inbox_attention_guard()", "public.inbox_current_revision_guard()"):
                assert not await connection.scalar(text("SELECT has_function_privilege(current_user,:name,'EXECUTE')"), {"name": signature})
            assert await connection.scalar(text("SELECT has_function_privilege(current_user,"
                "'public.inbox_purge_expired(uuid,integer)','EXECUTE')"))
        for table in (ic.notes, ic.note_revisions, ic.resource_usage):
            with pytest.raises(DBAPIError) as denied:
                async with worker.engine.begin() as connection:
                    await connection.execute(select(func.count()).select_from(table))
            assert denied.value.orig.sqlstate == "42501"
    finally:
        await worker.close()
        await wrong_worker.close()


async def private_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        return {table.name: [dict(row) for row in (await session.execute(select(table).where(
            table.c.tenant_id == case.tenant).order_by(table.c.id if "id" in table.c else table.c.tenant_id))).mappings()]
            for table in ic.TENANT_TABLES}


async def test_actual_expired_note_purge_releases_exact_utf8_once_and_retains_evidence(control_case):
    url = os.getenv("TEST_INBOX_MAINTENANCE_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated local Inbox maintenance role required")
    case = control_case
    payload = "Synthetic retention Привет 🙂 café"
    created = await case.operators[0].post(f"/v1/conversations/{case.conversation_id}/notes",
        headers={"Idempotency-Key": "retention-exact-original-intent"},
        json={"text": payload, "mention_membership_ids": [str(case.operator_memberships[1])]})
    assert created.status_code == 201
    identifier = UUID(created.json()["id"])
    mentions = await case.operators[1].get("/v1/inbox-mentions", params={"account_id": str(case.account_id)})
    assert mentions.status_code == 200 and len(mentions.json()["items"]) == 1
    acknowledged = await case.operators[1].post(f"/v1/inbox-mentions/{mentions.json()['items'][0]['id']}/seen", json={})
    assert acknowledged.status_code == 200
    initial = await private_snapshot(case)
    revision = initial[ic.note_revisions.name][0]
    assert revision["note_id"] == identifier and revision["version"] == 1
    assert revision["original_content_bytes"] == len(payload.encode("utf-8")) > len(payload)
    assert revision["content_hash"] == hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # Change only the synthetic revision's expiry evidence, under one privileged
    # transaction. Bypass only the two mutation hooks for this time rewrite;
    # keep deferred equality/current-revision/FKs, then restore before real purge.
    async with case.base.admin.begin() as connection:
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("SELECT set_config('app.tenant_id',:tenant,true)"), {"tenant": str(case.tenant)})
        await connection.execute(text("SELECT * FROM public.inbox_storage_prepare(:tenant)"), {"tenant": case.tenant})
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions DISABLE TRIGGER inbox_storage_source_delta"))
        now = await connection.scalar(select(func.clock_timestamp()))
        changed = (await connection.execute(update(ic.note_revisions).where(
            ic.note_revisions.c.tenant_id == case.tenant, ic.note_revisions.c.id == revision["id"],
            ic.note_revisions.c.note_id == identifier, ic.note_revisions.c.version == 1)
            .values(occurred_at=now-timedelta(days=31), body_expires_at=now-timedelta(days=1))
            .returning(ic.note_revisions.c.id))).scalars().all()
        assert changed == [revision["id"]]
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_note_revision_immutable"))
        await connection.execute(text("ALTER TABLE inbox_note_revisions ENABLE TRIGGER inbox_storage_source_delta"))
    before = await private_snapshot(case)
    customer_before = await domain_snapshot(case)
    worker = retention.InboxRetention(url)
    try:
        await worker.initialize()
        assert await worker.turn(case.tenant, force=True)
        after = await private_snapshot(case)
        old_revision, purged = before[ic.note_revisions.name][0], after[ic.note_revisions.name][0]
        assert purged["body"] is None and purged["body_purged_at"] is not None and purged["search_vector"] == ""
        assert {key: value for key, value in purged.items() if key not in {"body", "body_purged_at", "search_vector"}} == {
            key: value for key, value in old_revision.items() if key not in {"body", "body_purged_at", "search_vector"}}
        old_usage, usage = before[ic.resource_usage.name][0], after[ic.resource_usage.name][0]
        assert usage["retained_content_bytes"] == old_usage["retained_content_bytes"] - len(payload.encode("utf-8"))
        assert {key: value for key, value in usage.items() if key not in {"retained_content_bytes", "updated_at"}} == {
            key: value for key, value in old_usage.items() if key not in {"retained_content_bytes", "updated_at"}}
        for table in ic.TENANT_TABLES:
            if table not in {ic.note_revisions, ic.resource_usage}:
                assert after[table.name] == before[table.name]
        assert len(after[ic.note_mentions.name]) == len(after[ic.mention_receipts.name]) == 1
        assert not await worker.turn(case.tenant, force=True)
        assert await private_snapshot(case) == after
        assert await domain_snapshot(case) == customer_before
        retained = await case.operators[0].get(f"/v1/inbox-notes/{identifier}")
        assert retained.status_code == 200 and retained.json()["content_expired"] and retained.json()["text"] is None
        replay = await case.operators[0].post(f"/v1/conversations/{case.conversation_id}/notes",
            headers={"Idempotency-Key": "retention-exact-original-intent"},
            json={"text": payload, "mention_membership_ids": [str(case.operator_memberships[1])]})
        assert replay.status_code == 201 and replay.json() == created.json()
        assert await private_snapshot(case) == after
    finally:
        await worker.close()
