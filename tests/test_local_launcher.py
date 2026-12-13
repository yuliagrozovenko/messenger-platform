"""Use synthetic URLs only. No test in this module starts a process or opens a database."""
import json
import sys

import pytest
from sqlalchemy.engine import make_url

from scripts import local


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setattr(local, "ENV_FILE", tmp_path / "synthetic.json")
    return {
        "APP_ENV": "development", "DATABASE_RUNTIME_ROLE": "messenger_runtime",
        **{name: f"postgresql+asyncpg://{role}:synthetic%40value@127.0.0.1:55432/messenger_platform"
           for name, role in local.LOCAL_ROLES.items()},
    }


@pytest.mark.parametrize("name,bad", [
    ("DATABASE_ADMIN_URL", "postgresql+asyncpg://postgres:synthetic@db.invalid:55432/messenger_platform"),
    ("DATABASE_URL", "postgresql+asyncpg://messenger_runtime:synthetic@127.0.0.1:5432/messenger_platform"),
    ("IDENTITY_DATABASE_URL", "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55432/messenger_platform"),
    ("DATABASE_ADMIN_URL", "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55432/other"),
    ("DATABASE_ADMIN_URL", "postgresql+asyncpg://postgres:synthetic@127.0.0.1:55432/messenger_platform?host=db.invalid"),
    ("DATABASE_ADMIN_URL", "synthetic-malformed"),
    ("BILLING_FAKE_DATABASE_URL", "synthetic-malformed"),
    ("INBOX_REALTIME_MAINTENANCE_DATABASE_URL", "synthetic-malformed"),
    ("Test_Database_Url", "synthetic-unexpected"),
    ("DATABASE_RUNTIME_ROLE", "postgres"),
    ("APP_ENV", "production"),
])
def test_refuse_before_migration(config, monkeypatch, name, bad):
    local.ENV_FILE.write_text(json.dumps({**config, name: bad}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["local.py", "test"])
    monkeypatch.setattr(local, "run", lambda *a, **kw: pytest.fail("unexpected child"))
    with pytest.raises(RuntimeError) as error:
        local.main()
    assert "synthetic" not in str(error.value)


def test_test_command_never_inherits_roles_or_provisions_dev(config, monkeypatch):
    local.ENV_FILE.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("TEST_DATABASE_ADMIN_URL", "unrelated")
    monkeypatch.setenv("EXTRA_DATABASE_URL", "unrelated")
    monkeypatch.setattr(sys, "argv", ["local.py", "test", "tests/test_contracts.py", "-q"])
    calls = []
    monkeypatch.setattr(local, "run", lambda args, env: calls.append((args, env)))
    local.main()
    assert [args[2:] for args, _ in calls] == [
        ["messenger_platform_api.migrate"], ["pytest", "tests/test_contracts.py", "-q"]]
    for _, env in calls:
        assert env["APP_ENV"] == "test" and "EXTRA_DATABASE_URL" not in env
        for name in local.LOCAL_ROLES:
            assert env[name] == env["TEST_" + name]
            assert make_url(env[name]) == make_url(config[name]).set(database="messenger_platform_test")
    assert json.loads(local.ENV_FILE.read_text(encoding="utf-8")) == config
    del config["IDENTITY_DATABASE_URL"]
    with pytest.raises(RuntimeError, match="init"):
        local.local_test_environment(config)


def test_console_receives_only_system_and_local_proxy_settings():
    required = {"Path": "node", "SYSTEMROOT": "os", "MP_LOCAL_INBOX_FEED_TARGET": "http://127.0.0.1:8001"}
    source = dict(required, VITE_PRIVATE_TOKEN="synthetic", Database_Admin_Url="synthetic",
                  APP_ENCRYPTION_KEY="synthetic", PYTHONPATH="python", NODE_OPTIONS="synthetic")
    assert local.local_child_environment(source, "console") == required


@pytest.mark.parametrize("role", ["api", "jobs"])
def test_disabled_billing_and_unrelated_credentials_are_not_inherited(config, role):
    source = dict(config, BILLING_FAKE_ENABLED="0", BILLING_MERCHANT_ID="synthetic",
                  Database_Admin_Url="synthetic", Identity_Smtp_Password="synthetic",
                  Inbox_Stream_Cursor_Keys="synthetic", UNRELATED_TOKEN="synthetic")
    child = local.local_child_environment(source, role)
    assert not (child.keys() & {*local.BILLING_ROLE_URLS, "BILLING_MERCHANT_ID",
                                "Database_Admin_Url", "Identity_Smtp_Password", "UNRELATED_TOKEN"})
    assert ("Inbox_Stream_Cursor_Keys" in child) is (role == "api")
    assert child["DATABASE_URL"] == source["DATABASE_URL"]
    assert local.BILLING_ROLE_URLS.keys() <= local.local_child_environment(
        {**source, "BILLING_FAKE_ENABLED": "1"}, role).keys()
