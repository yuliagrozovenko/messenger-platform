"""Unintegrated owned scanner SQL transport; no connections or tasks at import.

Trusted connector contract is specific to qualified asyncpg0.31.0: a fresh,
exclusive direct connection, no pool/proxy/cache/listeners/background users and
command_timeout=None. Its configuration/credentials belong to separate startup.
No server operation is retried. Decoding alone never publishes an uncommitted
receipt; unknown transport/physical settlement permanently poisons this owner.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import inspect
import math
import re
import threading
from uuid import UUID

import asyncpg

from .media_scan_receipts import ScanReceiptCodec, ScanReceiptError
from .media_scan_types import CleanupFinish, ScanClaim, ScanClaimRequest, ScanDescriptor, ScanObservation
from .media_scan_worker import ScanStoreUnsettled


__all__ = ["ScannerSqlStore", "ScanStoreError"]
INTEGRATION_APPROVED = False
_ROLE = "messenger_media_scanner"
_NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}\Z", re.ASCII)
_ERRORS = frozenset(("media_scan_store_invalid", "media_scan_store_busy", "media_scan_store_closed",
                     "media_scan_store_unavailable", "media_scan_store_protocol_invalid"))
_INPUT_ERRORS = (AttributeError, KeyError, TypeError, ValueError, OverflowError)
_SERVER_ERRORS = frozenset(("23502", "23503", "23505", "23514", "42501", "55P03", "57014",
                            "40001", "40P01", "P0001", "P0002", "22P02"))
_DISCOVER = "SELECT public.media_scan_discover($1::uuid,$2::uuid,$3::text,$4::timestamptz,$5::uuid,$6::integer)::text"
_CLAIM = "SELECT public.media_scan_claim($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::uuid,$7::bytea,$8::boolean)::text"
_READ = "SELECT * FROM public.media_scan_read_envelope($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint) LIMIT 2"
_FIND = "SELECT public.media_scan_find_observation($1::uuid,$2::uuid,$3::uuid,$4::bigint,$5::uuid,$6::text)::text"
_CAPTURE = "SELECT public.media_scan_capture($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint,$8::uuid,$9::text,$10::jsonb,$11::jsonb)::text"
_PROJECT = "SELECT public.media_scan_project($1::uuid,$2::uuid,$3::uuid,$4::bigint,$5::uuid,$6::text)::text"
_FINISH = "SELECT public.media_scan_finish($1::uuid,$2::uuid,$3::uuid,$4::uuid,$5::uuid,$6::bytea,$7::bigint,$8::uuid,$9::text)::text"
_CALLS = frozenset((_DISCOVER, _CLAIM, _READ, _FIND, _CAPTURE, _PROJECT, _FINISH))
_SETTINGS = "SELECT pg_catalog.set_config('search_path','pg_catalog',true),pg_catalog.set_config('row_security','on',true),pg_catalog.set_config('statement_timeout',$1::pg_catalog.text,true),pg_catalog.set_config('lock_timeout',$2::pg_catalog.text,true)"
_CONTEXT = """SELECT pg_catalog.current_database()::text AS database_name,current_user::text AS current_role,
    session_user::text AS session_role,pg_catalog.pg_backend_pid()::bigint AS backend_pid,
    (SELECT oid::bigint FROM pg_catalog.pg_database WHERE datname=pg_catalog.current_database()) AS database_oid,
    pg_catalog.current_setting('transaction_isolation') AS isolation,pg_catalog.current_setting('transaction_read_only') AS read_only,
    pg_catalog.current_schemas(true) AS schemas,pg_catalog.current_setting('server_encoding') AS encoding,
    pg_catalog.current_setting('row_security') AS row_security,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='statement_timeout') AS statement_ms,
    (SELECT setting::bigint FROM pg_catalog.pg_settings WHERE name='lock_timeout') AS lock_ms,
    r.rolcanlogin,r.rolinherit,r.rolsuper,r.rolcreatedb,r.rolcreaterole,r.rolreplication,r.rolbypassrls,
    EXISTS(SELECT 1 FROM pg_catalog.pg_auth_members WHERE member=r.oid OR roleid=r.oid) AS memberships
    FROM pg_catalog.pg_roles r WHERE r.rolname=current_user"""
_CONTEXT_FIELDS = frozenset(("database_name", "current_role", "session_role", "backend_pid", "database_oid",
    "isolation", "read_only", "schemas", "encoding", "row_security", "statement_ms", "lock_ms", "rolcanlogin",
    "rolinherit", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "memberships"))


class ScanStoreError(RuntimeError):
    """Fixed code only; SQL, parameters and underlying exceptions stay private."""

    def __init__(self, code="media_scan_store_invalid"):
        if type(code) is not str or code not in _ERRORS:
            code = "media_scan_store_invalid"
        self.code = code
        super().__init__(code)


def _require(value, code="media_scan_store_invalid"):
    if value is not True:
        raise ScanStoreError(code) from None


def _consume(task):
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


class _Owned:
    __slots__ = ("deadline", "query", "parameters", "context", "connection", "prepared", "task",
                 "cleanup_task", "forward_coroutine", "cleanup_coroutine", "cleanup_deadline",
                 "stop", "connect_started", "unsafe", "wire_unknown",
                 "commit_sent", "commit_ack", "commit_unknown", "rollback_ack", "closed")

    def __init__(self, deadline, query, parameters, context):
        self.deadline, self.query, self.parameters, self.context = deadline, query, parameters, context
        self.connection = self.prepared = self.task = self.cleanup_task = self.cleanup_deadline = None
        self.forward_coroutine = self.cleanup_coroutine = None
        self.stop = self.connect_started = self.wire_unknown = False
        self.unsafe = True  # Becomes false only after the fresh-session guard.
        self.commit_sent = self.commit_ack = self.commit_unknown = self.rollback_ack = self.closed = False

    def __repr__(self):
        return "<ScannerSqlOperation private>"

    def __copy__(self):
        raise TypeError("media_scan_store_private")

    def __deepcopy__(self, _memo):
        raise TypeError("media_scan_store_private")

    def __reduce_ex__(self, _protocol):
        raise TypeError("media_scan_store_private")

    def __getstate__(self):
        raise TypeError("media_scan_store_private")


class ScannerSqlStore:
    """One fixed scope and one owned operation; poisoned state never resets."""

    __slots__ = ("_connector", "_tenant", "_account", "_worker", "_database", "_codec",
                 "_lock", "_closed", "_poisoned", "_owned")

    def __init__(self, connector, *, tenant_id: UUID, account_id: UUID, worker_id: UUID,
                 expected_database: str):
        _require(not any(hasattr(self, name) for name in ScannerSqlStore.__slots__) and callable(connector)
                 and type(expected_database) is str and _NAME.fullmatch(expected_database) is not None)
        try:
            codec = ScanReceiptCodec(tenant_id, account_id, worker_id)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None
        lock = threading.Lock()
        self._connector, self._codec = connector, codec
        self._tenant, self._account, self._worker, self._database = tenant_id, account_id, worker_id, expected_database
        self._lock, self._closed, self._poisoned, self._owned = lock, False, False, None

    def __repr__(self):
        return "<ScannerSqlStore private>"

    def __copy__(self):
        raise TypeError("media_scan_store_private")

    def __deepcopy__(self, _memo):
        raise TypeError("media_scan_store_private")

    def __reduce_ex__(self, _protocol):
        raise TypeError("media_scan_store_private")

    def __getstate__(self):
        raise TypeError("media_scan_store_private")

    @property
    def poisoned(self):
        return self._poisoned

    @property
    def closed(self):
        return self._closed

    def _check(self, op):
        if op.stop or asyncio.get_running_loop().time() >= op.deadline:
            raise TimeoutError() from None

    def _start(self, op, *, cleanup=False):
        coroutine = self._settle(op) if cleanup else self._forward(op)
        if cleanup:
            op.cleanup_coroutine = coroutine
        else:
            op.forward_coroutine = coroutine
        task = None
        try:
            task = asyncio.create_task(coroutine)
            if cleanup:
                op.cleanup_task = task
            else:
                op.task = task
            task.add_done_callback(_consume)
        except BaseException:
            op.stop = True
            self._poisoned = True
            if task is None and inspect.getcoroutinestate(coroutine) == inspect.CORO_CREATED:
                coroutine.close()  # Unstarted local object only; no server I/O.
            raise ScanStoreUnsettled() from None

    def _fresh(self, op):
        connection = op.connection
        # Version-bound no-background-task contract, not backend-death proof.
        valid = (connection.is_closed() is False and connection.is_in_transaction() is False
            and connection._proxy is None and connection._top_xact is None
            and connection._config.command_timeout is None and connection._config.statement_cache_size == 0
            and connection._stmt_cache_enabled is False
            and type(connection._stmts_to_close) is set and not connection._stmts_to_close
            and type(connection._cancellations) is set and not connection._cancellations
            and type(connection._listeners) is dict and not connection._listeners
            and type(connection._log_listeners) is set and not connection._log_listeners
            and type(connection._termination_listeners) is set and not connection._termination_listeners
            and type(connection._query_loggers) is set and not connection._query_loggers)
        if not valid:
            raise ScanStoreUnsettled() from None
        op.unsafe = False

    async def _query(self, op, mode, statement, parameters=()):
        self._check(op)
        try:
            if mode == "execute":
                result = await op.connection.execute(statement, *parameters)
            elif mode == "row":
                result = await op.connection.fetchrow(statement, *parameters)
            elif mode == "prepare":
                result = await op.connection.prepare(statement, name="media_scan_rpc")
                op.prepared = result  # Retain even if stop/deadline now rejects.
            else:
                raise ScanStoreError("media_scan_store_protocol_invalid")
        except BaseException as error:
            if not (isinstance(error, asyncpg.PostgresError) and type(error.sqlstate) is str
                    and error.sqlstate in _SERVER_ERRORS):
                op.wire_unknown = True
            raise
        self._check(op)
        return result

    async def _business(self, op):
        self._check(op)
        try:
            if op.query == _READ:
                result = await op.prepared.fetch(*op.parameters)
            else:
                result = await op.prepared.fetchval(*op.parameters)
        except BaseException as error:
            if not (isinstance(error, asyncpg.PostgresError) and type(error.sqlstate) is str
                    and error.sqlstate in _SERVER_ERRORS):
                op.wire_unknown = True
            raise
        self._check(op)
        return result

    def _context(self, row):
        _require(row is not None, "media_scan_store_protocol_invalid")
        row = dict(row)
        _require(all(type(key) is str for key in row) and set(row) == _CONTEXT_FIELDS,
                 "media_scan_store_protocol_invalid")
        _require(row["database_name"] == self._database and row["current_role"] == row["session_role"] == _ROLE
            and row["isolation"] == "read committed" and row["read_only"] == "off"
            and row["schemas"] == ["pg_catalog"] and row["encoding"] == "UTF8" and row["row_security"] == "on"
            and type(row["backend_pid"]) is int and row["backend_pid"] > 0
            and type(row["database_oid"]) is int and 1 <= row["database_oid"] <= 4294967295
            and type(row["statement_ms"]) is int and 1 <= row["statement_ms"] <= 2000
            and type(row["lock_ms"]) is int and 1 <= row["lock_ms"] <= min(1000, row["statement_ms"])
            and row["rolcanlogin"] is True and all(row[key] is False for key in
                ("rolinherit", "rolsuper", "rolcreatedb", "rolcreaterole", "rolreplication", "rolbypassrls", "memberships")),
            "media_scan_store_protocol_invalid")
        return row["database_oid"], row["backend_pid"], row["current_role"], row["session_role"]

    async def _settings(self, op):
        self._check(op)
        milliseconds = min(2000, int((op.deadline - asyncio.get_running_loop().time()) * 1000))
        if milliseconds < 1:
            raise TimeoutError() from None
        await self._query(op, "row", _SETTINGS, (str(milliseconds), str(min(1000, milliseconds))))

    def _decode(self, op, raw):
        if op.query == _DISCOVER:
            return self._codec.decode_discover(raw, purpose=op.context)
        if op.query == _CLAIM:
            return self._codec.decode_claim(raw, op.context)
        if op.query == _READ:
            return self._codec.decode_envelope([dict(row) for row in raw], op.context)
        if op.query == _CAPTURE:
            return self._codec.decode_capture(raw, op.context)
        if op.query == _FIND:
            return self._codec.decode_find(raw, op.context)
        if op.query == _PROJECT:
            return self._codec.decode_project(raw, op.context)
        return self._codec.decode_finish(raw, op.context)

    async def _forward(self, op):
        self._check(op)
        op.connect_started = True
        try:
            op.connection = await self._connector(timeout=op.deadline - asyncio.get_running_loop().time())
        except BaseException:
            op.wire_unknown = True
            raise
        self._fresh(op)
        self._check(op)
        _require(await self._query(op, "execute", "BEGIN ISOLATION LEVEL READ COMMITTED READ WRITE") == "BEGIN",
                 "media_scan_store_protocol_invalid")
        await self._settings(op)
        context = self._context(await self._query(op, "row", _CONTEXT))
        _require(op.connection.is_in_transaction() is True, "media_scan_store_protocol_invalid")
        await self._settings(op)
        await self._query(op, "prepare", op.query)
        await self._settings(op)
        raw = await self._business(op)
        candidate = self._decode(op, raw)
        self._check(op)
        _require(self._context(await self._query(op, "row", _CONTEXT)) == context,
                 "media_scan_store_protocol_invalid")
        await self._settings(op)
        self._check(op)
        op.commit_sent = True
        try:
            tag = await op.connection.execute("COMMIT")
        except BaseException:
            op.commit_unknown = True
            raise
        if tag != "COMMIT":
            op.commit_unknown = True
            raise ScanStoreUnsettled() from None
        op.commit_ack = True  # Record the exact ACK before checking stop/deadline.
        if op.connection.is_in_transaction() is not False:
            op.wire_unknown = True
            raise ScanStoreUnsettled() from None
        self._check(op)
        try:
            await op.connection.close()
        except BaseException:
            op.wire_unknown = True
            raise
        op.closed = op.connection.is_closed() is True
        _require(op.closed, "media_scan_store_protocol_invalid")
        self._check(op)
        return candidate

    async def _settle(self, op):
        try:
            await asyncio.shield(op.task)
        except BaseException:
            if not op.task.done():
                return False
        if op.connection is None:
            return not op.connect_started
        if op.unsafe or asyncio.get_running_loop().time() >= op.cleanup_deadline:
            return False
        known = not op.wire_unknown and not op.commit_unknown
        if not op.commit_ack:
            if op.commit_sent or op.connection.is_closed():
                known = False
            else:
                try:
                    tag = await op.connection.execute("ROLLBACK")
                    op.rollback_ack = tag == "ROLLBACK" and op.connection.is_in_transaction() is False
                except BaseException:
                    return False
                known = known and op.rollback_ack
        if asyncio.get_running_loop().time() >= op.cleanup_deadline:
            return False
        if not op.closed:
            try:
                await op.connection.close()
                op.closed = op.connection.is_closed() is True
            except BaseException:
                return False
        return known and op.closed

    async def _run(self, query, parameters, context, deadline):
        loop = asyncio.get_running_loop()
        _require(type(query) is str and query in _CALLS)
        _require(type(deadline) in (int, float) and math.isfinite(deadline))
        remaining = deadline - loop.time()
        if remaining < 0.001:
            raise TimeoutError() from None
        _require(remaining <= 30)
        if self._poisoned:
            raise ScanStoreUnsettled() from None
        _require(not self._closed, "media_scan_store_closed")
        _require(self._lock.acquire(blocking=False), "media_scan_store_busy")
        if self._poisoned or self._closed:
            self._lock.release()
            if self._poisoned:
                raise ScanStoreUnsettled() from None
            raise ScanStoreError("media_scan_store_closed") from None
        op = _Owned(float(deadline), query, parameters, context)
        self._owned = op
        self._start(op)
        primary = None
        try:
            try:
                done, _ = await asyncio.wait((op.task,), timeout=max(0, op.deadline - loop.time()))
                if not done:
                    raise TimeoutError() from None
                return op.task.result()
            except BaseException as error:
                primary = error
            op.stop = True
            op.cleanup_deadline = loop.time() + 4
            self._start(op, cleanup=True)
            while not op.cleanup_task.done() and loop.time() < op.cleanup_deadline:
                try:
                    await asyncio.wait((op.cleanup_task,), timeout=max(0, op.cleanup_deadline - loop.time()))
                except asyncio.CancelledError as error:
                    if not isinstance(primary, asyncio.CancelledError):
                        primary = error
            settled = (op.cleanup_task.done() and not op.cleanup_task.cancelled()
                       and op.cleanup_task.exception() is None and op.cleanup_task.result() is True)
            if not settled:
                self._poisoned = True
                raise ScanStoreUnsettled() from None
            if isinstance(primary, (asyncio.CancelledError, TimeoutError, ScanStoreError)):
                raise primary from None
            if not isinstance(primary, Exception):
                raise primary from None
            code = "media_scan_store_protocol_invalid" if isinstance(primary, ScanReceiptError) else "media_scan_store_unavailable"
            raise ScanStoreError(code) from None
        finally:
            safe = ((not op.connect_started and op.connection is None and op.task.done())
                    or (op.closed and (op.commit_ack or op.rollback_ack)
                        and not op.unsafe and not op.wire_unknown and not op.commit_unknown))
            safe = safe and op.task.done() and (op.cleanup_task is None or op.cleanup_task.done())
            if not safe:
                self._poisoned = True
            if self._poisoned:
                raise ScanStoreUnsettled() from None
            if not self._poisoned:
                self._owned = None
                self._lock.release()

    def _request(self, request):
        self._codec.decode_claim(None, request)

    def _claim(self, claim):
        _require(type(claim) is ScanClaim)
        self._request(claim.request)
        descriptor = claim.descriptor
        _require(type(descriptor) is ScanDescriptor)
        ScanDescriptor(descriptor.conversation_id, descriptor.upload_id, descriptor.blob_id,
                       descriptor.upload_version, descriptor.profile, descriptor.byte_length,
                       descriptor.sha256, descriptor.media_type)
        ScanClaim(claim.request, descriptor, claim.generation, claim.claimed_at_us,
                  claim.deadline_us, claim.server_now_us, claim.quarantine_expires_us)
        return (claim.request.tenant_id, claim.request.account_id, claim.request.job_id,
                claim.request.worker_id, claim.request.lease_id, claim.request.lease_secret, claim.generation)

    def _reference(self, reference):
        self._codec.decode_find(None, reference)
        return (reference.tenant_id, reference.account_id, reference.job_id,
                reference.generation, reference.observation_id, reference.request_digest)

    async def discover(self, tenant_id, account_id, *, purpose, after_created_at, after_job_uuid, maximum, deadline):
        try:
            _require(type(tenant_id) is UUID and type(account_id) is UUID
                     and (tenant_id, account_id) == (self._tenant, self._account))
            _require(type(purpose) is str and purpose in {"claim", "project"} and type(maximum) is int and maximum == 1)
            _require((after_created_at is None) == (after_job_uuid is None))
            if after_created_at is not None:
                _require(type(after_created_at) is datetime and after_created_at.tzinfo is not None
                         and after_created_at.utcoffset() is not None
                         and type(after_job_uuid) is UUID and after_job_uuid.int != 0)
            return await self._run(_DISCOVER, (tenant_id, account_id, purpose, after_created_at, after_job_uuid, maximum), purpose, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def claim(self, request: ScanClaimRequest, *, lookup_only, deadline):
        try:
            self._request(request)
            _require(type(lookup_only) is bool)
            values = (request.tenant_id, request.account_id, request.job_id, request.worker_id,
                      request.request_id, request.lease_id, request.lease_secret, lookup_only)
            return await self._run(_CLAIM, values, request, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def read_envelope(self, claim, *, deadline):
        try:
            return await self._run(_READ, self._claim(claim), claim, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def find_observation(self, reference, *, deadline):
        try:
            return await self._run(_FIND, self._reference(reference), reference, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def capture(self, claim, observation, *, deadline):
        try:
            auth = self._claim(claim)
            _require(type(observation) is ScanObservation and observation.claim is claim)
            ScanObservation(claim, observation.observation_id, observation.outcome, observation.code, observation.policy)
            values = (*auth, observation.observation_id, observation.request_digest,
                      observation.structural_canonical_bytes().decode("ascii"), observation.antivirus_canonical_bytes().decode("ascii"))
            return await self._run(_CAPTURE, values, observation.reference(), deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def project(self, reference, *, deadline):
        try:
            return await self._run(_PROJECT, self._reference(reference), reference, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def finish_cleanup(self, claim, finish_id, code, *, deadline):
        try:
            finish = CleanupFinish(claim, finish_id, code)
            return await self._run(_FINISH, (*self._claim(claim), finish_id, code), finish, deadline)
        except _INPUT_ERRORS:
            raise ScanStoreError() from None

    async def close(self):
        if self._poisoned:
            raise ScanStoreUnsettled() from None
        _require(self._lock.acquire(blocking=False), "media_scan_store_busy")
        try:
            self._closed = True
        finally:
            self._lock.release()
