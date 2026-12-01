import argparse
import asyncio
from datetime import timedelta
import importlib.util
import json
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import httpx
import pytest

from sqlalchemy import func, insert, select, text
from messenger_platform_api import billing_models as bm, billing_payment_models as pm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _database_fixture

db_case = _database_fixture

path = Path(__file__).resolve().parents[1]/"scripts"/"load_simulator.py"
spec = importlib.util.spec_from_file_location("load_simulator", path)
load = importlib.util.module_from_spec(spec)
spec.loader.exec_module(load)


def test_quantiles_and_target_plan():
    assert load.quantiles(range(1, 101)) == {"count": 100, "p50": 50, "p95": 95, "p99": 99, "max": 100}
    assert load.quantiles([])["p95"] is None
    args = argparse.Namespace(profile="target", inflight=150, api_url="http://127.0.0.1:8000")
    result = load.plan_from_args(args)
    assert result["logical_accounts"] == 1000 and result["scheduled_attempts"] == 24000
    args.api_url = "https://public.example/"
    with pytest.raises(ValueError):
        load.plan_from_args(args)


def test_worker_environment_never_inherits_admin_identity_or_other_secrets():
    env = {"DATABASE_URL": "synthetic-runtime", "DATABASE_ADMIN_URL": "synthetic-admin",
        "IDENTITY_DATABASE_URL": "synthetic-identity", "OTHER_API_KEY": "synthetic-secret",
        "APP_ENCRYPTION_KEY": "synthetic-data-key", "WORKER_TENANT_IDS": "unrelated-demo-ids",
        "WORKER_GROUP": "unrelated", "Path": "synthetic-path", "PYTHONPATH": "source-paths"}
    result = load.jobs_environment(env, "synthetic")
    assert result["WORKER_TENANT_IDS"] == "" and result["WORKER_GROUP"] == "load-synthetic"
    assert result["DATABASE_URL"] == "synthetic-runtime" and result["Path"] == "synthetic-path"
    assert not any(name in result for name in ("DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL", "OTHER_API_KEY"))
    assert result["DATABASE_POOL_SIZE"] == "4" and result["DATABASE_MAX_OVERFLOW"] == "0"
    api = load.child_environment({**env, "DATABASE_POOL_SIZE": "100", "DATABASE_MAX_OVERFLOW": "100"})
    assert not any(name in api for name in ("DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL", "OTHER_API_KEY",
        "WORKER_GROUP", "WORKER_TENANT_IDS"))
    assert api["DATABASE_POOL_SIZE"] == "4" and api["DATABASE_MAX_OVERFLOW"] == "0"


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_tenant_shards_cover_every_fixture_exactly_once(count):
    assignments = load.fixture_worker_groups("synthetic", 100, count)
    groups = load.worker_groups("synthetic", count)
    shards = [{index for index, group in enumerate(assignments) if group == worker} for worker in groups]
    assert len(assignments) == 100 and len(set(groups)) == count
    assert set.union(*shards) == set(range(100)) and sum(map(len, shards)) == 100
    assert max(map(len, shards))-min(map(len, shards)) <= 1
    for index, group in enumerate(groups):
        env = load.jobs_environment({"WORKER_TENANT_IDS": "unrelated"}, "synthetic", index, count)
        assert env["WORKER_GROUP"] == group and env["WORKER_TENANT_IDS"] == ""


def test_owned_process_plan_bounds_and_connection_budget():
    args = argparse.Namespace(profile="target", inflight=150, api_url="http://127.0.0.1:8000",
        api_workers=4, jobs_workers=4, api_pid=None)
    plan = load.plan_from_args(args)
    assert plan["connection_budget"]["owned_total_max"] == 34
    args.api_pid = 123
    with pytest.raises(ValueError, match="mutually_exclusive"):
        load.plan_from_args(args)
    args.api_pid = None
    for api, jobs in ((5, 1), (-1, 1), (0, 0), (0, 5)):
        args.api_workers, args.jobs_workers = api, jobs
        with pytest.raises(ValueError, match="process_count_invalid"):
            load.plan_from_args(args)
    args.api_workers, args.jobs_workers, args.api_routing = 0, 1, "round-robin"
    with pytest.raises(ValueError, match="round_robin_requires_owned_api"):
        load.plan_from_args(args)
    args.api_workers = 4
    assert load.plan_from_args(args)["api_routing"] == "round-robin"


