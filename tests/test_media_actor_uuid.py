"""Pure driver UUID boundary checks; no PostgreSQL, HTTP, env or live keys."""
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID

from asyncpg.pgproto.pgproto import UUID as AsyncpgUUID
import pytest

from messenger_platform_api.media_auth import MediaActor
from messenger_platform_api.media_blob_crypto import MediaBlobBinding
from messenger_platform_api.media_upload_tickets import UploadTicketClaims


UUID_FIELDS = ("tenant_id", "account_id", "conversation_id", "user_id", "session_id", "membership_id")
IDENTIFIERS = {name: UUID(int=index+1) for index, name in enumerate(UUID_FIELDS)}
AUTHENTICATED = datetime(2026, 10, 18, tzinfo=timezone.utc)
AUTHENTICATED_US = (AUTHENTICATED-datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)
COOKIE_DIGEST = "f"*64  # Synthetic control; never a browser cookie or environment value.


class SyntheticUUID(UUID):
    pass


def _stdlib(value):
    return UUID(str(value))


def _custom_subclass(value):
    return SyntheticUUID(str(value))


def _asyncpg_text(value):
    return AsyncpgUUID(str(value))


def _asyncpg_bytes(value):
    return AsyncpgUUID(value.bytes)


def _actor(**changes):
    values = {**IDENTIFIERS, "membership_generation": 1, "mfa_generation": 2,
        "recovery_generation": 3, "authenticated_at": AUTHENTICATED,
        "session_expires_at": AUTHENTICATED+timedelta(hours=1),
        "session_idle_expires_at": AUTHENTICATED+timedelta(minutes=30),
        "cookie_digest": COOKIE_DIGEST, "action": "inbox:write"}
    values.update(changes)
    return MediaActor(**values)


def _strict_contracts(actor):
    created = AUTHENTICATED_US+1_000_000
    claims = UploadTicketClaims(**{name: getattr(actor, name) for name in UUID_FIELDS},
        upload_id=UUID(int=7), blob_id=UUID(int=8), ticket_id=UUID(int=9),
        membership_generation=actor.membership_generation, mfa_generation=actor.mfa_generation,
        recovery_generation=actor.recovery_generation, authenticated_at_us=AUTHENTICATED_US,
        cookie_hash=actor.cookie_digest, byte_length=1, sha256="a"*64, media_type="text/plain",
        created_at_us=created, intent_expires_at_us=created+300_000_000)
    binding = MediaBlobBinding(actor.tenant_id, actor.account_id, actor.conversation_id,
        claims.upload_id, claims.blob_id, claims.sha256, claims.byte_length, claims.media_type)
    return claims, binding


@pytest.mark.parametrize("name", UUID_FIELDS)
@pytest.mark.parametrize("factory", [_stdlib, _custom_subclass, _asyncpg_text, _asyncpg_bytes],
    ids=["stdlib", "custom-subclass", "asyncpg-text", "asyncpg-bytes"])
def test_each_uuid_position_normalizes_without_changing_identity_and_supports_strict_contracts(name, factory):
    supplied = factory(IDENTIFIERS[name])
    assert isinstance(supplied, UUID)
    if factory is not _stdlib:
        assert type(supplied) is not UUID

    actor = _actor(**{name: supplied})
    assert all(type(getattr(actor, field)) is UUID for field in UUID_FIELDS)
    assert getattr(actor, name).int == supplied.int == IDENTIFIERS[name].int
    assert actor == _actor() and hash(actor) == hash(_actor())
    assert supplied.bytes == IDENTIFIERS[name].bytes
    claims, binding = _strict_contracts(actor)
    assert all(type(getattr(claims, field)) is UUID for field in UUID_FIELDS)
    assert (binding.tenant_id, binding.account_id, binding.conversation_id) == (
        actor.tenant_id, actor.account_id, actor.conversation_id)


def test_normalized_actor_stays_frozen_and_cookie_digest_private():
    actor = _actor(**{name: _asyncpg_bytes(value) for name, value in IDENTIFIERS.items()})
    assert actor.cookie_digest == COOKIE_DIGEST and COOKIE_DIGEST not in repr(actor)
    for name in (*UUID_FIELDS, "cookie_digest", "action"):
        with pytest.raises(FrozenInstanceError):
            setattr(actor, name, None)


@pytest.mark.parametrize("name", UUID_FIELDS)
@pytest.mark.parametrize("value", [None, str(IDENTIFIERS["tenant_id"]), 1, True,
    IDENTIFIERS["tenant_id"].bytes, SimpleNamespace(int=1)],
    ids=["none", "uuid-string", "integer", "bool", "uuid-bytes", "duck-int"])
def test_non_uuid_values_are_rejected_without_implicit_parsing(name, value):
    with pytest.raises(ValueError, match="^media_actor_invalid$"):
        _actor(**{name: value})


@pytest.mark.parametrize("factory", [_custom_subclass, _asyncpg_text, _asyncpg_bytes],
    ids=["custom-subclass", "asyncpg-text", "asyncpg-bytes"])
def test_pure_ticket_and_crypto_contracts_still_reject_unnormalized_subclasses(factory):
    claims, binding = _strict_contracts(_actor())
    raw = factory(IDENTIFIERS["account_id"])
    with pytest.raises(ValueError, match="^media_upload_ticket_claims_invalid$"):
        replace(claims, account_id=raw)
    with pytest.raises(ValueError, match="^media_blob_binding_invalid$"):
        replace(binding, account_id=raw)
