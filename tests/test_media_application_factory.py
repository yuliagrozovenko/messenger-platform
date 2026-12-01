"""Default app compatibility without allocation before supervised bootstrap."""
import importlib.util
from pathlib import Path
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

import pytest

from messenger_platform_api import db


@pytest.fixture
def factory_module(monkeypatch):
    calls = []

    def forbidden(*args, **kwargs):
        calls.append(1)
        raise AssertionError('import_allocated_an_application_engine')

    monkeypatch.setattr(db, 'make_engine', forbidden)
    name = 'messenger_platform_api._isolated_application_factory'
    path = Path(__file__).resolve().parents[1] / 'apps/api/messenger_platform_api/main.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    assert not calls
    return module


def test_importing_factory_does_not_allocate_default_application(factory_module):
    assert 'app' not in vars(factory_module)
    assert callable(factory_module.create_app)


def test_default_app_is_cached_and_existing_from_import_remains_compatible(factory_module, monkeypatch):
    application, calls = object(), []

    def create():
        calls.append(1)
        return application

    monkeypatch.setattr(factory_module, 'create_app', create)
    namespace = {}
    exec('from messenger_platform_api._isolated_application_factory import app', namespace)
    assert namespace['app'] is application
    assert factory_module.app is application
    assert factory_module.__getattr__('app') is application and calls == [1]


def test_failed_default_factory_is_not_cached(factory_module, monkeypatch):
    application, calls = object(), []

    def create():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError('synthetic_factory_failed')
        return application

    monkeypatch.setattr(factory_module, 'create_app', create)
    with pytest.raises(RuntimeError, match='^synthetic_factory_failed$'):
        factory_module.__getattr__('app')
    assert 'app' not in vars(factory_module)
    assert factory_module.app is application and calls == [1, 1]


def test_concurrent_default_lookup_allocates_only_once(factory_module, monkeypatch):
    application, calls, second_attempt = object(), [], Event()

    class WitnessLock:
        def __init__(self):
            self.lock, self.count_lock, self.attempts = Lock(), Lock(), 0

        def __enter__(self):
            with self.count_lock:
                self.attempts += 1
                if self.attempts == 2:
                    second_attempt.set()
            assert self.lock.acquire(timeout=2), 'synthetic_factory_lock_timeout'
            return self

        def __exit__(self, *args):
            self.lock.release()

    witness = WitnessLock()

    def create():
        calls.append(1)
        assert second_attempt.wait(2), 'concurrent_lookup_did_not_reach_the_lock'
        return application

    monkeypatch.setattr(factory_module, '_default_app_lock', witness)
    monkeypatch.setattr(factory_module, 'create_app', create)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(factory_module.__getattr__, 'app')
        second = executor.submit(factory_module.__getattr__, 'app')
        assert first.result(timeout=3) is second.result(timeout=3) is application
    assert witness.attempts == 2 and calls == [1]


@pytest.mark.parametrize('name', ('__path__', 'missing', 'create_ap'))
def test_unknown_attribute_does_not_create_an_app(factory_module, name):
    with pytest.raises(AttributeError):
        getattr(factory_module, name)
    assert 'app' not in vars(factory_module)