async def test_engine_pool_limits_are_validated_and_explicit_kwargs_override_env(monkeypatch):
    monkeypatch.setenv("DATABASE_POOL_SIZE", "4")
    monkeypatch.setenv("DATABASE_MAX_OVERFLOW", "0")
    engines = [load.make_engine("postgresql+asyncpg://synthetic@127.0.0.1/synthetic"),
        load.make_engine("postgresql+asyncpg://synthetic@127.0.0.1/synthetic", pool_size=2, max_overflow=0)]
    try:
        assert [engine.pool.size() for engine in engines] == [4, 2]
        assert all(engine.pool._max_overflow == 0 for engine in engines)
        for size, overflow in ((0, 0), (4, -1), (101, 0), (4, 101), (True, 0)):
            with pytest.raises(ValueError):
                load.make_engine("postgresql+asyncpg://synthetic@127.0.0.1/synthetic",
                                 pool_size=size, max_overflow=overflow)
        monkeypatch.setenv("DATABASE_POOL_SIZE", "invalid")
        with pytest.raises(ValueError):
            load.make_engine("postgresql+asyncpg://synthetic@127.0.0.1/synthetic")
    finally:
        for engine in engines:
            await engine.dispose()


def test_group_resources_sum_all_pids_and_mark_incomplete_probes():
    class Probe:
        missing = False

        def process(self, pid):
            if pid == 2 and self.missing:
                return None
            return {"rss_bytes": pid*100, "peak_rss_bytes": pid*120, "cpu_seconds": float(pid)}

    probe = Probe()
    healthy = load.process_group_resources(probe, [1, 2])
    assert healthy["rss_bytes"] == 300 and healthy["cpu_seconds"] == 3.0
    assert healthy["sum_process_lifetime_peak_rss_bytes"] == 360
    assert "peak_rss_bytes" not in healthy and healthy["by_pid"]["1"]["peak_rss_bytes"] == 120
    assert healthy["missing_pids"] == [] and set(healthy["by_pid"]) == {"1", "2"}
    probe.missing = True
    incomplete = load.process_group_resources(probe, [1, 2])
    assert incomplete["missing_pids"] == [2]
    assert incomplete["rss_bytes"] is None and incomplete["cpu_seconds"] is None
    assert incomplete["sum_process_lifetime_peak_rss_bytes"] is None
    report = {"unmeasured": []}
    load.note_group_resource_availability(report, "jobs", healthy, [incomplete])
    assert "missing/unreadable PID" in report["unmeasured"][0]


@pytest.mark.parametrize("owned_api", [False, True])
def test_final_report_does_not_confuse_client_completion_with_server_completion(owned_api):
    report = {"unmeasured": []}
    load.note_final_measurement(report, owned_api)
    assert "client request coroutines settled" in report["final_measurement"]
    if owned_api:
        assert "owned API children also stopped and reaped" in report["final_measurement"]
        assert report["unmeasured"] == []
    else:
        assert "server-side completion after client timeout/transport error is unknown" in report["final_measurement"]
        assert "final counters may still change" in report["final_measurement"]
        assert "does not prove server handlers have finished" in report["unmeasured"][0]


