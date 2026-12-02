"""Local launcher mail children receive only their own database role."""
import pytest
import os
import sys
from pathlib import Path
from uuid import uuid4
from uuid import UUID
from dataclasses import replace
from datetime import timedelta
import json
import secrets

from sqlalchemy import insert, select

from scripts.local import WORK, local_mail_environment, local_python_runtime
from messenger_platform_jobs.identity_mail_worker import worker_settings
from messenger_platform_jobs import identity_mail_worker as worker
from messenger_platform_api import identity_models as im, models as m
from messenger_platform_api.db import make_engine
from messenger_platform_api.identity import digest
from messenger_platform_api.identity_mail import enqueue_token
from messenger_platform_api.security import utcnow
from test_postgres import db_case as _database_fixture

db_case = _database_fixture


@pytest.mark.parametrize("role", ["identitymail", "invitationmail"])
def test_local_mail_children_use_whitelist_and_force_local_delivery(role):
    source = {"PATH": "synthetic-path", "SystemRoot": "synthetic-system", "PYTHONPATH": "synthetic-modules",
        "DATABASE_ADMIN_URL": "admin-secret", "DATABASE_URL": "runtime-secret",
        "IDENTITY_DATABASE_URL": "identity-secret", "DATABASE_RUNTIME_ROLE": "runtime-role",
        "APP_ENCRYPTION_KEY": "encryption-secret", "APP_ENV": "production", "PUBLIC_ORIGIN": "https://external.example",
        "DEVELOPMENT_MAIL_DIR": "other-project-directory", "IDENTITY_MAIL_TRANSPORT": "smtp",
        "ALLOW_SMTP_IDENTITY_EMAIL": "1", "IDENTITY_SMTP_PASSWORD": "smtp-secret",
        "IDENTITY_SMTP_HOST": "external.example", "UNRELATED_TOKEN": "unrelated-secret",
        "WORKER_TENANT_IDS": "synthetic-tenants", "WORKER_GROUP": "local", "DEPLOYMENT_REGION": "local"}
    child = local_mail_environment(source, role)
    assert child["APP_ENV"] == "development" and child["IDENTITY_MAIL_TRANSPORT"] == "local"
    assert child["ALLOW_SMTP_IDENTITY_EMAIL"] == "0" and child["DEVELOPMENT_MAIL_DIR"] == str(WORK / "mail")
    assert child["APP_ENCRYPTION_KEY"] == "encryption-secret"
    assert "DATABASE_ADMIN_URL" not in child and "UNRELATED_TOKEN" not in child and "PUBLIC_ORIGIN" not in child
    assert not any(name.startswith("IDENTITY_SMTP_") for name in child)
    if role == "identitymail":
        assert child["IDENTITY_DATABASE_URL"] == "identity-secret" and "DATABASE_URL" not in child
        assert "DATABASE_RUNTIME_ROLE" not in child and "WORKER_TENANT_IDS" not in child
    else:
        assert child["DATABASE_URL"] == "runtime-secret" and "IDENTITY_DATABASE_URL" not in child
        assert child["WORKER_GROUP"] == "local" and child["WORKER_TENANT_IDS"] == "synthetic-tenants"


def test_local_follow_mail_shares_inbox_origin_with_only_the_tenant_mail_worker():
    values = {"INBOX_FOLLOW_MAIL_ENABLED": "1", "PUBLIC_ORIGIN": "http://127.0.0.1:5173"}
    invitations = local_mail_environment(values, "invitationmail")
    assert {key: invitations[key] for key in values} == values
    assert invitations["IDENTITY_MAIL_TRANSPORT"] == "local" and invitations["ALLOW_SMTP_IDENTITY_EMAIL"] == "0"
    identity = local_mail_environment(values, "identitymail")
    assert values.keys().isdisjoint(identity)


def test_identity_worker_ignores_runtime_and_admin_urls(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "not-even-a-valid-runtime-url")
    monkeypatch.setenv("DATABASE_ADMIN_URL", "not-even-a-valid-admin-url")
    monkeypatch.setenv("IDENTITY_DATABASE_URL", "postgresql+asyncpg://identity@localhost/test")
    settings = worker_settings()
    assert settings.database_url == settings.identity_database_url == "postgresql+asyncpg://identity@localhost/test"


