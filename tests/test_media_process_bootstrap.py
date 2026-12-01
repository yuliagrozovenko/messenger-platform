"""Private framing/child boundary seams; no real process, socket or database."""
import base64
import copy
import json
import pickle
from types import SimpleNamespace

import pytest

from messenger_common.media_process_bootstrap import (
    MAX_BOOTSTRAP_FRAME_BYTES, MediaProcessBootstrap, parse_bootstrap_frame,
)
from scripts import media_process_api_child as child


VALUES = {'version': 1, 'domain_uuid': '2e9347c0-273e-4f45-935f-b98a34da972a',
    'owner_uuid': 'ec29d7fd-5c75-443a-822f-3d3162f20aa7', 'owner_secret': '4b' * 32,
    'socket_share': base64.b64encode(b'SYNTHETIC_SHARE').decode('ascii')}


def _frame(values=None):
    return json.dumps(VALUES if values is None else values, separators=(',', ':')).encode('ascii') + b'\n'


def _invalid(frame):
    with pytest.raises(ValueError) as error:
        parse_bootstrap_frame(frame)
    assert type(error.value) is ValueError and error.value.args == ('media_process_bootstrap_invalid',)
    assert error.value.__cause__ is None


def test_private_bootstrap_decodes_exact_frame_without_automatic_secret_representation():
    value = parse_bootstrap_frame(_frame())
    assert type(value) is MediaProcessBootstrap
    assert (value.domain_uuid, value.owner_uuid, value.owner_secret, value.socket_share) == (
        VALUES['domain_uuid'], VALUES['owner_uuid'], VALUES['owner_secret'], b'SYNTHETIC_SHARE')
    assert repr(value) == str(value) == 'MediaProcessBootstrap()'
    with pytest.raises(TypeError):
        vars(value)
    with pytest.raises(TypeError):
        json.dumps(value)
    for serialize in (copy.copy, copy.deepcopy, pickle.dumps):
        with pytest.raises(TypeError, match='^media_process_bootstrap_serialization_forbidden$'):
            serialize(value)
    with pytest.raises(AttributeError, match='^media_process_bootstrap_immutable$'):
        value.owner_secret = 'never'
    with pytest.raises(AttributeError, match='^media_process_bootstrap_immutable$'):
        del value.socket_share
    with pytest.raises(ValueError, match='^media_process_bootstrap_invalid$'):
        MediaProcessBootstrap()


@pytest.mark.parametrize('frame', (
    None, _frame().decode('ascii'), bytearray(_frame()), b'', _frame()[:-1],
    _frame()[:-1] + b'\r\n', _frame() + b'\n', _frame() + b'{}\n',
    b'\xff\n', b' ' * MAX_BOOTSTRAP_FRAME_BYTES + b'\n', b'[]\n', b'null\n',
    b'{}{}\n', b'{"private":' + b'[' * 1500 + b'\n',
))
def test_wrong_transport_shape_or_unbounded_frame_has_fixed_private_failure(frame):
    _invalid(frame)


@pytest.mark.parametrize('key', tuple(VALUES))
def test_missing_or_duplicate_key_is_rejected_even_if_repeated_value_is_equal(key):
    missing = dict(VALUES)
    del missing[key]
    _invalid(_frame(missing))
    duplicate = _frame()[:-2] + b',' + json.dumps(key).encode() + b':' + json.dumps(VALUES[key]).encode() + b'}\n'
    _invalid(duplicate)


@pytest.mark.parametrize('changes', (
    {'version': True}, {'version': 1.0}, {'version': 2}, {'extra': 'forbidden'},
    {'domain_uuid': '00000000-0000-0000-0000-000000000000'},
    {'domain_uuid': VALUES['domain_uuid'].upper()}, {'domain_uuid': 1},
    {'owner_uuid': VALUES['owner_uuid'].replace('-', '')}, {'owner_uuid': False},
    {'owner_secret': 'private-invalid-secret'}, {'owner_secret': '4B' * 32},
    {'owner_secret': '4b' * 33}, {'owner_secret': ['private']},
    {'socket_share': ''}, {'socket_share': 'Zh=='}, {'socket_share': '*'},
    {'socket_share': base64.b64encode(b'X' * 1025).decode()}, {'socket_share': 1},
))
def test_noncanonical_private_fields_and_unexpected_capabilities_fail_closed(changes):
    _invalid(_frame({**VALUES, **changes}))