def lifecycle_environment(tmp_path):
    # A local ASGI fixture exercises real Uvicorn/socket/lifespan/process cleanup
    # without reading project credentials, connecting PostgreSQL or sending load.
    (tmp_path/"load_lifecycle_app.py").write_text('''
import json
import os
async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})
                return
    else:
        body = json.dumps({"pid": os.getpid(), "pool": os.environ["DATABASE_POOL_SIZE"],
            "overflow": os.environ["DATABASE_MAX_OVERFLOW"],
            "forbidden": any(name in os.environ for name in
                ("DATABASE_ADMIN_URL", "IDENTITY_DATABASE_URL", "OTHER_API_KEY", "WORKER_TENANT_IDS"))}).encode()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": body})
async def fail(scope, receive, send):
    await send({"type": "lifespan.startup.failed", "message": "synthetic startup failure"})
''', encoding="utf-8")
    # local.environment() lists app/package roots, not scripts. The owned entry
    # point must resolve from the repository cwd without a scripts PYTHONPATH.
    return {**os.environ, "PYTHONPATH": str(tmp_path),
        "DATABASE_ADMIN_URL": "synthetic-admin-secret", "IDENTITY_DATABASE_URL": "synthetic-identity-secret",
        "OTHER_API_KEY": "synthetic-unrelated-secret", "WORKER_TENANT_IDS": "unrelated-tenants"}


@pytest.mark.parametrize("early_exit", [False, True])
@pytest.mark.parametrize("routing", ["shared-socket", "round-robin"])
async def test_owned_local_api_lifecycle_reaps_every_direct_child_and_releases_socket(tmp_path, early_exit, routing):
    owned = load.OwnedProcesses(tmp_path, "lifecycle")
    urls = []
    try:
        urls = await owned.start_api(lifecycle_environment(tmp_path), 2, app="load_lifecycle_app:app", routing=routing)
        assert len(owned.pids("api")) == 2 and len(set(owned.pids("api"))) == 2
        assert len(set(urls)) == (2 if routing == "round-robin" else 1)
        assert all(item["process"].args[0] == (load.sys._base_executable if os.name == "nt" else load.sys.executable)
                   for item in owned.children)
        owned.assert_running()
        async with httpx.AsyncClient(trust_env=False) as client:
            for index, url in enumerate(urls):
                payload = (await client.get(url)).json()
                assert payload["pid"] in owned.pids("api") and payload["pool"] == "4" and payload["overflow"] == "0"
                assert payload["forbidden"] is False
                if routing == "round-robin":
                    assert payload["pid"] == owned.pids("api")[index]
        if early_exit:
            victim = owned.children[0]["process"]
            victim.terminate()
            await asyncio.to_thread(victim.wait, timeout=5)
            with pytest.raises(RuntimeError, match="owned_load_process_exited"):
                owned.assert_running()
    finally:
        await owned.close()
    assert all(item["process"].poll() is not None for item in owned.children)
    assert not owned.listeners and not list(tmp_path.glob("*.ready"))
    assert all(log.closed for log in owned.logs)
    # Windows connection refusal can take multiple SYN retries, so an HTTP
    # timeout is not release evidence. Rebind this exact owned port exclusively;
    # SO_REUSEADDR must not allow a false positive while a listener is still live.
    for url in urls:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as released:
            if os.name == "nt":
                released.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            released.bind(("127.0.0.1", urlsplit(url).port))
            released.listen(1)
    log = "".join(path.read_text(encoding="utf-8") for path in tmp_path.glob("*.log"))
    assert not any(value in log for value in ("synthetic-admin-secret", "synthetic-identity-secret", "synthetic-unrelated-secret"))
    await owned.close()  # Cleanup is idempotent.


@pytest.mark.parametrize("routing", ["shared-socket", "round-robin"])
async def test_owned_api_startup_failure_stops_sibling_children(tmp_path, routing):
    owned = load.OwnedProcesses(tmp_path, "startup-failure")
    with pytest.raises(RuntimeError, match="owned_load_process_exited"):
        await owned.start_api(lifecycle_environment(tmp_path), 2, app="load_lifecycle_app:fail", routing=routing)
    assert len(owned.children) == 2
    assert all(item["process"].poll() is not None for item in owned.children)
    assert not owned.listeners and all(log.closed for log in owned.logs)