def test_identity_worker_requires_explicit_identity_url(monkeypatch):
    monkeypatch.delenv("IDENTITY_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="identity_mail_database_not_configured"):
        worker_settings()


def test_local_python_child_owns_direct_interpreter_and_venv_packages():
    source = {"PYTHONPATH": "synthetic-source-paths"}
    executable, child = local_python_runtime(source)
    assert source == {"PYTHONPATH": "synthetic-source-paths"}
    if os.name == "nt":
        assert executable == sys._base_executable
        assert child["PYTHONPATH"].split(os.pathsep)[0] == str(Path(sys.prefix) / "Lib" / "site-packages")
    else:
        assert executable == sys.executable and child == source


@pytest.mark.parametrize("scoped", [True, False])
async def test_identity_once_worker_scopes_both_legacy_adoption_and_delivery(monkeypatch, scoped):
    identifier = uuid4() if scoped else None
    argv = ["--once", "--user-id", str(identifier)] if scoped else ["--once"]
    args = worker.parse_args(argv)
    monkeypatch.setenv("IDENTITY_DATABASE_URL", "postgresql+asyncpg://identity@localhost/test")
    seen, pools = [], []
    connection = object()

    class Context:
        async def __aenter__(self):
            return connection

        async def __aexit__(self, *args):
            pass

    class Engine:
        disposed = False

        def connect(self):
            return Context()

        async def dispose(self):
            self.disposed = True

    engine = Engine()

    def make_engine(url, **budgets):
        assert url == "postgresql+asyncpg://identity@localhost/test"
        pools.append(budgets)
        return engine

    async def assert_role(actual):
        assert actual is connection
        seen.append(("role", None))

    async def adopt(actual, settings, user_id=None):
        assert actual is engine
        seen.append(("adopt", user_id))

    class Dispatcher:
        def __init__(self, actual, settings, transport):
            assert actual is engine

        async def deliver_one(self, *, user_id=None):
            seen.append(("deliver", user_id))
            return True

    monkeypatch.setattr(worker, "make_engine", make_engine)
    monkeypatch.setattr(worker, "build_transport", lambda settings: object())
    monkeypatch.setattr(worker, "assert_identity_role", assert_role)
    monkeypatch.setattr(worker, "adopt_pending_notifications", adopt)
    monkeypatch.setattr(worker, "IdentityMailDispatcher", Dispatcher)
    await worker.run(args)
    assert seen == [("role", None), ("adopt", identifier), ("deliver", identifier)]
    assert pools == [{"pool_size": 2, "max_overflow": 0}] and engine.disposed


def test_identity_worker_rejects_user_scope_without_once(capsys):
    with pytest.raises(SystemExit) as result:
        worker.parse_args(["--user-id", str(uuid4())])
    assert result.value.code == 2 and "--user-id requires --once" in capsys.readouterr().err


def test_identity_worker_rejects_invalid_user_uuid(capsys):
    with pytest.raises(SystemExit) as result:
        worker.parse_args(["--once", "--user-id", "invalid-uuid"])
    assert result.value.code == 2 and "invalid UUID" in capsys.readouterr().err


async def test_scoped_identity_once_worker_leaves_foreign_token_and_legacy_notice_untouched(db_case, tmp_path, monkeypatch):
    url = os.getenv("TEST_IDENTITY_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL identity role required")
    assert url.startswith("postgresql+asyncpg://")
    engine = make_engine(url, pool_size=2, max_overflow=0)
    settings = replace(db_case.settings, identity_database_url=url, development_mail_dir=str(tmp_path))
    own_user, foreign_user = UUID(db_case.a["user_id"]), UUID(db_case.b["user_id"])
    legacy_id = uuid4()
    try:
        async with engine.begin() as connection:
            own_recipient = await connection.scalar(select(m.users.c.email).where(m.users.c.id == own_user))
            foreign_recipient = await connection.scalar(select(m.users.c.email).where(m.users.c.id == foreign_user))
            for user, recipient in ((own_user, own_recipient), (foreign_user, foreign_recipient)):
                identifier = uuid4()
                token = identifier.hex + "." + secrets.token_urlsafe(32)
                await connection.execute(insert(im.tokens).values(id=identifier, user_id=user,
                    purpose="verify_email", verifier=digest(token), expires_at=utcnow()+timedelta(minutes=30)))
                await enqueue_token(connection, settings, recipient, "verify_email", token)
            await connection.execute(insert(im.notifications).values(id=legacy_id, user_id=foreign_user,
                event="mfa.replaced"))
        async with engine.connect() as connection:
            foreign_before = dict((await connection.execute(select(im.email_outbox).where(
                im.email_outbox.c.user_id == foreign_user))).mappings().one())
            legacy_before = dict((await connection.execute(select(im.notifications).where(
                im.notifications.c.id == legacy_id))).mappings().one())
        monkeypatch.setenv("IDENTITY_DATABASE_URL", url)
        monkeypatch.setenv("APP_ENV", "test")
        monkeypatch.setenv("APP_ENCRYPTION_KEY", settings.encryption_key)
        monkeypatch.setenv("DEVELOPMENT_MAIL_DIR", str(tmp_path))
        monkeypatch.setenv("IDENTITY_MAIL_TRANSPORT", "local")
        monkeypatch.setenv("ALLOW_SMTP_IDENTITY_EMAIL", "0")
        await worker.run(worker.parse_args(["--once", "--user-id", str(own_user)]))
        async with engine.connect() as connection:
            own_after = (await connection.execute(select(im.email_outbox).where(
                im.email_outbox.c.user_id == own_user))).mappings().one()
            foreign_after = dict((await connection.execute(select(im.email_outbox).where(
                im.email_outbox.c.user_id == foreign_user))).mappings().one())
            legacy_after = dict((await connection.execute(select(im.notifications).where(
                im.notifications.c.id == legacy_id))).mappings().one())
            assert await connection.scalar(select(im.email_outbox.c.id).where(
                im.email_outbox.c.notification_id == legacy_id)) is None
        assert own_after["state"] == "delivered" and own_after["attempts"] == 1 and own_after["payload_ciphertext"] is None
        assert foreign_after == foreign_before and foreign_after["state"] == "pending"
        assert legacy_after == legacy_before and legacy_after["local_delivered_at"] is None
        files = list(tmp_path.glob("*.json"))
        assert len(files) == 1 and json.loads(files[0].read_text())["recipient"] == own_recipient
    finally:
        await engine.dispose()