@pytest.mark.parametrize('changes', (
    {'MEDIA_UPLOADS_ENABLED': '0'}, {'MEDIA_UPLOADS_ENABLED': 'true'}, {'APP_ENV': 'production'},
    {'MEDIA_RECOVERY_DOMAIN_ID': ''}, {'media_process_owner_id': 'hidden'},
    {'Media_Process_Owner_Secret': 'hidden'},
))
def test_child_refuses_non_opt_in_or_inherited_incarnation_before_settings(monkeypatch, changes):
    environment = {'MEDIA_UPLOADS_ENABLED': '1', 'APP_ENV': 'test', **changes}
    monkeypatch.setattr(child, 'os', SimpleNamespace(name='nt', environ=environment))
    with pytest.raises(ValueError, match='^media_process_api_child_environment_invalid$'):
        child._check_environment()


def test_child_accepts_only_explicit_windows_environment_without_owner_capability(monkeypatch):
    monkeypatch.setattr(child, 'os', SimpleNamespace(name='nt', environ={
        'MEDIA_UPLOADS_ENABLED': '1', 'APP_ENV': 'test'}))
    assert child._check_environment() is None
    monkeypatch.setattr(child, 'os', SimpleNamespace(name='posix', environ={
        'MEDIA_UPLOADS_ENABLED': '1', 'APP_ENV': 'test'}))
    with pytest.raises(ValueError, match='^media_process_api_child_environment_invalid$'):
        child._check_environment()


class _Socket:
    family = child.socket.AF_INET
    type = child.socket.SOCK_STREAM
    address = ('127.0.0.1', 12345)
    listening = 0
    connected = False

    def __init__(self):
        self.closed, self.inheritable = 0, None

    def getsockname(self):
        return self.address

    def getsockopt(self, *args):
        return self.listening

    def getpeername(self):
        if self.connected:
            return ('127.0.0.1', 23456)
        raise OSError('synthetic_unconnected')

    def set_inheritable(self, value):
        self.inheritable = value

    def close(self):
        self.closed += 1


@pytest.mark.parametrize('changes', (
    {}, {'family': child.socket.AF_INET6}, {'type': child.socket.SOCK_DGRAM},
    {'address': ('127.0.0.2', 12345)}, {'address': ('127.0.0.1', True)},
    {'listening': 1}, {'connected': True},
))
def test_only_owned_non_listening_unconnected_loopback_socket_is_accepted(monkeypatch, changes):
    owned = _Socket()
    for key, value in changes.items():
        setattr(owned, key, value)
    supplied = []

    def fromshare(shared):
        supplied.append(shared)
        return owned

    monkeypatch.setattr(child.socket, 'fromshare', fromshare)
    if changes:
        with pytest.raises(ValueError, match='^media_process_api_child_listener_invalid$'):
            child._listener(b'SYNTHETIC_SHARE')
        assert owned.closed == 1 and owned.inheritable is None
    else:
        assert child._listener(b'SYNTHETIC_SHARE') is owned
        assert owned.closed == 0 and owned.inheritable is False
    assert supplied == [b'SYNTHETIC_SHARE']


def test_private_control_status_supports_short_writes_and_no_supplied_data(monkeypatch):
    output = bytearray()

    def write(descriptor, data):
        assert descriptor == 99
        output.extend(data[:1])
        return 1

    monkeypatch.setattr(child, 'os', SimpleNamespace(write=write))
    child._write_status(99, b'READY\n')
    child._write_status(99, b'STOPPED\n')
    assert bytes(output) == b'READY\nSTOPPED\n'
    with pytest.raises(ValueError, match='^media_process_api_child_status_invalid$'):
        child._write_status(99, b'private-data\n')
    assert bytes(output) == b'READY\nSTOPPED\n'


@pytest.mark.parametrize('reason', ('parent-command', 'server-stop', 'failed-startup'))
async def test_delivered_stop_during_lifespan_await_aborts_before_listen_and_shuts_down_successful_startup(reason):
    control, events = {'received': False}, []

    async def startup():
        events.append('startup')
        control['received'] = reason != 'server-stop'

    async def shutdown():
        events.append('shutdown')

    server = SimpleNamespace(should_exit=reason == 'server-stop', lifespan=SimpleNamespace(
        should_exit=reason == 'failed-startup', shutdown=shutdown))
    with pytest.raises(RuntimeError, match='^media_process_api_child_startup_aborted$'):
        await child._startup_lifespan_or_abort(server, control, startup)
    assert events == (['startup'] if reason == 'failed-startup' else ['startup', 'shutdown'])


async def test_successful_lifespan_startup_without_parent_stop_has_no_extra_shutdown():
    events = []

    async def startup():
        events.append('startup')

    async def shutdown():
        events.append('unexpected_shutdown')

    server = SimpleNamespace(should_exit=False, lifespan=SimpleNamespace(should_exit=False, shutdown=shutdown))
    assert await child._startup_lifespan_or_abort(server, {'received': False}, startup) is None
    assert events == ['startup']