async def test_partial_checkpoint_failure_still_closes_resources_and_reports_without_deleting(monkeypatch, tmp_path):
    lifecycle = []

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def scalar(self, statement):
            return "synthetic"

    class Engine:
        def connect(self):
            return Connection()

        async def dispose(self):
            lifecycle.append("engine_disposed")

    class Owned(load.OwnedProcesses):
        async def close(self):
            await super().close()
            lifecycle.append("owned_closed")

    class Sink(load.HMACSink):
        async def close(self):
            await super().close()
            lifecycle.append("sink_closed")

    sink = Sink()
    original_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"mode": "simulator"}))

    async def partial_checkpoint(engine, config, env, run_id, sink, port, checkpoint):
        checkpoint.write_bytes(b"partial-encrypted-checkpoint")
        raise OSError("synthetic-sensitive-disk-error")

    async def forbidden_cleanup(*args):
        pytest.fail("Unknown fixture IDs must never trigger database mutations")

    monkeypatch.setattr(load, "ROOT", tmp_path)
    monkeypatch.setattr(load, "guarded_environment", lambda: {
        "DATABASE_ADMIN_URL": "synthetic-admin", "APP_ENCRYPTION_KEY": load.Fernet.generate_key().decode()})
    monkeypatch.setattr(load, "make_engine", lambda *args, **kwargs: Engine())
    monkeypatch.setattr(load, "source_revision", lambda: {"status": "synthetic"})
    monkeypatch.setattr(load, "OwnedProcesses", Owned)
    monkeypatch.setattr(load, "HMACSink", lambda: sink)
    monkeypatch.setattr(load.httpx, "AsyncClient", lambda **kwargs: original_client(transport=transport, **kwargs))
    monkeypatch.setattr(load, "create_fixtures", partial_checkpoint)
    monkeypatch.setattr(load, "revoke_fixtures", forbidden_cleanup)
    monkeypatch.setattr(load, "remove_fixtures", forbidden_cleanup)
    args = argparse.Namespace(profile="smoke", inflight=1, api_url="http://127.0.0.1:8000", api_pid=None)
    assert await load.run(load.plan_from_args(args), args) == 1
    assert lifecycle == ["owned_closed", "sink_closed", "engine_disposed"]
    assert not sink.server.is_serving() and not sink.server.sockets
    folder = tmp_path/"work"/"load"
    checkpoint = next(folder.glob("*.fixtures.fernet"))
    assert checkpoint.read_bytes() == b"partial-encrypted-checkpoint"
    report = json.loads(next(folder.glob("*.json")).read_text(encoding="utf-8"))
    assert report["status"] == "harness_error" and report["error_type"] == "OSError"
    assert report["checkpoint_decode_error_type"] == report["cleanup_error_type"] == "InvalidToken"
    assert report["cleanup"] == "incomplete_encrypted_fixture_checkpoint_retained"
    assert report["finished_at"] and "synthetic-sensitive-disk-error" not in json.dumps(report)


