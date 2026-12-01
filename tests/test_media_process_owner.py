"""Synthetic pure capability parsing; no registration or database proof."""
import builtins
import asyncio
import copy
import dataclasses
import json
import os
import pickle
import socket
from uuid import UUID

import pytest
from sqlalchemy.exc import SQLAlchemyError

from messenger_platform_api import media_process_owner as capability


DOMAIN = UUID("1cb6e853-aacd-4660-9557-d169821b9baf")
OWNER = UUID("b0d89cf5-9be5-405d-8c5d-b6a905bbd8ba")
SECRET = b"S" * 31 + b"\xab"  # Exactly32 synthetic bytes, never an environment key.
SECRET_HEX = SECRET.hex()


def _parse(**changes):
    values = {"domain_uuid": str(DOMAIN), "owner_uuid": str(OWNER), "owner_secret": SECRET_HEX}
    values.update(changes)
    return capability.parse_media_process_owner(**values)


def _reject_configuration(**changes):
    with pytest.raises(ValueError) as error:
        _parse(**changes)
    assert type(error.value) is ValueError
    assert error.value.args == ("media_process_owner_configuration_invalid",)
    assert error.value.__cause__ is None and error.value.__suppress_context__
    assert SECRET_HEX not in str(error.value) and str(DOMAIN) not in str(error.value)


def test_absent_configuration_is_only_none_or_exact_empty_strings():
    for values in ((None, None, None), ("", "", ""), (None, "", None), ("", None, "")):
        assert capability.parse_media_process_owner(*values) is None


def test_canonical_configuration_preserves_exact_identity_and_private_bytes():
    owner = _parse()
    assert type(owner) is capability.MediaProcessOwner
    assert type(owner.domain_id) is type(owner.owner_id) is UUID
    assert (owner.domain_id, owner.owner_id, owner._secret) == (DOMAIN, OWNER, SECRET)
    assert len(owner._secret) == 32


@pytest.mark.parametrize("provided", [("domain_uuid",), ("owner_uuid",), ("owner_secret",),
    ("domain_uuid", "owner_uuid"), ("domain_uuid", "owner_secret"), ("owner_uuid", "owner_secret")])
def test_partial_configuration_never_disables_or_creates_a_capability(provided):
    values = {"domain_uuid": str(DOMAIN), "owner_uuid": str(OWNER), "owner_secret": SECRET_HEX}
    _reject_configuration(**{key: value if key in provided else None for key, value in values.items()})


@pytest.mark.parametrize("field,value", [
    ("domain_uuid", False), ("owner_uuid", 0), ("owner_secret", False),
    ("domain_uuid", str(DOMAIN).upper()), ("owner_uuid", OWNER.hex),
    ("domain_uuid", "{" + str(DOMAIN) + "}"), ("owner_uuid", str(UUID(int=0))),
    ("owner_secret", SECRET_HEX.upper()), ("owner_secret", SECRET_HEX + "\n"),
    ("owner_secret", "0" * 63), ("domain_uuid", "x" * 10000),
    ("owner_secret", "a" * 10000),
])
def test_configuration_rejects_coercion_aliases_nil_and_unbounded_inputs(field, value):
    _reject_configuration(**{field: value})


def test_configuration_rejects_string_subclasses_and_nonhex_unicode():
    class UntrustedString(str):
        pass

    for field, value in (("domain_uuid", UntrustedString(str(DOMAIN))),
            ("owner_uuid", UntrustedString(str(OWNER))),
            ("owner_secret", UntrustedString(SECRET_HEX)),
            ("owner_secret", "é" * 64), ("owner_secret", "g" * 64)):
        _reject_configuration(**{field: value})


@pytest.mark.parametrize("domain,owner,secret", [
    (str(DOMAIN), OWNER, SECRET), (DOMAIN, str(OWNER), SECRET),
    (UUID(int=0), OWNER, SECRET), (DOMAIN, UUID(int=0), SECRET),
    (DOMAIN, OWNER, bytearray(SECRET)), (DOMAIN, OWNER, SECRET[:-1]),
])
def test_constructor_requires_valid_uuid_values_and_exact_immutable_secret(domain, owner, secret):
    with pytest.raises(ValueError) as error:
        capability.MediaProcessOwner(domain, owner, secret)
    assert error.value.args == ("media_process_owner_invalid",)
    assert error.value.__cause__ is None and error.value.__suppress_context__


def test_native_uuid_subclasses_normalize_without_retaining_hostile_formatters():
    class DriverUUID(UUID):
        def __str__(self):
            raise AssertionError("driver_formatter_must_not_run")

        def __repr__(self):
            raise AssertionError("driver_repr_must_not_run")

    owner = capability.MediaProcessOwner(DriverUUID(int=DOMAIN.int), DriverUUID(int=OWNER.int), SECRET)
    assert type(owner.domain_id) is type(owner.owner_id) is UUID
    assert owner.domain_id.int == DOMAIN.int and owner.owner_id.int == OWNER.int


def test_invalid_uuid_subclass_integer_cannot_escape_private_validation():
    class BrokenUUID(UUID):
        @property
        def int(self):
            raise RuntimeError(SECRET_HEX)

    # Bypass UUID construction only to model a corrupt subclass at this seam.
    corrupt = object.__new__(BrokenUUID)
    with pytest.raises(ValueError) as error:
        capability.MediaProcessOwner(corrupt, OWNER, SECRET)
    assert error.value.args == ("media_process_owner_invalid",)
    assert SECRET_HEX not in str(error.value) and error.value.__suppress_context__


