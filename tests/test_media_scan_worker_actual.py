"""Real owned Windows child through worker; scripted store, no PostgreSQL or AV."""
import asyncio
import json
import sys
import threading

import pytest

from messenger_platform_api.media_blob_crypto import MediaKeyRing
from messenger_platform_jobs.media_inspection import MediaInspector
from messenger_platform_jobs import media_scan_worker as scanner
from test_media_scan_worker import ACCOUNT, JOB, PAYLOAD, TENANT, WORKER, Store


def state():
    ring = MediaKeyRing("worker-native-test", {"worker-native-test": bytes(range(32))})
    store = Store(scanner, ring, candidate=JOB)
    worker = scanner.ScannerWorker(store, ring, MediaInspector(),
        tenant_id=TENANT, account_id=ACCOUNT, worker_id=WORKER)
    return worker, store


def track_owned_process(monkeypatch, store):
    assert sys.platform == "win32", "this profile requires the qualified Windows adapter"
    from messenger_platform_jobs._media_inspection_windows import WindowsProcess

    started = threading.Event()
    cleanup = []
    original_start, original_stop = WindowsProcess.start, WindowsProcess.stop

    def start_owned(child, *args, **kwargs):
        assert store.active == 0
        result = original_start(child, *args, **kwargs)
        started.set()
        return result

    def stop_owned(child, timeout=3):
        result = original_stop(child, timeout)
        cleanup.append({**result, **child.accounting()})
        return result

    monkeypatch.setattr(WindowsProcess, "start", start_owned)
    monkeypatch.setattr(WindowsProcess, "stop", stop_owned)
    return started, cleanup


def save_cleanup(tmp_path, cleanup, *, native_kind, result):
    assert len(cleanup) == 1
    value = cleanup[0]
    assert value["active_processes"] == 0 and value["direct_handle_reaped"] is True
    assert 1 <= value["total_processes"] <= 8
    # No PID, payload, claim token or key goes into this diagnostic.
    (tmp_path / "owned-worker-cleanup.json").write_text(json.dumps({
        "store": "scripted", "native_kind": native_kind, "result": result,
        "active_processes": value["active_processes"],
        "total_processes": value["total_processes"],
        "direct_handle_reaped": value["direct_handle_reaped"], "antivirus": "not_run",
    }, sort_keys=True) + "\n", encoding="utf-8")


async def test_worker_real_structural_child_returns_before_capture_only_after_cleanup(monkeypatch, tmp_path):
    worker, store = state()
    started, cleanup = track_owned_process(monkeypatch, store)
    try:
        assert await asyncio.wait_for(worker.turn(), 15) is scanner.ScanTurnOutcome.PROJECTED
        assert started.is_set() and store.active == 0
        assert len(store.claim_calls) == len(store.capture_calls) == len(store.project_calls) == 1
        observation = store.capture_calls[0][1]
        assert (observation.outcome, observation.code) == ("structural_ok", "structural_ok")
        assert observation.claim.descriptor.byte_length == len(PAYLOAD)
        assert observation.av_outcome == "not_run"
        assert not worker.poisoned and worker.pending_capture is None
        save_cleanup(tmp_path, cleanup, native_kind="real_structural_inspector", result="projected")
    finally:
        await worker.close()


async def test_worker_cancellation_settles_real_owned_probe_before_no_verdict_finish(monkeypatch, tmp_path):
    worker, store = state()
    started, cleanup = track_owned_process(monkeypatch, store)
    from messenger_platform_jobs import _media_inspection_process as process

    executable = process._command()[0]
    # A controlled sleeping Python probe exercises the real Job cancellation.
    # It supplies no decoder verdict, receives no database keys and opens no AV.
    monkeypatch.setattr(process, "_command",
        lambda: [executable, "-I", "-c", "import time;time.sleep(60)"])
    task = asyncio.create_task(worker.turn())
    try:
        async with asyncio.timeout(5):
            while not started.is_set():
                assert not task.done(), "owned native probe did not start"
                await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
        assert store.capture_calls == store.project_calls == []
        assert len(store.finish_calls) == 1 and store.finish_calls[0][2] == "attempt_cancelled"
        assert store.active == 0 and not worker.poisoned
        save_cleanup(tmp_path, cleanup, native_kind="real_owned_sleep_probe", result="attempt_cancelled")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 10)
        await worker.close()
