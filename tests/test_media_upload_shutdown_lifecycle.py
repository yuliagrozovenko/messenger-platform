"""Synthetic lifecycle seams; root owns separate PostgreSQL/TCP qualification.

These event barriers exercise request-to-cleanup ownership transfer without a
server, database, process, environment lookup or physical shutdown assertion.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import HTTPException
import pytest

from messenger_platform_api import main, media_storage_runtime
from messenger_platform_api import media_uploads as uploads
from test_media_application_wiring import make_app
from test_media_upload_orchestration import DATA, request_for, scene as scene


async def _turn():
    """Allow an already-created task to enter its first await."""
    await asyncio.sleep(0)


def _request(scene, receive=None):
    return request_for(scene.actor, upload_id=scene.upload_id,
        ticket=scene.ticket, receive=receive)


async def _stopped(task):
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(asyncio.shield(task), 1)
    assert (error.value.status_code, error.value.detail) == (503, "media_unavailable")


async def _settle(*tasks):
    for task in tasks:
        if task is not None and not task.done():
            task.cancel()
    await asyncio.gather(*(task for task in tasks if task is not None), return_exceptions=True)


async def test_drain_started_before_content_cancellation_waits_for_late_cleanup_release(scene, monkeypatch):
    receiving, releasing, release_allowed = (asyncio.Event() for _ in range(3))
    original_rpc = uploads._rpc

    async def receive():
        receiving.set()
        await asyncio.Event().wait()

    async def rpc(session, name, **values):
        if name == "media_receive_release":
            releasing.set()
            await release_allowed.wait()
        return await original_rpc(session, name, **values)

    monkeypatch.setattr(uploads, "_rpc", rpc)
    content = asyncio.create_task(scene.service.content(_request(scene, receive), scene.upload_id))
    drain = None
    wait_budgets = []
    handoff_observed = asyncio.Event()
    original_wait = asyncio.wait

    async def wait(tasks, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        if asyncio.current_task() is drain:
            wait_budgets.append(timeout)
            if len(wait_budgets) == 2:
                handoff_observed.set()
        return await original_wait(tasks, timeout=timeout, return_when=return_when)

    try:
        await asyncio.wait_for(receiving.wait(), 1)
        assert len(scene.service._content_owners) == 1
        scene.service.begin_shutdown()
        monkeypatch.setattr(uploads.asyncio, "wait", wait)
        drain = asyncio.create_task(scene.service.drain_cleanup())
        await _turn()
        assert not drain.done(), "drain_must_see_content_before_cleanup_exists"
        await asyncio.sleep(0.03)
        content.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(content), 1)
        await asyncio.wait_for(releasing.wait(), 1)
        assert not drain.done(), "owner_completion_must_not_hide_new_cleanup"
        await asyncio.wait_for(handoff_observed.wait(), 1)
        assert len(wait_budgets) >= 2
        assert 0 < wait_budgets[1] <= wait_budgets[0] - 0.02, "handoff_must_not_restart_the_drain_budget"
        assert not scene.releases and scene.service._admission.stats.active == 1
        assert not scene.service.cleanup_quiescent
        release_allowed.set()
        assert await asyncio.wait_for(asyncio.shield(drain), 1)
        assert scene.service.cleanup_quiescent
        assert scene.service._admission.stats.active == 0
        assert len(scene.releases) == 1 and "media_bytes_commit" not in scene.events
    finally:
        release_allowed.set()
        await _settle(content)
        await scene.service.drain_cleanup()
        await _settle(drain)


async def test_same_upload_concurrent_attempts_keep_distinct_completion_owners(scene, monkeypatch):
    entered = [asyncio.Event(), asyncio.Event()]
    allowed = [asyncio.Event(), asyncio.Event()]
    original_capture = uploads.media_auth.capture_media_actor
    captures = 0

    async def capture(*args, **kwargs):
        nonlocal captures
        index = captures
        captures += 1
        entered[index].set()
        await allowed[index].wait()
        return await original_capture(*args, **kwargs)

    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    attempts, drain = [], None
    try:
        for index in range(2):
            attempts.append(asyncio.create_task(scene.service.content(_request(scene), scene.upload_id)))
            await asyncio.wait_for(entered[index].wait(), 1)
        owners = set(scene.service._content_owners)
        assert len(owners) == 2 and all(not owner.done() for owner in owners)
        scene.service.begin_shutdown()
        drain = asyncio.create_task(scene.service.drain_cleanup())
        await _turn()
        # Finish the later attempt first: an upload-ID keyed registry would
        # otherwise lose the older operation when this one removes its entry.
        allowed[1].set()
        await _stopped(attempts[1])
        await _turn()
        assert not drain.done() and len(scene.service._content_owners) == 1
        allowed[0].set()
        await _stopped(attempts[0])
        assert await asyncio.wait_for(asyncio.shield(drain), 1)
        assert scene.service.cleanup_quiescent and scene.claims == 0
        assert scene.service._admission.stats.active == 0
    finally:
        for gate in allowed:
            gate.set()
        await _settle(*attempts)
        await scene.service.drain_cleanup()
        await _settle(drain)


@pytest.mark.parametrize("pause_at,admitted", [
    ("capture", 0), ("initial-scope", 0), ("initial-replay", 0),
    ("initial-final", 0), ("claim-scope", 1), ("claim-replay", 1),
])
async def test_stop_during_authority_wait_prevents_later_admission_or_claim(scene, monkeypatch, pause_at, admitted):
    entered, allowed = asyncio.Event(), asyncio.Event()
    admissions = []
    original_capture = uploads.media_auth.capture_media_actor
    original_scope = uploads.media_auth.media_scope
    original_rpc = uploads._rpc
    original_final = uploads.media_auth.final_media_gate
    original_admit = scene.service._admission.admit

    async def pause():
        entered.set()
        await allowed.wait()

    async def capture(*args, **kwargs):
        if pause_at == "capture":
            await pause()
        return await original_capture(*args, **kwargs)

    @asynccontextmanager
    async def scope(*args, **kwargs):
        async with original_scope(*args, **kwargs) as ctx:
            if (pause_at == "initial-scope" and scene.phase == 1
                    or pause_at == "claim-scope" and scene.phase == 2):
                await pause()
            yield ctx

    async def rpc(session, name, **values):
        if name == "media_commit_replay" and (
                pause_at == "initial-replay" and scene.phase == 1
                or pause_at == "claim-replay" and scene.phase == 2):
            await pause()
        return await original_rpc(session, name, **values)

    async def final(*args, **kwargs):
        if pause_at == "initial-final" and scene.phase == 1:
            await pause()
        return await original_final(*args, **kwargs)

    def admit(*args, **kwargs):
        admissions.append(True)
        return original_admit(*args, **kwargs)

    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    monkeypatch.setattr(uploads.media_auth, "media_scope", scope)
    monkeypatch.setattr(uploads.media_auth, "final_media_gate", final)
    monkeypatch.setattr(uploads, "_rpc", rpc)
    monkeypatch.setattr(scene.service._admission, "admit", admit)
    content = asyncio.create_task(scene.service.content(_request(scene), scene.upload_id))
    drain = None
    try:
        await asyncio.wait_for(entered.wait(), 1)
        scene.service.begin_shutdown()
        drain = asyncio.create_task(scene.service.drain_cleanup())
        await _turn()
        assert not drain.done(), "pre_admission_authority_is_still_an_owned_request"
        allowed.set()
        await _stopped(content)
        assert await asyncio.wait_for(asyncio.shield(drain), 1)
        assert len(admissions) == admitted and scene.claims == 0
        assert not scene.releases and "media_bytes_commit" not in scene.events
        assert scene.service._admission.stats.active == 0 and scene.service.cleanup_quiescent
    finally:
        allowed.set()
        await _settle(content)
        await scene.service.drain_cleanup()
        await _settle(drain)


async def test_stop_after_claim_wait_releases_exact_lease_without_starting_body(scene, monkeypatch):
    entered, allowed = asyncio.Event(), asyncio.Event()
    original_final = uploads.media_auth.final_media_gate
    original_rpc = uploads._rpc
    claimed_leases = []

    async def rpc(session, name, **values):
        if name == "media_receive_claim":
            claimed_leases.append(values["lease_uuid"])
        return await original_rpc(session, name, **values)

    async def final(*args, **kwargs):
        if scene.phase == 2:
            entered.set()
            await allowed.wait()
        return await original_final(*args, **kwargs)

    monkeypatch.setattr(uploads.media_auth, "final_media_gate", final)
    monkeypatch.setattr(uploads, "_rpc", rpc)
    content = asyncio.create_task(scene.service.content(_request(scene), scene.upload_id))
    try:
        await asyncio.wait_for(entered.wait(), 1)
        assert scene.claims == 1 and scene.service._admission.stats.active == 1
        scene.service.begin_shutdown()
        allowed.set()
        await _stopped(content)
        assert await scene.service.drain_cleanup()
        assert len(claimed_leases) == 1
        assert scene.releases == [(claimed_leases[0], 1)]
        assert scene.service._admission.stats.active == 0 and scene.service.cleanup_quiescent
        assert "media_bytes_commit" not in scene.events
    finally:
        allowed.set()
        await _settle(content)
        await scene.service.drain_cleanup()


async def test_bounded_drain_does_not_cancel_owner_or_cancellation_resistant_physical_receive(scene, monkeypatch):
    receiving, cancelled, finish_receive = (asyncio.Event() for _ in range(3))
    authority_entered, finish_authority = asyncio.Event(), asyncio.Event()
    cancellations = []
    original_capture = uploads.media_auth.capture_media_actor
    captures = 0

    async def capture(*args, **kwargs):
        nonlocal captures
        captures += 1
        if captures == 2:
            authority_entered.set()
            await finish_authority.wait()
        return await original_capture(*args, **kwargs)

    async def receive():
        receiving.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancellations.append(True)
            cancelled.set()
            await finish_receive.wait()
            scene.events.append("physical-finished")
            return {"type": "http.request", "body": DATA}

    monkeypatch.setattr(uploads.media_auth, "capture_media_actor", capture)
    content = asyncio.create_task(scene.service.content(_request(scene, receive), scene.upload_id))
    owner = None
    try:
        await asyncio.wait_for(receiving.wait(), 1)
        content.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(content), 1)
        await asyncio.wait_for(cancelled.wait(), 1)
        owner = asyncio.create_task(scene.service.content(_request(scene), scene.upload_id))
        await asyncio.wait_for(authority_entered.wait(), 1)
        scene.service.begin_shutdown()
        # This is the sole real 2.1-second observation timeout in this suite.
        assert not await asyncio.wait_for(scene.service.drain_cleanup(), 3.2)
        assert not owner.done() and owner.cancelling() == 0
        assert len(cancellations) == 1 and not scene.releases
        assert scene.service._admission.stats.active == 1 and not scene.service.cleanup_quiescent
        finish_authority.set()
        await _stopped(owner)
        finish_receive.set()
        assert await scene.service.drain_cleanup()
        assert len(cancellations) == len(scene.releases) == 1
        assert scene.events.index("physical-finished") < scene.events.index("media_receive_release")
        assert scene.service._admission.stats.active == 0 and scene.service.cleanup_quiescent
    finally:
        finish_authority.set()
        finish_receive.set()
        await _settle(content, owner)
        await scene.service.drain_cleanup()


async def test_service_stop_does_not_disable_an_independent_service(scene):
    other = uploads.MediaUploadService(scene.ring)
    scene.service.begin_shutdown()
    with pytest.raises(HTTPException) as error:
        await scene.service.content(_request(scene), scene.upload_id)
    assert (error.value.status_code, error.value.detail) == (503, "media_unavailable")
    assert scene.claims == 0
    assert await other.drain_cleanup(), "observation_alone_must_not_stop_the_other_service"

    async def receive():
        return {"type": "http.request", "body": DATA}

    result = await other.content(_request(scene, receive), scene.upload_id)
    assert result["state"] == "quarantined" and scene.claims == 1
    assert await other.drain_cleanup() and await scene.service.drain_cleanup()
    assert other.cleanup_quiescent and scene.service.cleanup_quiescent
    assert other._admission.stats.active == 0


def _guards(monkeypatch, app, *, fail_at=None, observations=None):
    def guard(name):
        async def check(connection):
            assert app.state.media_cleanup_healthy is False
            if observations is not None:
                observations.append(name)
            if name == fail_at:
                raise RuntimeError("synthetic_startup_guard_failed")
        return check
    monkeypatch.setattr(main, "assert_runtime_role", guard("runtime"))
    monkeypatch.setattr(media_storage_runtime, "assert_media_storage_runtime_role", guard("media"))
    monkeypatch.setattr(main, "assert_identity_role", guard("identity"))


async def test_cleanup_health_becomes_true_only_after_all_startup_guards(monkeypatch):
    app = make_app()
    observations = []
    assert app.state.media_cleanup_healthy is False
    _guards(monkeypatch, app, observations=observations)
    async with app.router.lifespan_context(app):
        assert observations == ["runtime", "media", "identity"]
        assert app.state.media_cleanup_healthy is True
    assert app.state.media_cleanup_healthy is True
    assert app.state.engine.disposed == app.state.identity_engine.disposed == 1


@pytest.mark.parametrize("fail_at", ["runtime", "media", "identity"])
async def test_failed_startup_stays_unhealthy_even_when_final_drain_succeeds(monkeypatch, fail_at):
    app = make_app()
    _guards(monkeypatch, app, fail_at=fail_at)
    service = app.state.media_upload_service
    drains = []

    async def drain():
        assert service._stopping and app.state.media_cleanup_healthy is False
        drains.append(True)
        return True

    monkeypatch.setattr(service, "drain_cleanup", drain)
    with pytest.raises(RuntimeError, match="^synthetic_startup_guard_failed$"):
        async with app.router.lifespan_context(app):
            raise AssertionError("failed_startup_must_not_serve")
    assert drains == [True] and app.state.media_cleanup_healthy is False
    assert app.state.engine.disposed == app.state.identity_engine.disposed == 1


@pytest.mark.parametrize("owned_kind", ["content", "cleanup"])
async def test_failed_drain_keeps_engines_alive_while_an_owned_operation_remains(monkeypatch, owned_kind):
    app = make_app()
    service = app.state.media_upload_service
    _guards(monkeypatch, app)
    owner = asyncio.get_running_loop().create_future()
    registry = service._content_owners if owned_kind == "content" else service._cleanup_tasks

    async def drain():
        assert service._stopping and app.state.media_cleanup_healthy is False
        assert not service.cleanup_quiescent
        assert app.state.engine.disposed == app.state.identity_engine.disposed == 0
        return False

    monkeypatch.setattr(service, "drain_cleanup", drain)
    try:
        with pytest.raises(RuntimeError, match="^media_upload_shutdown_incomplete$"):
            async with app.router.lifespan_context(app):
                registry.add(owner)
                assert app.state.media_cleanup_healthy is True
        assert not owner.done() and not owner.cancelled()
        assert app.state.media_cleanup_healthy is False
        assert app.state.engine.disposed == app.state.identity_engine.disposed == 0
    finally:
        registry.discard(owner)
        if not owner.done():
            owner.set_result(None)
