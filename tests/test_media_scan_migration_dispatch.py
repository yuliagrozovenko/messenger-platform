"""Exercise the packaged Alembic environment with an inert engine and event loop."""

import asyncio
import inspect
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util import CommandError
import pytest
from sqlalchemy.ext import asyncio as sqlalchemy_asyncio

from messenger_platform_api._media_scan_0031.migration import INSTALLATION_ATTRIBUTE, ScannerMigration0031Error


_MIGRATIONS = Path(__file__).resolve().parents[1] / "apps" / "api" / "migrations"
_LEGACY_ERROR = "Use an explicit online revision from 0001 to 0030"
_INSTALLATION_ERROR = "media_scan_migration_0031_refused"


class _OnlineRouteReached(Exception):
    pass


@pytest.fixture
def inert_dispatch(monkeypatch):
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    loop_calls = []

    def guard_option(get_option):
        def read(name, *args, **kwargs):
            if name == "sqlalchemy.url":
                pytest.fail("Migration dispatch reached the database URL")
            return get_option(name, *args, **kwargs)

        return read

    def forbidden_engine(*args, **kwargs):
        pytest.fail("Migration dispatch reached the engine factory")

    def intercept_loop(coroutine, *args, **kwargs):
        assert inspect.iscoroutine(coroutine)
        try:
            code = coroutine.cr_code
            loop_calls.append((code.co_name, Path(code.co_filename).resolve()))
        finally:
            coroutine.close()
        raise _OnlineRouteReached()

    monkeypatch.setattr(config, "get_main_option", guard_option(config.get_main_option))
    monkeypatch.setattr(config, "get_alembic_option", guard_option(config.get_alembic_option))
    monkeypatch.setattr(sqlalchemy_asyncio, "create_async_engine", forbidden_engine)
    monkeypatch.setattr(asyncio, "run", intercept_loop)
    return config, loop_calls


@pytest.mark.parametrize(("target", "offline"), [
    ("0031", False),
    ("head", False),
    ("heads", False),
    ("+1", False),
    ("0030+1", False),
    ("head-1", False),
    ("003", False),
    ("0031", True),
    ("head", True),
    ("0030:0031", True),
    ("0031:0030", True),
    ("0030", True),
])
def test_generic_upgrade_refuses_outside_exact_online_legacy_targets(inert_dispatch, target, offline):
    config, loop_calls = inert_dispatch
    with pytest.raises(CommandError) as caught:
        command.upgrade(config, target, sql=offline)
    assert str(caught.value) == _LEGACY_ERROR
    assert loop_calls == []


def test_stamp_rejects_a_tuple_whose_first_target_is_legacy(inert_dispatch):
    config, loop_calls = inert_dispatch
    # Alembic supplies env.py a tuple. Its normalized revision argument would
    # expose only the first member and miss the following 0031 stamp.
    with pytest.raises(CommandError) as caught:
        command.stamp(config, ["0030", "0031"])
    assert str(caught.value) == _LEGACY_ERROR
    assert loop_calls == []


@pytest.mark.parametrize(("attributes", "target", "offline"), [
    ({"connection": None}, "0030", False),
    ({INSTALLATION_ATTRIBUTE: {"approved": True}}, "0030", False),
    ({"connection": object(), INSTALLATION_ATTRIBUTE: object()}, "0031", False),
    ({"connection": None}, "0030:0031", True),
])
def test_invalid_supplied_handoff_never_falls_back_to_generic(inert_dispatch, attributes, target, offline):
    config, loop_calls = inert_dispatch
    config.attributes.update(attributes)
    with pytest.raises(ScannerMigration0031Error) as caught:
        command.upgrade(config, target, sql=offline)
    assert str(caught.value) == _INSTALLATION_ERROR
    assert loop_calls == []


def test_explicit_0030_reaches_the_packaged_online_route(inert_dispatch):
    config, loop_calls = inert_dispatch
    with pytest.raises(_OnlineRouteReached):
        command.upgrade(config, "0030")
    assert loop_calls == [("online", _MIGRATIONS / "env.py")]


def test_failed_online_upgrade_disposes_its_pool_before_returning(monkeypatch):
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS).replace("%", "%%"))
    engine = MagicMock()
    engine.dispose = AsyncMock()
    connection = engine.connect.return_value.__aenter__.return_value
    failure = RuntimeError("synthetic migration refusal")
    connection.run_sync = AsyncMock(side_effect=failure)
    monkeypatch.setattr(sqlalchemy_asyncio, "create_async_engine", lambda *args, **kwargs: engine)

    with pytest.raises(RuntimeError) as caught:
        command.upgrade(config, "0030")

    assert caught.value is failure
    engine.connect.return_value.__aexit__.assert_awaited_once()
    engine.dispose.assert_awaited_once_with()


def test_actual_0031_revision_requires_the_installation_handoff(inert_dispatch):
    config, loop_calls = inert_dispatch
    graph = ScriptDirectory.from_config(config)
    assert graph.get_heads() == ["0031"]
    revision = graph.get_revision("0031")
    assert revision.revision == "0031" and revision.down_revision == "0030"
    assert revision.module.branch_labels is revision.module.depends_on is None

    with pytest.raises(ScannerMigration0031Error) as caught:
        revision.module.upgrade()
    assert str(caught.value) == _INSTALLATION_ERROR
    with pytest.raises(RuntimeError) as caught:
        revision.module.downgrade()
    assert str(caught.value) == "media_scan_migration_0031_downgrade_refused"
    assert loop_calls == []
