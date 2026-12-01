"""Private controller for one exclusively owned retained Windows API process.

The caller creates and exclusively owns the exact Popen, including its stdio and
original handle. This module owns only a retained observation duplicate. It does
not launch/adopt/search for a process, load credentials, activate a domain or
provide supervisor restart/host-boot recovery. No SQL result proves OS death.

A trusted transaction_factory() returns an async context manager yielding an
active READ COMMITTED session/connection as messenger_media_supervisor. It owns
bounded statement/lock limits and COMMIT/rollback. Each context performs one
supervisor RPC; its exit, including COMMIT acknowledgment, precedes success here.
All async control and commit waits share one ten-second caller budget. The
factory must preserve cancellation and must not suppress exceptions.

Registration must acknowledge before the caller transfers a listening socket or
bootstrap capability to the child. After recovery starts, public registration is
permanently forbidden, including after retirement. Initial uncertain registration
may be settled internally only before the first mark-dead attempt. A cached
exact native exit remains useful across SQL failures; it is not a durable death
receipt and cannot be reconstructed from database or caller-supplied JSON.
"""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import subprocess
import threading
from time import monotonic as _monotonic
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import SQLAlchemyError

from messenger_common._process_ownership_windows import (
    OwnedProcessIdentity,
    VerifiedOwnedProcessExit,
    capture_owned_popen,
)

from .media_process_owner import MediaProcessOwner


_INVALID = "media_process_supervisor_invalid"
_UNAVAILABLE = "media_process_supervisor_unavailable"
_NATIVE_UNAVAILABLE = "media_process_supervisor_native_unavailable"
_ROLE = "messenger_media_supervisor"
_DRIVER = "windows-retained-v1"
_CONTROL_SECONDS = 10
_MAX_NATIVE_SECONDS = 60
_MAX_BINDINGS = 8
_MAX_BIGINT = (1 << 63) - 1
_CURRENT_ROLE = text("SELECT current_user")
_REGISTER = "media_process_owner_register"
_MARK_DEAD = "media_process_owner_mark_dead"
_DISCOVER = "media_process_owner_discover"
_REAP = "media_process_receive_reap"
_RETIRE = "media_process_owner_retire"

# Literal statements only. The private owner secret is never a supervisor SQL
# parameter: registration stores its SHA256 verifier, not the secret itself.
_RPCS = {
    _REGISTER: text("SELECT public.media_process_owner_register("
        "CAST(:domain_uuid AS uuid),CAST(:owner_uuid AS uuid),CAST(:owner_secret_verifier AS bytea),"
        "CAST(:supervisor_uuid AS uuid),CAST(:supervisor_epoch AS bigint),CAST(:host_uuid AS uuid),"
        "CAST(:driver AS text),CAST(:native_pid AS bigint),CAST(:native_birth AS numeric)) AS result").columns(result=JSONB),
    _MARK_DEAD: text("SELECT public.media_process_owner_mark_dead("
        "CAST(:domain_uuid AS uuid),CAST(:owner_uuid AS uuid),CAST(:supervisor_uuid AS uuid),"
        "CAST(:supervisor_epoch AS bigint),CAST(:host_uuid AS uuid),CAST(:driver AS text),"
        "CAST(:native_pid AS bigint),CAST(:native_birth AS numeric),CAST(:exit_code AS bigint)) AS result").columns(result=JSONB),
    _DISCOVER: text("SELECT public.media_process_owner_discover("
        "CAST(:domain_uuid AS uuid),CAST(:owner_uuid AS uuid),CAST(:after_upload_uuid AS uuid),"
        "CAST(:maximum AS integer)) AS result").columns(result=JSONB),
    _REAP: text("SELECT public.media_process_receive_reap("
        "CAST(:domain_uuid AS uuid),CAST(:owner_uuid AS uuid),CAST(:upload_uuid AS uuid),"
        "CAST(:lease_uuid AS uuid),CAST(:lease_generation AS bigint)) AS result").columns(result=JSONB),
    _RETIRE: text("SELECT public.media_process_owner_retire("
        "CAST(:domain_uuid AS uuid),CAST(:owner_uuid AS uuid)) AS result").columns(result=JSONB),
}
_BOOLEAN_RESULT = {_REGISTER: "registered", _MARK_DEAD: "marked", _REAP: "released", _RETIRE: "retired"}