async def test_actual_capacity_fixtures_have_periods_allocations_and_scoped_safe_cleanup(db_case, tmp_path):
    """Exercise current production admission/settlement, not a mirrored SQL mock."""
    case = db_case
    run_id = uuid4().hex
    config = {"tenants": 2, "accounts_per_tenant": 2, "jobs_workers": 1, "scheduled_attempts": 4}
    sink, fixtures = load.HMACSink(), []
    tenants, users = [], []
    try:
        fixtures = await load.create_fixtures(case.admin, config,
            {"APP_ENCRYPTION_KEY": case.settings.encryption_key}, run_id, sink, 12345,
            tmp_path / "owned-fixture-checkpoint.fernet")
        tenants, users = [row["tenant"] for row in fixtures], [row["user"] for row in fixtures]
        worker = Worker(case.engine, case.settings)
        for fixture in fixtures:
            async with tenant_session(case.engine, fixture["tenant"]) as session:
                subscription = (await session.execute(select(bm.subscriptions))).mappings().one()
                period = (await session.execute(select(bm.periods))).mappings().one()
                assert subscription["billing_mode"] == "legacy_synthetic" and subscription["currency"] is None
                assert (subscription["account_slot_limit"], subscription["operator_seat_limit"]) == (1000, 1000)
                assert subscription["current_period_id"] == period["id"]
                assert (period["ends_at"]-period["begins_at"]).days == 30
                assert await session.scalar(select(func.count()).select_from(bm.account_allocations)) == 2
                assert await session.scalar(select(func.count()).select_from(bm.seat_allocations)) == 1
                await session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=fixture["tenant"],
                    subscription_id=subscription["id"], control_version=1, action="fixture.cleanup-proof",
                    idempotency_key=run_id, request_hash="5"*64, response_snapshot={"synthetic": True}))
            for index, account in enumerate(fixture["accounts"]):
                response = await case.client.post("/v1/messages", headers={
                    "Authorization": "Bearer "+fixture["token"], "Idempotency-Key": f"fixture-{index}"},
                    json={"account_id": str(account), "destination": {"chat_id": "synthetic-harness"},
                          "content": {"type": "text", "text": "Synthetic load fixture verification"}})
                assert response.status_code == 202
            assert await worker.process_one(fixture["tenant"])
            assert await worker.process_one(fixture["tenant"])
            async with tenant_session(case.engine, fixture["tenant"]) as session:
                period = (await session.execute(select(bm.periods))).mappings().one()
                quota = (await session.execute(select(m.quotas))).mappings().one()
                assert (period["reserved"], period["committed"]) == (0, 2)
                assert (quota["reserved"], quota["committed"]) == (0, 2)
                assert set((await session.execute(select(m.usage.c.billing_period_id))).scalars()) == {period["id"]}
                # A newer immutable financial row must not break the harness's
                # exact tenant cleanup, or cause deletion of provider truth.
                price = (await session.execute(select(bm.prices).where(
                    bm.prices.c.plan_version_id == bm.BASIC_PLAN_ID, bm.prices.c.currency == "RUB"))).mappings().one()
                now = await session.scalar(select(func.clock_timestamp()))
                await session.execute(insert(pm.invoices).values(id=uuid4(), tenant_id=fixture["tenant"],
                    subscription_id=subscription["id"], predecessor_period_id=period["id"], target_period_id=uuid4(),
                    kind="purchase", plan_version_id=price["plan_version_id"], price_version_id=price["id"],
                    currency="RUB", precision=2, amount_minor=10000, account_slot_limit=2, operator_seat_limit=3,
                    send_limit=10000, storage_bytes_limit=10*1024*1024, price_snapshot={"synthetic_fixture": run_id},
                    target_begins_at=now, target_ends_at=now+timedelta(days=30), expires_at=now+timedelta(minutes=10)))
        observed = await load.snapshot(case.admin, tenants)
        assert observed["billing_period"] == observed["quota"] == {"reserved": 0, "committed": 4}
        assert json.loads(json.dumps(observed))["billing_period"] == observed["billing_period"]
        await load.remove_fixtures(case.admin, tenants, users)
        async with case.admin.connect() as connection:
            assert await connection.scalar(select(func.count()).select_from(m.workspaces).where(m.workspaces.c.id.in_(tenants))) == 0
            for table in (*bm.TENANT_TABLES, *pm.TENANT_TABLES):
                assert await connection.scalar(select(func.count()).select_from(table).where(table.c.tenant_id.in_(tenants))) == 0
            assert await connection.scalar(select(func.count()).select_from(bm.plans)) == 3
            preserved_accounts = {UUID(case.a["account_id"]), UUID(case.b["account_id"])}
            assert set((await connection.execute(select(m.accounts.c.id).where(
                m.accounts.c.id.in_(preserved_accounts)))).scalars()) == preserved_accounts
            assert await connection.scalar(text("SELECT tgenabled::text FROM pg_trigger WHERE tgname='billing_change_immutable'")) == 'O'
            assert not await connection.scalar(text("SELECT count(*) FROM pg_trigger "
                "WHERE tgname=ANY(:names) AND tgenabled<>'O'"), {"names": list(pm.IMMUTABLE_TENANT_TABLES.values())})
        # Repeat exact empty-tree cleanup to prove trigger restoration/idempotency.
        await load.remove_fixtures(case.admin, tenants, users)
    finally:
        if tenants:
            await load.remove_fixtures(case.admin, tenants, users)