def test_repr_str_and_automatic_serialization_never_project_the_secret():
    owner = _parse()
    assert repr(owner) == str(owner) == "MediaProcessOwner()"
    assert SECRET_HEX not in repr(owner) and str(DOMAIN) not in str(owner)
    assert not dataclasses.is_dataclass(owner)
    for encode in (vars, json.dumps, pickle.dumps, copy.copy, copy.deepcopy):
        with pytest.raises(TypeError) as error:
            encode(owner)
        assert SECRET_HEX not in str(error.value)


def test_owner_is_immutable_and_parser_has_no_environment_file_or_socket_fallback(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected_capability_io")

    with monkeypatch.context() as guarded:
        guarded.setattr(os, "getenv", forbidden)
        guarded.setattr(builtins, "open", forbidden)
        guarded.setattr(socket, "socket", forbidden)
        owner = _parse()
        assert capability.parse_media_process_owner() is None
    for name, value in (("domain_id", OWNER), ("_owner_id", DOMAIN), ("_secret", b"x" * 32)):
        with pytest.raises(AttributeError, match="^media_process_owner_immutable$"):
            setattr(owner, name, value)
        with pytest.raises(AttributeError, match="^media_process_owner_immutable$"):
            delattr(owner, name)
    with pytest.raises(ValueError, match="^media_process_owner_invalid$"):
        owner.__init__(OWNER, DOMAIN, b"x" * 32)
    assert (owner.domain_id, owner.owner_id, owner._secret) == (DOMAIN, OWNER, SECRET)


def test_private_sql_projection_and_bound_receive_names_cannot_be_overridden():
    owner = _parse()
    expected = {"domain_uuid": DOMAIN, "owner_uuid": OWNER, "owner_secret": SECRET_HEX}
    assert owner._sql_parameters() == expected
    first = owner._sql_parameters()
    first["owner_secret"] = "invalid"
    assert owner._sql_parameters() == expected
    original = {"upload_uuid": OWNER, "lease_generation": 2}
    for old, new in (("media_receive_claim", "media_process_receive_claim"),
            ("media_bytes_commit", "media_process_bytes_commit"),
            ("media_receive_release", "media_process_receive_release")):
        name, parameters = capability._bind_receive_rpc(old, owner, original)
        assert name == new and parameters == {**expected, **original}
        assert original == {"upload_uuid": OWNER, "lease_generation": 2}
    for values in ({"owner_uuid": OWNER}, {"owner_secret": SECRET_HEX}, {"domain_uuid": DOMAIN}):
        with pytest.raises(ValueError, match="^media_process_owner_binding_invalid$"):
            capability._bind_receive_rpc("media_receive_claim", owner, values)
    for name in ("media_commit_replay", "media_process_receive_claim", "arbitrary_sql", None):
        with pytest.raises(ValueError, match="^media_process_owner_binding_invalid$"):
            capability._bind_receive_rpc(name, owner, {})


_MISSING = object()


class Session:
    def __init__(self, *, active=True, result=_MISSING, failure=None):
        self.active, self.failure = active, failure
        self.result = {"verified": True} if result is _MISSING else result
        self.calls = []

    def in_transaction(self):
        return self.active

    async def scalar(self, statement, parameters):
        self.calls.append((str(statement), parameters))
        if self.failure is not None:
            raise self.failure
        return self.result


async def test_owner_helpers_use_only_fixed_rpc_inside_existing_transaction():
    owner = _parse()
    for helper, name in ((capability.verify_media_process_owner, "verify"),
            (capability.lock_media_process_owner, "lock")):
        session = Session()
        await helper(session, owner)
        assert session.calls == [("SELECT public.media_process_owner_" + name
            + "(:domain_uuid,:owner_uuid,:owner_secret)", owner._sql_parameters())]
        assert session.active
    outside = Session(active=False)
    with pytest.raises(RuntimeError, match="^media_process_owner_unavailable$"):
        await capability.lock_media_process_owner(outside, owner)
    assert not outside.calls


async def test_owner_helper_rejects_unverified_shapes_and_hides_sql_failure_details():
    owner = _parse()
    for result in (None, {"verified": False}, {"verified": 1}, {"verified": True, "secret": SECRET_HEX}, [], "true"):
        with pytest.raises(RuntimeError, match="^media_process_owner_unavailable$"):
            await capability.lock_media_process_owner(Session(result=result), owner)
    with pytest.raises(RuntimeError, match="^media_process_owner_unavailable$") as error:
        await capability.verify_media_process_owner(Session(failure=SQLAlchemyError(SECRET_HEX)), owner)
    assert SECRET_HEX not in str(error.value) and error.value.__suppress_context__


async def test_owner_helper_does_not_reset_or_translate_original_timeout_and_cancellation():
    owner = _parse()
    for failure in (TimeoutError(), asyncio.CancelledError()):
        with pytest.raises(type(failure)) as error:
            await capability.lock_media_process_owner(Session(failure=failure), owner)
        assert error.value is failure
    with pytest.raises(ValueError, match="^media_process_owner_invalid$"):
        await capability.lock_media_process_owner(Session(), None)