def _uuid(value):
    try:
        if not isinstance(value, UUID) or type(value.int) is not int or not 0 < value.int < 1 << 128:
            raise ValueError
        return UUID(int=value.int)
    except Exception:
        raise ValueError(_INVALID) from None


def _json_uuid(value):
    if type(value) is not str or len(value) != 36:
        raise RuntimeError(_UNAVAILABLE)
    try:
        result = UUID(value)
        if result.int == 0 or str(result) != value:
            raise ValueError
        return result
    except Exception:
        raise RuntimeError(_UNAVAILABLE) from None


def _result(name, value):
    if type(value) is not dict:
        raise RuntimeError(_UNAVAILABLE)
    if name in _BOOLEAN_RESULT:
        field = _BOOLEAN_RESULT[name]
        if set(value) != {field} or type(value[field]) is not bool:
            raise RuntimeError(_UNAVAILABLE)
        return value[field]
    if name != _DISCOVER or set(value) != {"items"} or type(value["items"]) is not list:
        raise RuntimeError(_UNAVAILABLE)
    if len(value["items"]) > _MAX_BINDINGS:
        raise RuntimeError(_UNAVAILABLE)
    bindings, previous = [], 0
    for item in value["items"]:
        if type(item) is not dict or set(item) != {"upload_id", "lease_id", "generation"}:
            raise RuntimeError(_UNAVAILABLE)
        upload, lease = _json_uuid(item["upload_id"]), _json_uuid(item["lease_id"])
        generation = item["generation"]
        if (upload.int <= previous or type(generation) is not int or not 1 <= generation <= _MAX_BIGINT):
            raise RuntimeError(_UNAVAILABLE)
        bindings.append((upload, lease, generation))
        previous = upload.int
    return tuple(bindings)


async def _rpc(transaction_factory, name, parameters):
    try:
        async with transaction_factory() as session:
            if not session.in_transaction():
                raise RuntimeError(_UNAVAILABLE)
            role = await session.scalar(_CURRENT_ROLE)
            if type(role) is not str or role != _ROLE:
                raise RuntimeError(_UNAVAILABLE)
            result = _result(name, await session.scalar(_RPCS[name], parameters))
        # The transaction manager's exit is part of the acknowledgment. In
        # particular, a result returned before COMMIT never grants readiness.
        return result
    except TimeoutError:
        raise
    except SQLAlchemyError:
        raise RuntimeError(_UNAVAILABLE) from None
    except Exception:
        raise RuntimeError(_UNAVAILABLE) from None


