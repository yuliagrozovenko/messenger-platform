"""Actual0030 API fencing with synthetic SQL death attestation only.

Each case uses an owned marked clone and genuine cookie/MFA ASGI setup. The
administrator marks a synthetic registered owner dead only while intake is
quiescent and no held lease/binding exists. No physical receiver, listening TCP
socket, native process exit or operating-system death proof is supplied here.
Only root executes this profile; no existing fixture or product source changes.
"""
from __future__ import annotations

import asyncio
from uuid import UUID

import pytest
import sqlalchemy as sa

from messenger_platform_api import main, media_process_runtime, media_storage_runtime
from messenger_platform_api.db import make_engine
from test_media_process_http import (
    _no_held_binding,
    media_http_case as media_http_case,
    quarantine_scratch as quarantine_scratch,
    raw_quarantine_scratch as raw_quarantine_scratch,
)
from test_media_process_storage import _evidence, _mark_dead
import test_media_upload_http as legacy


if not __debug__:
    raise RuntimeError("media_process_fencing_requires_assertions")


async def _attest_dead_without_a_receiver(case):
    service = case.app.state.media_upload_service
    assert service.cleanup_quiescent and service._admission.stats.active == 0
    assert not service._admission.permits
    await _no_held_binding(case)
    # Trusted administrator simulation, not an observation of an OS process.
    assert await _mark_dead(case.fixture, case.fixture.api_process_owner) == {"marked": True}
    assert service.cleanup_quiescent and service._admission.stats.active == 0
    await _no_held_binding(case)


async def _control(case, upload):
    async with case.fixture.admin.connect() as connection, connection.begin():
        await connection.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        row = (await connection.execute(sa.text("SELECT state,lease_id,generation FROM public.media_receive_controls "
            "WHERE upload_id=:upload"), {"upload": upload})).one()
        return tuple(row)


async def test_dead_owner_fences_valid_ticket_before_receive_and_preserves_all_api_state(media_http_case):
    case = media_http_case
    reserved = await case.client.post("/v1/media/uploads", json=legacy._body(case),
        headers={"Idempotency-Key": "synthetic-owner-fencing-original"})
    legacy._status(reserved, 201)
    descriptor = reserved.json()
    upload = UUID(descriptor["upload_id"])
    assert await _control(case, upload) == ("idle", None, 0)
    await _attest_dead_without_a_receiver(case)
    # Capture AFTER the explicitly committed synthetic death attestation.
    before = await _evidence(case.fixture)
    assert len(before) == 98 and "alembic_version" in before

    status, payload, received = await legacy._asgi(case, "PUT", f"/v1/media/uploads/{upload}/content",
        body=legacy.BODY, headers={"X-Media-Upload-Ticket": descriptor["upload_ticket"]}, forbid_receive=True)
    assert status == 503 and received == 0
    legacy._error_code(payload, "media_authority_unavailable")
    assert await _evidence(case.fixture) == before
    assert await _control(case, upload) == ("idle", None, 0)
    await _no_held_binding(case)

    metadata = await case.client.get(f"/v1/media/{upload}")
    legacy._status(metadata, 503)
    legacy._error_code(metadata.json(), "media_authority_unavailable")
    assert await _evidence(case.fixture) == before
    another = await case.client.post("/v1/media/uploads", json=legacy._body(case),
        headers={"Idempotency-Key": "synthetic-owner-fencing-new-intent"})
    legacy._status(another, 503)
    legacy._error_code(another.json(), "media_authority_unavailable")
    assert await _evidence(case.fixture) == before
    assert await _control(case, upload) == ("idle", None, 0)
    await _no_held_binding(case)
    assert case.app.state.media_upload_service.cleanup_quiescent
    assert case.app.state.media_upload_service._admission.stats.active == 0


async def test_actual_lifespan_rejects_dead_owner_after_real_strict30_guard_and_disposes_owned_engines(
        media_http_case, monkeypatch):
    case = media_http_case
    await _attest_dead_without_a_receiver(case)
    before = await _evidence(case.fixture)
    assert len(before) == 98 and "alembic_version" in before
    # Independent real pools prevent the failed startup from disposing the
    # already-running fixture application's runtime or identity engine.
    owned_engines = []
    try:
        runtime = make_engine(case.fixture.runtime.url, pool_size=2, max_overflow=0)
        owned_engines.append(runtime)
        identity = make_engine(case.app.state.identity_engine.url, pool_size=2, max_overflow=0)
        owned_engines.append(identity)
        original_pools = runtime.pool, identity.pool
        guard_passed = []
        original_guard = media_process_runtime.assert_media_process_runtime_role

        async def observe_guard(connection):
            # Transparent witness: exactly the genuine guard on this actual login.
            assert connection.engine is runtime and connection.in_transaction()
            result = await original_guard(connection)
            assert result is None
            guard_passed.append(connection)
            return result

        async def forbidden_legacy(*args, **kwargs):
            raise AssertionError("dead_owner_startup_fell_back_to0029")

        assert runtime.url.database == identity.url.database == case.fixture.database
        app = main.create_app(case.app.state.settings, engine=runtime, identity_engine=identity)
        with monkeypatch.context() as patch:
            patch.setattr(media_process_runtime, "assert_media_process_runtime_role", observe_guard)
            patch.setattr(media_storage_runtime, "assert_media_storage_runtime_role", forbidden_legacy)
            with pytest.raises(RuntimeError) as error:
                async with app.router.lifespan_context(app):
                    raise AssertionError("dead_owner_startup_served_requests")
        assert error.value.args == ("media_process_owner_unavailable",)
        assert error.value.__cause__ is None and len(guard_passed) == 1
        assert guard_passed[0].closed
        assert app.state.media_cleanup_healthy is False
        assert app.state.media_upload_service.cleanup_quiescent
        assert app.state.media_upload_service._admission.stats.active == 0
        # The exact startup connection is closed above. Real Engine.dispose
        # recreates both pools; their final accounting must remain idle.
        assert runtime.pool is not original_pools[0] and identity.pool is not original_pools[1]
        assert all(pool.checkedout() == 0 for pool in (*original_pools, runtime.pool, identity.pool))
        assert await _evidence(case.fixture) == before
        await _no_held_binding(case)
    finally:
        # Attempt both owned pools even if startup or an assertion failed.
        closed = await asyncio.gather(*(engine.dispose() for engine in owned_engines), return_exceptions=True)
        if any(isinstance(result, BaseException) for result in closed):
            raise RuntimeError("synthetic_owned_startup_engine_cleanup_failed") from None