async def test_bounded_rate_scheduler_accounts_for_every_attempt_under_backpressure():
    active = maximum = 0
    calls = []

    async def respond(request):
        nonlocal active, maximum
        active += 1
        maximum = max(maximum, active)
        calls.append(request.headers["Idempotency-Key"])
        try:
            await asyncio.sleep(0.025)
            return httpx.Response(202, json={"message_id": str(uuid4())})
        finally:
            active -= 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="http://127.0.0.1:8000") as client:
        result, accepted = await load.send_phase(client, [{"id": uuid4(), "token": "synthetic"}],
            "synthetic", "baseline", 50, 1, 1, 0)
    assert result["scheduled_attempts"] == result["issued_attempts"] == len(accepted) == len(set(calls)) == 50
    assert maximum == result["inflight_peak"] == 1
    assert result["schedule_lag_ms"]["p95"] > 100
    assert result["achieved_issue_rate"] < 45 and not result["errors"]


async def test_invalid_accepted_response_is_counted_once_and_cancellation_drains_tasks():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(202, json={})),
                                 base_url="http://127.0.0.1:8000") as client:
        result, accepted = await load.send_phase(client, [{"id": uuid4(), "token": "synthetic"}],
            "synthetic", "baseline", 3, 1, 1, 0)
    assert result["issued_attempts"] == 3 and result["all_request_latency_ms"]["count"] == 3
    assert result["errors"] == {"transport_or_invalid_response": 3} and not accepted
    entered, exited = asyncio.Event(), asyncio.Event()

    async def blocked(request):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            exited.set()

    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked), base_url="http://127.0.0.1:8000") as client:
        phase = asyncio.create_task(load.send_phase(client, [{"id": uuid4(), "token": "synthetic"}],
            "synthetic", "baseline", 100, 10, 1, 0))
        await asyncio.wait_for(entered.wait(), 1)
        phase.cancel()
        with pytest.raises(asyncio.CancelledError):
            await phase
    assert exited.is_set()


async def test_round_robin_target_counts_preserve_global_inflight_and_redact_error_bodies():
    active = maximum = 0
    calls = [[], []]

    def handler(target):
        async def respond(request):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            calls[target].append(request.headers["Idempotency-Key"])
            try:
                await asyncio.sleep(0.01)
                if target == 1 and len(calls[target]) == 1:
                    raise httpx.ReadTimeout("synthetic-sensitive-transport-body")
                if target == 1 and len(calls[target]) == 2:
                    return httpx.Response(202, json={"private": "synthetic-sensitive-response-body"})
                return httpx.Response(202, json={"message_id": str(uuid4())})
            finally:
                active -= 1
        return respond

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler(0)), base_url="http://127.0.0.1:10001") as first:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler(1)), base_url="http://127.0.0.1:10002") as second:
            result, accepted = await load.send_phase([first, second], [{"id": uuid4(), "token": "synthetic"}],
                "synthetic", "baseline", 20, 1, 1, 0)
    assert result["issued_attempts"] == 20 and len(accepted) == 18
    assert maximum == result["inflight_peak"] == 1
    assert list(map(len, calls)) == [10, 10] and len(set(calls[0]+calls[1])) == 20
    assert result["error_types"] == {"transport.ReadTimeout": 1, "invalid_response.KeyError": 1}
    assert [target["issued_attempts"] for target in result["api_targets"]] == [10, 10]
    assert [target["accepted"] for target in result["api_targets"]] == [10, 8]
    assert result["api_targets"][0]["errors"] == {}
    assert result["api_targets"][1]["error_types"] == result["error_types"]
    assert "synthetic-sensitive" not in json.dumps(result)


