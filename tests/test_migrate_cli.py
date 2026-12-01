"""Pure CLI forwarding checks: synthetic settings and stubbed Alembic only."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from messenger_platform_api import migrate


@pytest.fixture
def cli(monkeypatch):
    settings = {
        "DATABASE_ADMIN_URL": "postgresql+asyncpg://synthetic_owner:synthetic%25pass@127.0.0.1/cli_only",
        "DATABASE_RUNTIME_ROLE": "messenger_runtime",
    }
    config = Mock(name="synthetic_alembic_config")
    factory = Mock(return_value=config)
    upgrade = Mock(name="stub_upgrade")
    check = AsyncMock(name="stub_check", return_value=0)
    install = AsyncMock(name="stub_inbox_install")
    # Replace only migrate's namespace, never inspect or modify real env values.
    monkeypatch.setattr(migrate, "os", SimpleNamespace(environ=settings, getenv=settings.get))
    monkeypatch.setattr(migrate, "Config", factory)
    monkeypatch.setattr(migrate.command, "upgrade", upgrade)
    monkeypatch.setattr(migrate, "check_schema", check)
    monkeypatch.setattr(migrate, "install_inbox_views", install)
    return SimpleNamespace(settings=settings, config=config, factory=factory, upgrade=upgrade, check=check,
                           install=install)


@pytest.mark.parametrize(("arguments", "revision"), [
    ([], "0030"),
    (["--revision", "0028"], "0028"),
    (["--revision", "0029"], "0029"),
    (["--revision", "0030"], "0030"),
    (["--revision=0028"], "0028"),
])
def test_upgrade_forwards_exact_revision_without_running_alembic(cli, arguments, revision):
    migrate.main(arguments)

    cli.factory.assert_called_once_with()
    cli.upgrade.assert_called_once_with(cli.config, revision)
    cli.check.assert_not_called()
    if arguments:
        cli.install.assert_not_awaited()
    else:
        cli.install.assert_awaited_once_with(cli.settings["DATABASE_ADMIN_URL"], "messenger_runtime")
    assert cli.config.set_main_option.call_args_list == [
        call("script_location", str(Path(migrate.__file__).resolve().parents[1] / "migrations")),
        call("sqlalchemy.url", cli.settings["DATABASE_ADMIN_URL"].replace("%", "%%")),
        call("runtime_role", "messenger_runtime"),
    ]


def test_check_forwards_raw_url_to_readonly_check_only(cli, capsys):
    migrate.main(["--check"])

    cli.factory.assert_not_called()
    cli.check.assert_awaited_once_with(cli.settings["DATABASE_ADMIN_URL"])
    cli.upgrade.assert_not_called()
    cli.install.assert_not_awaited()
    assert capsys.readouterr().out == "No new upgrade operations detected\n"


def test_inbox_views_installs_on_existing_checkpoint_without_alembic(cli):
    migrate.main(["--inbox-views"])

    cli.install.assert_awaited_once_with(cli.settings["DATABASE_ADMIN_URL"], "messenger_runtime")
    cli.upgrade.assert_not_called()
    cli.factory.assert_not_called()


@pytest.mark.parametrize(("differences", "message"), [
    (1, "Schema drift detected (difference count = 1)"),
    (None, "Schema comparison requires a single revision 0030 or 0031"),
])
def test_check_reports_drift_or_unsupported_head_as_failure(cli, differences, message):
    cli.check.return_value = differences
    with pytest.raises(SystemExit) as error:
        migrate.main(["--check"])
    assert error.value.code == message
    cli.upgrade.assert_not_called()


def test_check_failure_exposes_only_fixed_diagnostic(cli):
    cli.check.side_effect = RuntimeError("synthetic private connection detail")
    with pytest.raises(SystemExit) as error:
        migrate.main(["--check"])
    assert error.value.code == "Schema comparison failed"
    assert error.value.__suppress_context__ is True


@pytest.mark.parametrize("arguments", [
    ["--check", "--revision", "0028"],
    ["--revision", "0029", "--check"],
    ["--revision"],
    ["--revision", ""],
    ["--revision", "028"],
    ["--revision", "00280"],
    ["--revision", "head"],
    ["--revision", "../0028"],
    ["--revision", " 0028"],
    ["--revision", "0028\n"],
    ["--revision", "００２８"],
    ["--revision", "-028"],
    ["--revision", "0000"],
    ["--revision", "0031"],
    ["--revision", "9999"],
])
def test_invalid_arguments_exit_before_environment_config_or_commands(cli, monkeypatch, arguments):
    def forbidden_environment(*_arguments):
        pytest.fail("Argument validation must precede environment access")

    class ForbiddenEnvironment:
        def __getitem__(self, _key):
            forbidden_environment()

    monkeypatch.setattr(migrate, "os", SimpleNamespace(environ=ForbiddenEnvironment(), getenv=forbidden_environment))

    with pytest.raises(SystemExit) as result:
        migrate.main(arguments)

    assert result.value.code == 2
    cli.factory.assert_not_called()
    cli.config.set_main_option.assert_not_called()
    cli.upgrade.assert_not_called()
    cli.check.assert_not_called()