class OwnedMediaProcess:
    """One private incarnation and its exclusively controlled Popen lifetime."""

    __slots__ = ("_process", "_retained", "_identity", "_capability", "_supervisor_id",
        "_supervisor_epoch", "_host_id", "_verifier", "_lifetime_lock", "_control_lock",
        "_exit_observation", "_closed", "_native_failed", "_termination_requested", "_registration_acknowledged",
        "_recovery_started", "_death_attempted", "_death_acknowledged", "_recovery_complete")

    def __init__(self):
        raise ValueError(_INVALID)

    def __repr__(self):
        return "OwnedMediaProcess()"

    def __str__(self):
        return "OwnedMediaProcess()"

    def __getstate__(self):
        raise TypeError("media_process_supervisor_serialization_forbidden")

    def __reduce_ex__(self, protocol):
        raise TypeError("media_process_supervisor_serialization_forbidden")

    def _require_registration_open(self):
        if not self._lifetime_lock.acquire(blocking=False):
            raise RuntimeError(_UNAVAILABLE)
        try:
            if (self._closed or self._native_failed or self._termination_requested
                    or self._exit_observation is not None or self._recovery_started):
                raise RuntimeError(_UNAVAILABLE)
        finally:
            self._lifetime_lock.release()

    @property
    def capability(self):
        """Expose the private runtime value only after known registration ACK."""
        if not self._lifetime_lock.acquire(blocking=False):
            raise RuntimeError(_UNAVAILABLE)
        try:
            if (not self._registration_acknowledged or self._closed or self._native_failed or self._termination_requested
                    or self._exit_observation is not None or self._recovery_started):
                raise RuntimeError(_UNAVAILABLE)
            return self._capability
        finally:
            self._lifetime_lock.release()

    def _scope(self):
        return {"domain_uuid": self._capability.domain_id, "owner_uuid": self._capability.owner_id}

    def _registration(self):
        return {**self._scope(), "owner_secret_verifier": self._verifier,
            "supervisor_uuid": self._supervisor_id, "supervisor_epoch": self._supervisor_epoch,
            "host_uuid": self._host_id, "driver": _DRIVER,
            "native_pid": self._identity.pid, "native_birth": self._identity.creation_time_100ns}

    def _death(self, observation):
        parameters = self._registration()
        del parameters["owner_secret_verifier"]
        return {**parameters, "exit_code": observation.exit_code}

    async def register(self, transaction_factory):
        """Register/replay the exact identity; never acknowledge before COMMIT."""
        if not callable(transaction_factory):
            raise ValueError(_INVALID)
        async with asyncio.timeout(_CONTROL_SECONDS):
            async with self._control_lock:
                self._require_registration_open()
                await _rpc(transaction_factory, _REGISTER, self._registration())
                self._registration_acknowledged = True
                # Recovery/native exit may have started while SQL was pending.
                # Preserve the ACK, but do not hand the capability to a caller.
                return self.capability

    def observe_exit(self, *, timeout_seconds):
        """Cache only exact retained-handle signal, identity and Popen reap."""
        if (type(timeout_seconds) not in (int, float) or not 0 <= timeout_seconds <= _MAX_NATIVE_SECONDS):
            raise ValueError(_INVALID)
        deadline = _monotonic() + timeout_seconds
        if not self._lifetime_lock.acquire(timeout=max(0, deadline - _monotonic())):
            return None
        try:
            if self._exit_observation is not None:
                return self._exit_observation
            if self._closed or self._native_failed:
                raise RuntimeError(_NATIVE_UNAVAILABLE)
            try:
                observation = self._retained.wait_for_verified_exit(
                    timeout_seconds=max(0, deadline - _monotonic()))
                if observation is None:
                    return None
                if (type(observation) is not VerifiedOwnedProcessExit
                        or type(observation.identity) is not OwnedProcessIdentity
                        or observation.identity != self._identity
                        or type(observation.exit_code) is not int or not 0 <= observation.exit_code <= 0xFFFFFFFF):
                    raise RuntimeError(_NATIVE_UNAVAILABLE)
            except TimeoutError:
                raise
            except Exception:
                self._native_failed = True
                raise RuntimeError(_NATIVE_UNAVAILABLE) from None
            self._exit_observation = observation
            return observation
        finally:
            self._lifetime_lock.release()

    def request_termination(self):
        """Request termination of this exact owned Popen; this is no exit proof."""
        if not self._lifetime_lock.acquire(blocking=False):
            raise RuntimeError(_NATIVE_UNAVAILABLE)
        try:
            if self._exit_observation is not None:
                return
            if self._closed or self._native_failed:
                raise RuntimeError(_NATIVE_UNAVAILABLE)
            # Even an ambiguous termination failure must not permit a later
            # bootstrap. The flag is a stop fence, never physical-death proof.
            self._termination_requested = True
            try:
                self._process.terminate()
            except TimeoutError:
                raise
            except Exception:
                raise RuntimeError(_NATIVE_UNAVAILABLE) from None
        finally:
            self._lifetime_lock.release()

    async def reconcile(self, transaction_factory):
        """Fence/reap proven death; return newly ACK-confirmed releases this call.

        A reap whose COMMIT ACK is lost is not included in the returned count.
        Retrying the same exact tuple is safe. Completed repeated recovery
        returns zero. Cached facts survive closure of the observation duplicate.
        """
        if not callable(transaction_factory):
            raise ValueError(_INVALID)
        async with asyncio.timeout(_CONTROL_SECONDS):
            observation = self.observe_exit(timeout_seconds=0)
            if observation is None:
                raise RuntimeError(_UNAVAILABLE)
            # Set before waiting for the async control lock: an in-flight
            # register must finish its transaction, but cannot expose readiness.
            self._recovery_started = True
            async with self._control_lock:
                if self._recovery_complete:
                    return 0
                if not self._registration_acknowledged:
                    if self._death_attempted:
                        raise RuntimeError(_UNAVAILABLE)
                    # The domain UPDATE mutex waits for any uncertain original
                    # registration transaction. Same identity/verifier only;
                    # this settlement can never follow a mark-dead attempt.
                    await _rpc(transaction_factory, _REGISTER, self._registration())
                    self._registration_acknowledged = True
                if not self._death_acknowledged:
                    self._death_attempted = True
                    await _rpc(transaction_factory, _MARK_DEAD, self._death(observation))
                    self._death_acknowledged = True
                discovery = {**self._scope(), "after_upload_uuid": None, "maximum": _MAX_BINDINGS}
                bindings = await _rpc(transaction_factory, _DISCOVER, discovery)
                released = 0
                for upload, lease, generation in bindings:
                    if await _rpc(transaction_factory, _REAP, {**self._scope(),
                            "upload_uuid": upload, "lease_uuid": lease, "lease_generation": generation}):
                        released += 1
                # Never infer quiescence from a stale page, a false reap result
                # or pagination. A bounded fresh page from the beginning must
                # be empty before the separate retirement transaction.
                if await _rpc(transaction_factory, _DISCOVER, discovery):
                    raise RuntimeError(_UNAVAILABLE)
                await _rpc(transaction_factory, _RETIRE, self._scope())
                self._recovery_complete = True
                return released

    def close(self):
        """Close only the known observation duplicate, never Popen or stdio."""
        if not self._lifetime_lock.acquire(blocking=False):
            raise RuntimeError(_NATIVE_UNAVAILABLE)
        try:
            if self._closed:
                return
            self._closed = True
            try:
                self._retained.close()
            except TimeoutError:
                raise
            except Exception:
                raise RuntimeError(_NATIVE_UNAVAILABLE) from None
        finally:
            self._lifetime_lock.release()