async def test_local_sink_requires_exact_raw_hmac_and_fixture_scope():
    sink = load.HMACSink()
    account, tenant, event = str(uuid4()), str(uuid4()), str(uuid4())
    sink.accounts["/sink/test"] = {"id": account, "tenant_id": tenant, "secret": "synthetic-secret"}
    port = await sink.start()
    raw = json.dumps({"event_id": event, "account_id": account, "workspace_id": tenant, "synthetic": True}).encode()
    timestamp = int(time.time())
    headers = {"X-MP-Timestamp": str(timestamp), "X-MP-Event-ID": event,
        "X-MP-Signature": load.sign_webhook("synthetic-secret", timestamp, raw)}
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            url = f"http://127.0.0.1:{port}/sink/test"
            assert (await client.post(url, content=raw, headers=headers)).status_code == 204
            assert (await client.post(url, content=raw, headers=headers)).status_code == 204
            assert (await client.post(url, content=raw+b" ", headers=headers)).status_code == 400
        assert sink.requests == 2 and len(sink.events) == 1 and sink.duplicates == 1 and sink.invalid == 1
    finally:
        await sink.close()


def test_resource_probe_excludes_identity_fields():
    probe = load.WindowsResources()
    host = probe.host()
    assert host["logical_cpus"] > 0
    assert not any(name in host for name in ("hostname", "username", "command_line"))
    process = probe.process(os.getpid())
    if os.name == "nt":
        assert process["rss_bytes"] > 0 and process["cpu_seconds"] > 0


def test_source_revision_reports_commit_and_dirty_without_filenames(monkeypatch):
    calls = []

    def git(command, **kwargs):
        calls.append(command)
        assert kwargs["cwd"] == load.ROOT and kwargs["timeout"] == 5
        result = "a"*40+"\n" if "rev-parse" in command else " M sensitive-filename.py\n"
        return load.subprocess.CompletedProcess(command, 0, stdout=result)

    monkeypatch.setattr(load.subprocess, "run", git)
    result = load.source_revision()
    assert result["git_commit"] == "a"*40 and result["dirty"] is True
    assert result["status"] == "available" and "not independently verified" in result["scope"]
    assert "sensitive-filename" not in json.dumps(result) and len(calls) == 2

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("synthetic unrecorded path")

    monkeypatch.setattr(load.subprocess, "run", unavailable)
    result = load.source_revision()
    assert result["status"] == "unavailable" and result["git_commit"] is None and result["dirty"] is None
    assert "synthetic" not in json.dumps(result)


def test_api_resource_probe_unavailable_is_explicit_and_never_zero_measurement():
    healthy = {"rss_bytes": 1234, "cpu_seconds": 1.0}
    for pid, initial, samples, expected in (
        (None, None, [None], "supply --api-pid"),
        (123, None, [None], "supplied PID unavailable"),
        (123, healthy, [], "supplied PID unavailable"),
        (123, healthy, [healthy, None], "some intervals"),
        (123, {**healthy, "cpu_seconds": None}, [healthy], "initial GetProcessTimes"),
        (123, healthy, [{**healthy, "cpu_seconds": None}], "one or more GetProcessTimes"),
    ):
        report = {"unmeasured": []}
        load.note_api_resource_availability(report, pid, initial, samples)
        assert any(expected in item for item in report["unmeasured"])
    report = {"unmeasured": []}
    load.note_api_resource_availability(report, 123, healthy, [healthy])
    assert report["unmeasured"] == []
