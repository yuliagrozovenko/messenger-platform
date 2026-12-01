"""Actual owned HTTP GET overlap; source preparation is not executed evidence.

The first authorized GET pauses immediately before its frozen SQL RPC while its
outer parent/IAM locks are held. An independently tagged second GET must either
reach that RPC (old compatible SHARE parents) or actually wait on the first PID
(fixed early NO KEY UPDATE). Only then is the first released. Both requests must
succeed without changing rows. This is HTTPX ASGITransport, not uvicorn/TCP proof.
No database/role/schema corruption or authority replacement is used.
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar

import pytest
import sqlalchemy as sa

from messenger_platform_api import media_auth, media_uploads
from test_media_storage_quarantine import quarantine_scratch as _quarantine_fixture
from test_media_upload_http import (
    _body, _fingerprint, _public, _status, media_http_case as _media_http_fixture,
)


quarantine_scratch = _quarantine_fixture
media_http_case = _media_http_fixture
_REQUEST_TAG = ContextVar("synthetic_media_get_overlap", default=None)


async def _overlap_witness(case, second_target, configured, second_pids, first_pid):
    """Bounded observation of real lock ownership, never a sleep-based barrier."""
    deadline = asyncio.get_running_loop().time()+0.9
    await asyncio.wait_for(configured.wait(), 0.9)
    async with case.fixture.admin.connect() as connection:
        while asyncio.get_running_loop().time() < deadline:
            if second_target.is_set():
                return "second-at-rpc"
            if second_pids:
                rows = (await connection.execute(sa.text("SELECT activity.pid,pg_blocking_pids(activity.pid) AS blockers "
                    "FROM pg_stat_activity activity WHERE activity.datname=current_database() "
                    "AND activity.pid=ANY(CAST(:pids AS integer[]))"), {"pids": sorted(second_pids)})).mappings().all()
                if any(first_pid in row["blockers"] for row in rows):
                    return "second-blocked-on-first"
            remaining = deadline-asyncio.get_running_loop().time()
            if remaining <= 0:
                break
            # This finite event wait only schedules the next lock observation;
            # elapsed time alone is never evidence that requests overlapped.
            try:
                await asyncio.wait_for(second_target.wait(), min(0.025, remaining))
            except TimeoutError:
                pass
    raise AssertionError("media_get_overlap_not_observed")


@pytest.mark.parametrize("route,target_rpc", [("metadata", "media_metadata_get"), ("listing", "media_metadata_list")],
    ids=["metadata", "listing"])
async def test_authorized_media_gets_overlap_without_parent_lock_upgrade_or_row_changes(media_http_case, monkeypatch, route, target_rpc):
    case = media_http_case
    reserved = await case.client.post("/v1/media/uploads", json=_body(case),
        headers={"Idempotency-Key": "synthetic-get-overlap-"+route})
    _status(reserved, 201)
    _public(reserved.json(), allow_ticket=True)
    upload_id = reserved.json()["upload_id"]
    path = f"/v1/media/{upload_id}" if route == "metadata" else f"/v1/conversations/{case.conversation}/media"
    before = await _fingerprint(case)
    original_rpc, original_configure = media_uploads._rpc, media_auth._configure
    first_paused, release_first, second_target, configured = (asyncio.Event() for _ in range(4))
    first_pid, second_pids = None, set()

    async def observed_configure(session, tenant_id):
        await original_configure(session, tenant_id)
        if _REQUEST_TAG.get() == "second":
            # Record every second-request phase after configuration and before
            # that phase can acquire its account/domain parent locks.
            second_pids.add(await session.scalar(sa.text("SELECT pg_backend_pid()")))
            configured.set()

    async def observed_rpc(session, name, **values):
        nonlocal first_pid
        if name == target_rpc and _REQUEST_TAG.get() == "first":
            if first_paused.is_set():
                raise AssertionError("unexpected_first_media_get_rpc_repeat")
            first_pid = await session.scalar(sa.text("SELECT pg_backend_pid()"))
            first_paused.set()
            await asyncio.wait_for(release_first.wait(), 1.5)
        elif name == target_rpc and _REQUEST_TAG.get() == "second":
            second_target.set()
        return await original_rpc(session, name, **values)

    async def get(tag):
        token = _REQUEST_TAG.set(tag)
        try:
            return await case.client.get(path)
        finally:
            _REQUEST_TAG.reset(token)

    monkeypatch.setattr(media_auth, "_configure", observed_configure)
    monkeypatch.setattr(media_uploads, "_rpc", observed_rpc)
    tasks = []
    try:
        first = asyncio.create_task(get("first"), name="synthetic-media-first-get")
        tasks.append(first)
        await asyncio.wait_for(first_paused.wait(), 2)
        assert type(first_pid) is int, "media_first_get_pid_missing"
        second = asyncio.create_task(get("second"), name="synthetic-media-second-get")
        tasks.append(second)
        # The outer timer also bounds a delayed catalog read/cancellation path.
        witness = await asyncio.wait_for(_overlap_witness(case, second_target, configured, second_pids, first_pid), 1)
        assert witness in {"second-at-rpc", "second-blocked-on-first"}
        release_first.set()
        responses = await asyncio.wait_for(asyncio.gather(*tasks), 8)
    finally:
        release_first.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 3)
    for response in responses:
        _status(response, 200)
        _public(response.json())
    first_result, second_result = (response.json() for response in responses)
    assert first_result == second_result
    if route == "metadata":
        item = first_result
    else:
        assert len(first_result["items"]) == 1 and first_result["next_cursor"] is None
        item = first_result["items"][0]
    assert item["upload_id"] == upload_id
    assert item["account_id"] == str(case.account) and item["conversation_id"] == str(case.conversation)
    assert item["state"] == "reserved" and item["version"] == 1 and item["allowed_actions"] == ["delete"]
    assert await _fingerprint(case) == before