def capture_owned_media_process(process, *, domain_id, supervisor_id, supervisor_epoch, host_id):
    """Capture one exact caller-owned Popen and mint a fresh private incarnation."""
    domain, supervisor, host = _uuid(domain_id), _uuid(supervisor_id), _uuid(host_id)
    if (type(process) is not subprocess.Popen or type(supervisor_epoch) is not int
            or not 1 <= supervisor_epoch <= _MAX_BIGINT):
        raise ValueError(_INVALID)
    secret = secrets.token_bytes(32)
    capability = MediaProcessOwner(domain, uuid4(), secret)
    retained, returned = None, False
    try:
        retained = capture_owned_popen(process)
        identity = retained.identity
        if (type(identity) is not OwnedProcessIdentity or type(identity.pid) is not int
                or not 1 <= identity.pid <= 0xFFFFFFFF or type(identity.creation_time_100ns) is not int
                or not 1 <= identity.creation_time_100ns <= 0xFFFFFFFFFFFFFFFF):
            raise RuntimeError(_NATIVE_UNAVAILABLE)
        owner = object.__new__(OwnedMediaProcess)
        owner._process, owner._retained, owner._identity, owner._capability = process, retained, identity, capability
        owner._supervisor_id, owner._supervisor_epoch, owner._host_id = supervisor, supervisor_epoch, host
        owner._verifier = hashlib.sha256(secret).digest()
        owner._lifetime_lock, owner._control_lock = threading.Lock(), asyncio.Lock()
        owner._exit_observation, owner._closed, owner._native_failed = None, False, False
        owner._termination_requested = False
        owner._registration_acknowledged, owner._recovery_started, owner._death_attempted = False, False, False
        owner._death_acknowledged, owner._recovery_complete = False, False
        returned = True
        return owner
    except TimeoutError:
        raise
    except Exception:
        raise RuntimeError(_NATIVE_UNAVAILABLE) from None
    finally:
        # Only a successfully captured duplicate establishes close ownership.
        # Popen and stdio remain the caller's even if later setup fails.
        if retained is not None and not returned:
            try:
                retained.close()
            except Exception:
                pass
