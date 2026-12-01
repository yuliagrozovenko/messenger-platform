"""Pure private API process capability; no environment, registration or OS proof.

Constructing this value grants nothing in PostgreSQL. The proposed SQL prelude
and bound receive RPCs are not runtime-qualified. The caller must use the owner
prelude before account locks. Do not put the private SQL projection in logs,
public responses, command metadata or lifecycle observations.
"""
from __future__ import annotations

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError


_HEX = frozenset("0123456789abcdef")
_OWNER_INVALID = "media_process_owner_invalid"
_CONFIGURATION_INVALID = "media_process_owner_configuration_invalid"
_SQL_ARGUMENTS = "(:domain_uuid,:owner_uuid,:owner_secret)"
_BOUND_RECEIVE_RPCS = {
    "media_receive_claim": "media_process_receive_claim",
    "media_bytes_commit": "media_process_bytes_commit",
    "media_receive_release": "media_process_receive_release",
}


def _normalized_uuid(value):
    if not isinstance(value, UUID):
        raise ValueError(_OWNER_INVALID)
    integer = value.int
    if type(integer) is not int or not 0 < integer < 1 << 128:
        raise ValueError(_OWNER_INVALID)
    return UUID(int=integer)


class MediaProcessOwner:
    """Immutable private incarnation capability, never a serializable DTO."""

    __slots__ = ("_domain_id", "_owner_id", "_secret")

    def __init__(self, domain_id, owner_id, secret):
        try:
            if type(self) is not MediaProcessOwner or hasattr(self, "_secret"):
                raise ValueError(_OWNER_INVALID)
            domain = _normalized_uuid(domain_id)
            owner = _normalized_uuid(owner_id)
            if type(secret) is not bytes or len(secret) != 32:
                raise ValueError(_OWNER_INVALID)
            object.__setattr__(self, "_domain_id", domain)
            object.__setattr__(self, "_owner_id", owner)
            object.__setattr__(self, "_secret", secret)
        except Exception:
            raise ValueError(_OWNER_INVALID) from None

    @property
    def domain_id(self):
        return self._domain_id

    @property
    def owner_id(self):
        return self._owner_id

    def __setattr__(self, name, value):
        raise AttributeError("media_process_owner_immutable")

    def __delattr__(self, name):
        raise AttributeError("media_process_owner_immutable")

    def __repr__(self):
        return "MediaProcessOwner()"

    def __str__(self):
        return "MediaProcessOwner()"

    def __getstate__(self):
        raise TypeError("media_process_owner_serialization_forbidden")

    def __reduce_ex__(self, protocol):
        raise TypeError("media_process_owner_serialization_forbidden")

    def _sql_parameters(self):
        """Transient secret-bearing SQL bindings only; never a public DTO."""
        return {"domain_uuid": self._domain_id, "owner_uuid": self._owner_id,
            "owner_secret": self._secret.hex()}


def _configuration_uuid(value):
    if type(value) is not str or len(value) != 36:
        raise ValueError(_CONFIGURATION_INVALID)
    parsed = UUID(value)
    if str(parsed) != value or parsed.int == 0:
        raise ValueError(_CONFIGURATION_INVALID)
    return parsed


def parse_media_process_owner(domain_uuid=None, owner_uuid=None, owner_secret=None):
    """All three absent or exact canonical strings; no fallback or key creation."""
    try:
        values = (domain_uuid, owner_uuid, owner_secret)
        absent = tuple(value is None or type(value) is str and value == "" for value in values)
        if all(absent):
            return None
        if any(absent):
            raise ValueError(_CONFIGURATION_INVALID)
        domain, owner = _configuration_uuid(domain_uuid), _configuration_uuid(owner_uuid)
        if (type(owner_secret) is not str or len(owner_secret) != 64
                or any(character not in _HEX for character in owner_secret)):
            raise ValueError(_CONFIGURATION_INVALID)
        return MediaProcessOwner(domain, owner, bytes.fromhex(owner_secret))
    except Exception:
        raise ValueError(_CONFIGURATION_INVALID) from None


def _bind_receive_rpc(name, owner, parameters):
    """Bind only the three approved RPC names; this executes no SQL or claim."""
    if (type(owner) is not MediaProcessOwner or type(name) is not str or name not in _BOUND_RECEIVE_RPCS
            or type(parameters) is not dict
            or any(key in parameters for key in ("domain_uuid", "owner_uuid", "owner_secret"))):
        raise ValueError("media_process_owner_binding_invalid")
    return _BOUND_RECEIVE_RPCS[name], {**owner._sql_parameters(), **parameters}


async def _verify_or_lock(session, owner, *, lock):
    if type(owner) is not MediaProcessOwner:
        raise ValueError(_OWNER_INVALID)
    # The caller establishes/configures the original transaction and its time
    # budget. Do not begin/commit, acquire account locks or start a new timeout.
    # The lock variant MUST precede cookie/user/parent-account authority locks.
    try:
        if not session.in_transaction():
            raise RuntimeError("media_process_owner_unavailable")
        name = "media_process_owner_lock" if lock else "media_process_owner_verify"
        value = await session.scalar(text("SELECT public." + name + _SQL_ARGUMENTS), owner._sql_parameters())
    except SQLAlchemyError:
        raise RuntimeError("media_process_owner_unavailable") from None
    if type(value) is not dict or set(value) != {"verified"} or value["verified"] is not True:
        raise RuntimeError("media_process_owner_unavailable")


async def verify_media_process_owner(session, owner):
    """Verify registered active capability inside the caller's startup scope."""
    await _verify_or_lock(session, owner, lock=False)


async def lock_media_process_owner(session, owner):
    """Hold domain SHARE then owner NO KEY UPDATE before authority locks."""
    await _verify_or_lock(session, owner, lock=True)
