"""Actual retained-parent recovery with two held APIs and a ready spare API.

Root alone executes this Windows/PostgreSQL/TCP gate. Every process, socket,
cookie, mailbox, key and database belongs to this synthetic fixture. Supervisor
SQL uses explicit admin SET LOCAL ROLE, not a production controller credential.
Only an exact retained-handle exit/reap permits reconciliation. No TTL, PID
search, replacement registration or client disconnect substitutes for death.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
import json
import os
import secrets
import socket
import subprocess
import threading
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import h11
import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_common._process_ownership_windows import VerifiedOwnedProcessExit
from messenger_common.media_process_bootstrap import MAX_BOOTSTRAP_FRAME_BYTES
from messenger_platform_api import conversation_models as conversations, models
from messenger_platform_api.db import tenant_session
from messenger_platform_api.media_blob_crypto import MediaKeyRing
from messenger_platform_api.media_process_supervisor import capture_owned_media_process
from test_media_process_storage import _rpc as _process_rpc, _upgrade
from test_media_storage_quarantine import _audit_math, quarantine_scratch as _raw_quarantine_fixture
from test_media_upload_disconnect import _close_socket
from test_media_upload_http import BODY, _assert_ciphertext_decrypts, _body, _error_code, _public, _status, _usage
from test_media_upload_tcp import ROOT, TcpCase, _assert_no_held, _authenticate, _child_environment, _identity_url, _wire


raw_quarantine_scratch = _raw_quarantine_fixture
_HEADER_LIMIT, _RESPONSE_LIMIT = 16384, 65536
_OWNER_ENVIRONMENT = {"MEDIA_RECOVERY_DOMAIN_ID", "MEDIA_PROCESS_OWNER_ID", "MEDIA_PROCESS_OWNER_SECRET"}


if not __debug__:
    raise RuntimeError("media_process_tcp_checks_disabled")


@dataclass(repr=False)
class StatusRead:
    done: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    value: bytes = b""
    failed: bool = False


@dataclass(repr=False)
class OwnedServer:
    process: subprocess.Popen
    listener: socket.socket
    origin: str
    port: int
    ring: MediaKeyRing
    mail: object
    context: object = None
    capability: object = None
    registered_identity: tuple | None = None
    native_task: asyncio.Task | None = None
    exit_observation: object = None
    readers: list = field(default_factory=list)
    stopped: bool = False


@dataclass(repr=False)
class HeldWire:
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter
    protocol: h11.Connection
    deadline: float
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    first_written: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    offset: int = 0
    failed: bool = False
    expired: bool = False


@dataclass(repr=False)
class RecoveryHarness:
    fixture: object
    folder: object
    servers: list = field(default_factory=list)
    clients: list = field(default_factory=list)
    wires: list = field(default_factory=list)
    transaction_count: int = 0

    @asynccontextmanager
    async def transaction(self):
        # One yielded context is one RPC and its acknowledged COMMIT. This is
        # a synthetic NOLOGIN-role exercise; no controller credential is added.
        async with asyncio.timeout(2), AsyncSession(self.fixture.admin) as session, session.begin():
            await session.execute(sa.text('SET TRANSACTION ISOLATION LEVEL READ COMMITTED'))
            await session.execute(sa.text("SET LOCAL statement_timeout='2s'"))
            await session.execute(sa.text("SET LOCAL lock_timeout='1s'"))
            await session.execute(sa.text('SET LOCAL ROLE "messenger_media_supervisor"'))
            self.transaction_count += 1
            yield session


async def _native_exit(server, timeout):
    # Cancellation never abandons an in-progress retained native observation.
    # The synchronous adapter has its own finite wait/reap deadline.
    if server.native_task is not None:
        raise AssertionError('media_process_tcp_native_observation_overlap')
    task = asyncio.create_task(asyncio.to_thread(server.context.observe_exit, timeout_seconds=timeout),
        name='owned-media-process-native-exit')
    server.native_task = task
    try:
        try:
            observation = await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.shield(task)
            raise
        if observation is not None:
            if (type(observation) is not VerifiedOwnedProcessExit
                    or observation.identity.pid != server.process.pid
                    or server.registered_identity is not None and server.registered_identity != (
                        observation.identity.pid, observation.identity.creation_time_100ns)):
                raise AssertionError('media_process_tcp_native_identity_mismatch')
            server.exit_observation = observation
        return observation
    finally:
        # A shielded worker is settled before any pipe/retained-handle close.
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        server.native_task = None


async def _status_line(server, *, timeout):
    if any(not item.done.is_set() for item in server.readers):
        raise AssertionError('media_process_tcp_status_reader_overlap')
    record = StatusRead()
    descriptor = server.process.stdout.fileno()

    def read():
        try:
            value = bytearray()
            while len(value) < 16:
                part = os.read(descriptor, 1)
                if not part:
                    break
                value.extend(part)
                if part == b'\n':
                    break
            record.value = bytes(value)
        except BaseException:
            record.failed = True
        finally:
            record.done.set()

    record.thread = threading.Thread(target=read, name='owned-media-process-status', daemon=True)
    server.readers.append(record)
    record.thread.start()
    async with asyncio.timeout(timeout):
        while not record.done.is_set():
            await asyncio.sleep(0.01)
    record.thread.join(timeout=0.2)
    if record.failed or record.thread.is_alive():
        raise AssertionError('media_process_tcp_status_read_failed')
    return record.value


async def _supervisor(harness, name, **parameters):
    async with harness.transaction() as session:
        return await _process_rpc(session, name, **parameters)


async def _start_server(harness, label, key, encryption_key):
    fixture = harness.fixture
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server = None
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', 0))
        # Deliberately no listen(): only the child's successful real lifespan
        # startup may turn this bound socket into an accepting API listener.
        assert listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) == 0
        port = listener.getsockname()[1]
        origin = f'http://127.0.0.1:{port}'
        mail = harness.folder / ('synthetic-process-mail-' + label)
        executable, environment = _child_environment(fixture, _identity_url(fixture), origin, mail,
            'synthetic_process_tcp', key)
        ring = MediaKeyRing('synthetic_process_tcp', {'synthetic_process_tcp': key})
        environment['APP_ENCRYPTION_KEY'] = encryption_key
        for name in tuple(environment):
            if name.upper() in _OWNER_ENVIRONMENT:
                environment.pop(name)
        process = subprocess.Popen([executable, '-m', 'scripts.media_process_api_child'], cwd=ROOT,
            env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
        server = OwnedServer(process, listener, origin, port, ring, mail)
        # Append immediately: even capture/registration/bootstrap failure has
        # an exclusively owned process whose lifetime must finish at teardown.
        harness.servers.append(server)
        server.context = capture_owned_media_process(process, domain_id=fixture.domain,
            supervisor_id=fixture.supervisor, supervisor_epoch=1, host_id=fixture.host)
        assert await _native_exit(server, 0) is None
        server.capability = await server.context.register(harness.transaction)
        async with asyncio.timeout(2), fixture.admin.connect() as connection:
            row = (await connection.execute(sa.text('SELECT domain_id,supervisor_id,supervisor_epoch,host_id,'
                'driver,native_pid,native_birth,state FROM public.media_process_owners WHERE owner_id=:owner'),
                {'owner': server.capability.owner_id})).one()
            assert (row.domain_id, row.supervisor_id, row.supervisor_epoch, row.host_id, row.driver, row.state) == (
                fixture.domain, fixture.supervisor, 1, fixture.host, 'windows-retained-v1', 'alive')
            assert row.native_pid == process.pid and 0 < row.native_birth <= (1 << 64) - 1
            server.registered_identity = row.native_pid, int(row.native_birth)
        # The exact private capability and socket are transferred only after
        # register() returned through the transaction's COMMIT acknowledgment.
        parameters = server.capability._sql_parameters()
        frame = json.dumps({'version': 1, 'domain_uuid': str(server.capability.domain_id),
            'owner_uuid': str(server.capability.owner_id), 'owner_secret': parameters['owner_secret'],
            'socket_share': base64.b64encode(listener.share(process.pid)).decode('ascii')},
            separators=(',', ':')).encode('ascii') + b'\n'
        if len(frame) > MAX_BOOTSTRAP_FRAME_BYTES:
            raise AssertionError('media_process_tcp_bootstrap_unbounded')
        process.stdin.write(frame)
        process.stdin.flush()
        frame = parameters = None
        assert await _status_line(server, timeout=20) == b'READY\n'
        assert await _native_exit(server, 0) is None
        listener.close()
        assert listener.fileno() == -1
        return server
    finally:
        if server is None:
            listener.close()


def _new_client(harness, server, *, previous=None, workspace=None):
    headers = {'Origin': server.origin, 'X-MP-Bootstrap': '1'}
    cookies = None
    if previous is not None:
        cookies = httpx.Cookies(previous.cookies)
        headers['X-CSRF-Token'] = previous.headers['X-CSRF-Token']
    if workspace is not None:
        headers['X-Workspace-ID'] = str(workspace)
    client = httpx.AsyncClient(base_url=server.origin, trust_env=False, http2=False, cookies=cookies,
        headers=headers, timeout=httpx.Timeout(10, connect=2),
        limits=httpx.Limits(max_connections=2, max_keepalive_connections=1))
    harness.clients.append(client)
    return client


async def _second_case(harness, first, server, client):
    me = await client.get('/v1/auth/me')
    _status(me, 200)
    if me.json().get('id') != str(first.user) or me.json().get('mfa_verified') is not True:
        raise AssertionError('media_process_tcp_same_mfa_user_missing')
    response = await client.post('/v1/workspaces', json={'name': 'Synthetic process second tenant', 'region': 'local'})
    _status(response, 201)
    tenant = UUID(response.json()['id'])
    client.headers['X-Workspace-ID'] = str(tenant)
    response = await client.post('/v1/accounts', json={'name': 'Synthetic process second account', 'connector_type': 'simulator'})
    _status(response, 201)
    account = UUID(response.json()['id'])
    _status(await client.post(f'/v1/accounts/{account}/start'), 200)
    conversation = uuid4()
    async with tenant_session(harness.fixture.runtime, tenant) as session:
        membership = await session.scalar(sa.select(models.memberships.c.id).where(
            models.memberships.c.tenant_id == tenant, models.memberships.c.user_id == first.user))
        if membership is None:
            raise AssertionError('media_process_tcp_second_membership_missing')
        await session.execute(conversations.conversations.insert().values(id=conversation, tenant_id=tenant,
            account_id=account, destination_kind='chat', destination_id='synthetic-process-' + uuid4().hex, synthetic=True))
    return TcpCase(harness.fixture, server, client, server.ring, tenant, account, conversation,
        first.user, UUID(str(membership)))


async def _reserve(case, key):
    response = await case.client.post('/v1/media/uploads', json=_body(case), headers={'Idempotency-Key': key})
    _status(response, 201)
    value = response.json()
    _public(value, allow_ticket=True)
    return UUID(value['upload_id']), value['upload_ticket']


async def _drip(wire):
    try:
        while not wire.stop.is_set():
            if asyncio.get_running_loop().time() >= wire.deadline or wire.offset + 64 >= min(4096, len(BODY)):
                wire.expired = True
                return
            async with asyncio.timeout(0.5):
                wire.writer.write(wire.protocol.send(h11.Data(data=BODY[wire.offset:wire.offset + 64])))
                await wire.writer.drain()
            wire.offset += 64
            wire.first_written.set()
            try:
                await asyncio.wait_for(wire.stop.wait(), 0.25)
            except TimeoutError:
                pass
    except Exception:
        wire.failed = True
        wire.first_written.set()


async def _open_held(harness, case, upload, ticket, deadline):
    writer = None
    try:
        async with asyncio.timeout(2):
            request = case.client.build_request('PUT', f'/v1/media/uploads/{upload}/content', content=b'', headers={
                'Content-Type': 'application/octet-stream', 'Content-Length': str(len(BODY)),
                'X-Media-Upload-Ticket': ticket, 'Expect': '100-continue', 'Connection': 'close'})
            protocol = h11.Connection(h11.CLIENT, max_incomplete_event_size=_HEADER_LIMIT)
            outbound = protocol.send(h11.Request(method=b'PUT', target=request.url.raw_path, headers=request.headers.raw))
            if len(outbound) > _HEADER_LIMIT:
                raise AssertionError('media_process_tcp_headers_unbounded')
            reader, writer = await asyncio.open_connection('127.0.0.1', case.server.port, limit=_HEADER_LIMIT)
            writer.write(outbound)
            await writer.drain()
            while True:
                event = protocol.next_event()
                if event is h11.NEED_DATA:
                    protocol.receive_data(await reader.read(_HEADER_LIMIT))
                elif isinstance(event, h11.InformationalResponse) and event.status_code == 100:
                    wire = HeldWire(reader, writer, protocol, deadline)
                    harness.wires.append(wire)
                    wire.task = asyncio.create_task(_drip(wire), name='owned-media-process-correct-prefix')
                    await wire.first_written.wait()
                    if wire.failed or wire.offset != 64:
                        raise AssertionError('media_process_tcp_first_prefix_failed')
                    return wire
                else:
                    raise AssertionError('media_process_tcp_real_continue_missing')
    except BaseException:
        if writer is not None:
            await _close_socket(writer)
        raise


async def _stop_drip(wire):
    wire.stop.set()
    if wire.task is not None:
        await asyncio.wait_for(asyncio.shield(wire.task), 1)


async def _finish(wire):
    await _stop_drip(wire)
    if wire.failed or wire.expired or not 0 < wire.offset < len(BODY):
        raise AssertionError('media_process_tcp_live_prefix_not_preserved')
    for offset in range(wire.offset, len(BODY), 32768):
        wire.writer.write(wire.protocol.send(h11.Data(data=BODY[offset:offset + 32768])))
        await wire.writer.drain()
    wire.writer.write(wire.protocol.send(h11.EndOfMessage()))
    await wire.writer.drain()
    status, output = None, bytearray()
    while True:
        event = wire.protocol.next_event()
        if event is h11.NEED_DATA:
            wire.protocol.receive_data(await wire.reader.read(_HEADER_LIMIT))
        elif isinstance(event, h11.Response):
            if status is not None:
                raise AssertionError('media_process_tcp_duplicate_final_response')
            status = event.status_code
            headers = list(event.headers)
            if (b'cache-control', b'no-store') not in headers or (b'x-content-type-options', b'nosniff') not in headers:
                raise AssertionError('media_process_tcp_safe_headers_missing')
        elif isinstance(event, h11.Data):
            output.extend(event.data)
            if status is None or len(output) > _RESPONSE_LIMIT:
                raise AssertionError('media_process_tcp_final_body_unbounded')
        elif isinstance(event, h11.EndOfMessage):
            value = json.loads(output)
            _public(value)
            if status != 202 or value.get('state') != 'quarantined':
                raise AssertionError('media_process_tcp_encrypted_commit_failed')
            return
        else:
            raise AssertionError('media_process_tcp_final_response_incomplete')


async def _state(case, upload):
    async with asyncio.timeout(2), case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        row = (await connection.execute(sa.text('SELECT r.state,r.lease_id,r.generation,r.deadline,r.session_id,'
            'clock_timestamp()<r.deadline AS before_deadline,u.uploader_session_id,u.uploader_user_id,'
            'u.uploader_membership_id,u.tenant_id,u.account_id,u.conversation_id,b.owner_id,b.domain_id,'
            'b.lease_id AS bound_lease,b.generation AS bound_generation,b.session_id AS bound_session,'
            'b.user_id AS bound_user,b.membership_id AS bound_member,b.tenant_id AS bound_tenant,'
            'b.account_id AS bound_account,b.conversation_id AS bound_conversation,'
            '(SELECT count(*) FROM public.media_blobs WHERE upload_id=:upload) AS blobs,'
            '(SELECT count(*) FROM public.media_scan_jobs WHERE upload_id=:upload) AS jobs '
            'FROM public.media_receive_controls r JOIN public.media_uploads u ON u.id=r.upload_id '
            'LEFT JOIN public.media_receive_ownership b ON b.upload_id=r.upload_id WHERE r.upload_id=:upload'),
            {'upload': upload})).mappings().one()
        value = dict(row)
    if (value['tenant_id'], value['account_id'], value['conversation_id'], value['uploader_user_id'],
            value['uploader_membership_id']) != (case.tenant, case.account, case.conversation, case.user, case.membership):
        raise AssertionError('media_process_tcp_upload_scope_changed')
    if value['session_id'] != value['uploader_session_id']:
        raise AssertionError('media_process_tcp_original_session_changed')
    return value


def _held(value, case, owner, generation):
    if (value['state'] != 'held' or value['generation'] != generation or not value['before_deadline']
            or value['owner_id'] != owner.owner_id or value['domain_id'] != owner.domain_id
            or value['bound_lease'] != value['lease_id'] or value['bound_generation'] != generation
            or value['bound_session'] != value['session_id'] or value['bound_user'] != case.user
            or value['bound_member'] != case.membership or value['bound_tenant'] != case.tenant
            or value['bound_account'] != case.account or value['bound_conversation'] != case.conversation
            or value['blobs'] != 0 or value['jobs'] != 0):
        raise AssertionError('media_process_tcp_exact_held_binding_missing')


async def _global_count(case, session, expected):
    async with asyncio.timeout(2), case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
        row = (await connection.execute(sa.text('SELECT user_id,held,measured_held,'
            "(SELECT count(*) FROM public.media_receive_controls WHERE session_id=:session AND state='held') AS controls,"
            '(SELECT count(*) FROM public.media_receive_ownership WHERE session_id=:session) AS bindings,'
            '(SELECT coalesce(sum(receives),0) FROM public.media_tenant_usage) AS receives '
            'FROM public.media_receive_sessions WHERE session_id=:session'), {'session': session})).one()
    if row.user_id != case.user or tuple(row)[1:] != (expected,) * 5:
        raise AssertionError('media_process_tcp_global_session_meter_mismatch')


async def _denied(case, upload, ticket):
    reply = await _wire(case, f'/v1/media/uploads/{upload}/content', ticket)
    _error_code(reply.payload, 'media_receive_limit')
    if reply.status != 429 or reply.informationals or reply.body_bytes_sent != 0:
        raise AssertionError('media_process_tcp_third_receive_was_not_headers_only_denied')


async def _graceful_stop(server):
    server.process.stdin.write(b'stop\n')
    server.process.stdin.flush()
    server.process.stdin.close()
    if await _status_line(server, timeout=8) != b'STOPPED\n':
        raise AssertionError('media_process_tcp_graceful_drain_marker_missing')
    proof = await _native_exit(server, 5)
    if proof is None or proof.exit_code != 0 or server.process.returncode != 0:
        raise AssertionError('media_process_tcp_graceful_native_exit_missing')
    server.stopped = True


def _emergency_process_cleanup(process):
    # Root permits this exact-Popen emergency path only when capture or native
    # control failed. It always fails qualification and cannot attest SQL death.
    try:
        process.terminate()
    except OSError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)


async def _cleanup(harness):
    failed = False
    for wire in harness.wires:
        try:
            await _stop_drip(wire)
        except (Exception, asyncio.CancelledError):
            failed = True
            if wire.task is not None and not wire.task.done():
                wire.task.cancel()
            if wire.task is not None:
                # Client drips use cooperative asyncio I/O and do not suppress
                # cancellation. Settle the exact task before closing its writer.
                await asyncio.gather(wire.task, return_exceptions=True)
        finally:
            try:
                await _close_socket(wire.writer)
            except Exception:
                failed = True
    for client in harness.clients:
        try:
            await asyncio.wait_for(client.aclose(), 2)
        except Exception:
            failed = True
    for server in harness.servers:
        physical_exit = server.exit_observation is not None
        try:
            if server.native_task is not None:
                try:
                    await asyncio.shield(server.native_task)
                except Exception:
                    failed = True
                if not server.native_task.done():
                    raise AssertionError('media_process_tcp_native_worker_not_settled')
                server.native_task = None
            if server.context is None:
                # This is cleanup only, with no fake supervisor attestation.
                failed = True
                await asyncio.to_thread(_emergency_process_cleanup, server.process)
                physical_exit = True
            else:
                native_failed = False
                try:
                    if server.exit_observation is None:
                        try:
                            if server.process.stdin is not None and not server.process.stdin.closed:
                                server.process.stdin.write(b'stop\n')
                                server.process.stdin.flush()
                                server.process.stdin.close()
                        except (BrokenPipeError, OSError):
                            pass
                        proof = await _native_exit(server, 8)
                        if proof is None:
                            server.context.request_termination()
                            proof = await _native_exit(server, 3)
                        if proof is None:
                            raise AssertionError('media_process_tcp_owned_child_exit_unproven')
                    physical_exit = True
                except Exception:
                    # A failed native controller cannot attest SQL death.
                    # Root authorizes exact-Popen emergency cleanup only after
                    # every observation worker has settled. It always fails
                    # qualification and never feeds reconcile()/mark-dead.
                    failed = native_failed = True
                    if server.native_task is not None:
                        try:
                            await asyncio.shield(server.native_task)
                        except Exception:
                            pass
                        if not server.native_task.done():
                            raise AssertionError('media_process_tcp_native_worker_not_settled')
                        server.native_task = None
                    await asyncio.to_thread(_emergency_process_cleanup, server.process)
                    physical_exit = True
                if not native_failed:
                    await server.context.reconcile(harness.transaction)
        except Exception:
            failed = True
        finally:
            # The normal/native failure path must never close or reuse a pipe
            # descriptor while its bounded reader still owns a blocking read.
            for record in server.readers:
                if record.thread.ident is not None:
                    record.thread.join(timeout=1)
                if record.thread.is_alive():
                    failed = True
            if physical_exit and all(not record.thread.is_alive() for record in server.readers):
                for stream in (server.process.stdin, server.process.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            failed = True
            try:
                server.listener.close()
            except OSError:
                failed = True
            if server.context is not None:
                try:
                    server.context.close()
                except Exception:
                    failed = True
    for wire in harness.wires:
        if wire.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(wire.task), 1)
            except (Exception, asyncio.CancelledError):
                failed = True
    if failed:
        raise AssertionError('media_process_tcp_owned_cleanup_failed') from None


@pytest.fixture
async def recovery_harness(raw_quarantine_scratch, tmp_path):
    assert os.name == 'nt', 'Actual Windows retained ownership is required; Linux remains unqualified'
    fixture = raw_quarantine_scratch
    await _upgrade(fixture)
    async with fixture.admin.connect() as connection:
        head = await connection.scalar(sa.text('SELECT version_num FROM public.alembic_version'))
        owned = (await connection.execute(sa.text("SELECT current_database(),shobj_description(oid,'pg_database') "
            'FROM pg_database WHERE datname=current_database()'))).one()
        if head != '0030' or tuple(owned) != (fixture.database, fixture.marker):
            raise AssertionError('media_process_tcp_owned_clone_identity_invalid')
    fixture.domain, fixture.supervisor, fixture.host = uuid4(), uuid4(), uuid4()
    harness = RecoveryHarness(fixture, tmp_path)
    assert await _supervisor(harness, 'media_process_domain_activate', expected=None, new=fixture.domain) == {
        'activated': True, 'domain_id': str(fixture.domain)}
    try:
        yield harness
    finally:
        cleanup = asyncio.create_task(_cleanup(harness), name='owned-media-process-recovery-cleanup')
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await asyncio.shield(cleanup)
            raise


async def test_actual_three_ready_api_same_session_native_death_reap_and_spare_remain_globally_capped(recovery_harness):
    harness = recovery_harness
    try:
        key, encryption = secrets.token_bytes(32), Fernet.generate_key().decode('ascii')
        first_server = await _start_server(harness, 'first', key, encryption)
        second_server = await _start_server(harness, 'second', key, encryption)
        spare_server = await _start_server(harness, 'ready-spare', key, encryption)
        assert len({server.capability.owner_id for server in (first_server, second_server, spare_server)}) == 3
        first_client = _new_client(harness, first_server)
        first = await _authenticate(harness.fixture, first_server, first_client)
        second_client = _new_client(harness, second_server, previous=first_client)
        second = await _second_case(harness, first, second_server, second_client)
        spare_client = _new_client(harness, spare_server, previous=first_client, workspace=second.tenant)
        spare = replace(second, server=spare_server, client=spare_client, ring=spare_server.ring)
        replacement_client = _new_client(harness, spare_server, previous=first_client, workspace=first.tenant)
        replacement = replace(first, server=spare_server, client=replacement_client, ring=spare_server.ring)
        assert first.tenant != second.tenant and first.user == second.user
        first_upload, first_ticket = await _reserve(first, 'synthetic-process-first')
        second_upload, second_ticket = await _reserve(second, 'synthetic-process-second')
        third_upload, third_ticket = await _reserve(second, 'synthetic-process-third')

        # All three genuine API children are READY before BODY intake. The
        # spare has no local receive at the first two global-limit probes; after
        # retry it has one. Thus its local per-session limit2 cannot mask the
        # actual PostgreSQL limit2 with an earlier process-capacity rejection.
        # This is admission by an already ready spare, not a fresh child spawn
        # after death. Authentication, workspaces and reservations precede BODY.
        # Proper-prefix drips prevent the real two-second idle policy from
        # releasing either hold while the bounded native/SQL sequence runs.
        deadline = asyncio.get_running_loop().time() + 12
        async with asyncio.timeout_at(deadline):
            first_wire = await _open_held(harness, first, first_upload, first_ticket, deadline)
            second_wire = await _open_held(harness, second, second_upload, second_ticket, deadline)
            original = await _state(first, first_upload)
            other = await _state(second, second_upload)
            _held(original, first, first_server.capability, 1)
            _held(other, second, second_server.capability, 1)
            assert original['session_id'] == other['session_id']
            session = original['session_id']
            await _global_count(first, session, 2)
            await _denied(spare, third_upload, third_ticket)
            assert not first_wire.failed and not second_wire.failed

            first_server.context.request_termination()
            proof = await _native_exit(first_server, 3)
            assert type(proof) is VerifiedOwnedProcessExit and proof.exit_code != 0
            assert await _status_line(first_server, timeout=1) == b''
            await _stop_drip(first_wire)
            await _close_socket(first_wire.writer)
            # Physical death alone has not changed durable state or returned
            # admission capacity. No SQL death fence/reap has run yet.
            still_held = await _state(first, first_upload)
            _held(still_held, first, first_server.capability, 1)
            assert (still_held['lease_id'], still_held['deadline']) == (original['lease_id'], original['deadline'])
            async with harness.fixture.admin.connect() as connection:
                assert await connection.scalar(sa.text('SELECT state FROM public.media_process_owners WHERE owner_id=:owner'),
                    {'owner': first_server.capability.owner_id}) == 'alive'
            await _global_count(second, session, 2)
            await _denied(spare, third_upload, third_ticket)

            assert await first_server.context.reconcile(harness.transaction) == 1
            released = await _state(first, first_upload)
            assert released['state'] == 'idle' and released['owner_id'] is None and released['before_deadline']
            assert released['blobs'] == released['jobs'] == 0
            assert (released['lease_id'], released['generation'], released['deadline']) == (
                original['lease_id'], 1, original['deadline'])
            await _global_count(second, session, 1)
            usage = await _usage(first)
            assert usage[0] == len(BODY) and usage[1] == 0 and usage[2] + usage[3] == 65536

            replacement_wire = await _open_held(harness, replacement, first_upload, first_ticket, deadline)
            renewed = await _state(replacement, first_upload)
            _held(renewed, replacement, spare_server.capability, 2)
            assert renewed['lease_id'] != original['lease_id'] and renewed['session_id'] == session
            _held(await _state(second, second_upload), second, second_server.capability, 1)
            await _global_count(second, session, 2)
            await _denied(spare, third_upload, third_ticket)

            for lease, generation in ((original['lease_id'], 1), (original['lease_id'], 1), (renewed['lease_id'], 2)):
                assert await _supervisor(harness, 'media_process_receive_reap', domain=harness.fixture.domain,
                    owner=first_server.capability.owner_id, upload=first_upload, lease=lease,
                    generation=generation) == {'released': False}
            transaction_count = harness.transaction_count
            assert await first_server.context.reconcile(harness.transaction) == 0
            assert harness.transaction_count == transaction_count
            with pytest.raises(RuntimeError, match='^media_process_supervisor_unavailable$'):
                await first_server.context.register(harness.transaction)
            assert harness.transaction_count == transaction_count
            after_stale = await _state(replacement, first_upload)
            _held(after_stale, replacement, spare_server.capability, 2)
            assert (after_stale['lease_id'], after_stale['deadline']) == (renewed['lease_id'], renewed['deadline'])
            await _global_count(second, session, 2)
            await _finish(replacement_wire)
            await _finish(second_wire)

        await _assert_no_held(harness.fixture)
        third = await _state(second, third_upload)
        assert third['state'] == 'idle' and third['generation'] == 0 and third['lease_id'] is None
        assert third['owner_id'] is None and third['blobs'] == third['jobs'] == 0
        await _assert_ciphertext_decrypts(replacement, str(first_upload))
        await _assert_ciphertext_decrypts(second, str(second_upload))
        async with harness.fixture.admin.connect() as connection:
            for upload, generation in ((first_upload, 2), (second_upload, 1)):
                row = (await connection.execute(sa.text('SELECT state,generation FROM public.media_receive_controls '
                    'WHERE upload_id=:upload'), {'upload': upload})).one()
                assert tuple(row) == ('committed', generation)
                for table in ('media_blobs', 'media_scan_jobs'):
                    assert await connection.scalar(sa.text('SELECT count(*) FROM public.' + table + ' WHERE upload_id=:upload'),
                        {'upload': upload}) == 1
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_receive_ownership')) == 0
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_process_owners WHERE owner_id=:owner'),
                {'owner': first_server.capability.owner_id}) == 0
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_blobs WHERE upload_id=:upload'),
                {'upload': third_upload}) == 0
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_scan_jobs WHERE upload_id=:upload'),
                {'upload': third_upload}) == 0
        await _audit_math(harness.fixture)
        for server in (second_server, spare_server):
            await _graceful_stop(server)
            assert await server.context.reconcile(harness.transaction) == 0
        await _assert_no_held(harness.fixture)
        async with harness.fixture.admin.connect() as connection:
            assert await connection.scalar(sa.text('SELECT count(*) FROM public.media_process_owners')) == 0
    except asyncio.CancelledError:
        raise
    except Exception:
        # Request builders, h11, SQLAlchemy and HTTPX may carry cookies/tickets,
        # URLs, SQL parameters or bodies. Report a fixed private gate failure.
        raise AssertionError('media_process_tcp_recovery_gate_failed') from None
