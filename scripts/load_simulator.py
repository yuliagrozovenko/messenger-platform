"""Guarded local HTTP/PostgreSQL/jobs/HMAC capacity harness, synthetic data only.

Default invocation prints a small smoke plan without reading credentials or
opening a socket. --run is required. Owned API children are optional; existing
API/jobs processes are never stopped or restarted.
"""
import argparse
import asyncio
import base64
from collections import Counter
from contextlib import AsyncExitStack
import ctypes
from datetime import timedelta
import hmac
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import secrets
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
for relative in ("scripts", "apps/api", "apps/jobs", "packages/contracts/src", "packages/common/src"):
    sys.path.insert(0, str(ROOT / relative))

import httpx  # noqa: E402
from cryptography.fernet import Fernet  # noqa: E402
from sqlalchemy import MetaData, delete, func, insert, select, text, update  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from local import environment  # noqa: E402
from messenger_platform_api import billing_models as bm, billing_payment_models as pm, billing_refund_models as rm, models as m  # noqa: E402
from messenger_platform_api import inbox_collaboration_models as ic  # noqa: E402
from messenger_platform_api import inbox_realtime_models as rt  # noqa: E402
from messenger_platform_api import inbox_storage_models as storage  # noqa: E402
from messenger_platform_api.db import make_engine  # noqa: E402
from messenger_platform_api.security import create_api_key, encrypt_secret, sign_webhook, utcnow  # noqa: E402


def quantiles(values):
    """Nearest-rank quantiles, milliseconds throughout the report."""
    ordered = sorted(values)
    if not ordered:
        return {"count": 0, "p50": None, "p95": None, "p99": None, "max": None}
    return {"count": len(ordered), **{f"p{int(q*100)}": round(ordered[max(0, math.ceil(q*len(ordered))-1)], 3)
            for q in (0.5, 0.95, 0.99)}, "max": round(ordered[-1], 3)}


def source_revision():
    """Read only this checkout's revision; never record filenames or git remotes."""
    result = {"git_commit": None, "dirty": None,
        "scope": "local checkout at run start; running API revision is not independently verified"}
    try:
        options = {"cwd": ROOT, "check": True, "capture_output": True, "text": True, "timeout": 5,
            "creationflags": subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0}
        commit = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], **options).stdout.strip()
        if len(commit) not in (40, 64) or any(char not in "0123456789abcdef" for char in commit):
            raise ValueError("invalid_git_commit")
        changed = subprocess.run(["git", "status", "--porcelain", "--untracked-files=normal"], **options).stdout
        result.update(git_commit=commit, dirty=bool(changed), status="available")
    except (OSError, subprocess.SubprocessError, ValueError):
        result["status"] = "unavailable"
    return result


def note_api_resource_availability(report, api_pid, initial, samples):
    """Null probes are missing evidence, not zero CPU/RSS measurements."""
    unavailable = report["unmeasured"]
    if not api_pid:
        unavailable.append("API process RSS/CPU (supply --api-pid)")
    elif not initial or not any(samples):
        unavailable.append("API process RSS/CPU (supplied PID unavailable, unreadable, or exited)")
    elif any(sample is None for sample in samples):
        unavailable.append("API process RSS/CPU for some intervals (supplied PID became unavailable or unreadable)")
    if initial and initial["cpu_seconds"] is None:
        unavailable.append("API CPU delta (initial GetProcessTimes reading unavailable)")
    elif any(sample and sample["cpu_seconds"] is None for sample in samples):
        unavailable.append("API CPU delta (one or more GetProcessTimes readings unavailable)")


def plan_from_args(args):
    target = args.profile == "target"
    config = dict(tenants=100 if target else 2, accounts_per_tenant=10 if target else 2,
        baseline_rate=100 if target else 10, baseline_seconds=60 if target else 3,
        burst_rate=300, burst_seconds=60 if target else 0, drain_timeout=300 if target else 30)
    for name in config:
        if getattr(args, name, None) is not None:
            config[name] = getattr(args, name)
    config.update(profile=args.profile, inflight=args.inflight, api_url=args.api_url,
        jobs_workers=getattr(args, "jobs_workers", 1), api_workers=getattr(args, "api_workers", 0),
        api_routing=getattr(args, "api_routing", "shared-socket"))
    if not 1 <= config["jobs_workers"] <= 4 or not 0 <= config["api_workers"] <= 4:
        raise ValueError("process_count_invalid")
    if config["api_workers"] and getattr(args, "api_pid", None):
        raise ValueError("api_pid_and_owned_api_are_mutually_exclusive")
    if config["api_routing"] not in ("shared-socket", "round-robin"):
        raise ValueError("api_routing_invalid")
    if config["api_routing"] == "round-robin" and not config["api_workers"]:
        raise ValueError("round_robin_requires_owned_api")
    config["connection_budget"] = {"runtime_per_owned_process": 4, "max_overflow": 0,
        "harness_admin": 2, "owned_total_max": 4*(config["jobs_workers"]+config["api_workers"])+2,
        "existing_api_and_other_processes": "not included"}
    if not 1 <= config["tenants"] <= 100 or not 1 <= config["accounts_per_tenant"] <= 100:
        raise ValueError("fixture_dimensions_invalid")
    config["logical_accounts"] = config["tenants"] * config["accounts_per_tenant"]
    if config["logical_accounts"] > 1000 or not 1 <= args.inflight <= 150:
        raise ValueError("fixture_or_inflight_limit_exceeded")
    for phase in ("baseline", "burst"):
        if not 1 <= config[f"{phase}_rate"] <= 1000 or not 0 <= config[f"{phase}_seconds"] <= 3600:
            raise ValueError("load_phase_invalid")
    if not 1 <= config["drain_timeout"] <= 3600:
        raise ValueError("drain_timeout_invalid")
    config["scheduled_attempts"] = sum(config[f"{phase}_rate"] * config[f"{phase}_seconds"] for phase in ("baseline", "burst"))
    if not 1 <= config["scheduled_attempts"] <= 100000:
        raise ValueError("load_attempt_limit_exceeded")
    parsed = urlsplit(args.api_url)
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.port is None
            or not 1024 <= parsed.port <= 65535 or parsed.path not in ("", "/")
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError("only_literal_loopback_api_is_allowed")
    return config


def guarded_environment():
    env = environment()
    for key in ("DATABASE_ADMIN_URL", "DATABASE_URL"):
        value = make_url(env[key])
        if (value.drivername != "postgresql+asyncpg" or value.host != "127.0.0.1"
                or value.port != 55432 or value.database != "messenger_platform"):
            raise ValueError("only_isolated_local_development_database_is_allowed")
    if env.get("APP_ENV") != "development" or env.get("ALLOW_LOOPBACK_WEBHOOKS") != "1":
        raise ValueError("explicit_development_loopback_configuration_required")
    Fernet(env["APP_ENCRYPTION_KEY"].encode())
    return env


def child_environment(env):
    # A whitelist avoids copying unrelated credentials from the invoking shell.
    names = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "USERPROFILE",
        "APPDATA", "LOCALAPPDATA", "PYTHONPATH", "DATABASE_URL", "APP_ENV", "ALLOW_LOOPBACK_WEBHOOKS",
        "APP_ENCRYPTION_KEY", "DATABASE_RUNTIME_ROLE", "DEPLOYMENT_REGION"}
    result = {name: value for name, value in env.items() if name.upper() in names}
    result.update(DATABASE_POOL_SIZE="4", DATABASE_MAX_OVERFLOW="0")
    return result


def worker_groups(run_id, count):
    if not 1 <= count <= 4:
        raise ValueError("process_count_invalid")
    return ["load-"+run_id+("-"+str(index) if count > 1 else "") for index in range(count)]


def fixture_worker_groups(run_id, tenant_count, count):
    groups = worker_groups(run_id, count)
    return [groups[index % count] for index in range(tenant_count)]


def jobs_environment(env, run_id, index=0, count=1):
    result = child_environment(env)
    result.update(WORKER_GROUP=worker_groups(run_id, count)[index], WORKER_TENANT_IDS="")
    return result


def direct_command(env, module):
    # Windows venv python.exe is a redirector process. Start the actual matching
    # interpreter so the owned PID is the worker we measure and terminate.
    executable = sys.executable
    if os.name == "nt":
        executable = sys._base_executable
        packages = Path(sys.prefix)/"Lib"/"site-packages"
        env["PYTHONPATH"] = str(packages)+os.pathsep+env.get("PYTHONPATH", "")
    return [executable, "-m", module]


def jobs_command(env):
    return direct_command(env, "messenger_platform_jobs")


class OwnedProcesses:
    """All child interpreters are direct children; no Uvicorn process manager."""
    def __init__(self, folder, run_id):
        self.folder, self.run_id = folder, run_id
        self.children, self.logs, self.markers = [], [], []
        self.listeners = []

    def spawn(self, role, index, command, env, **options):
        log = (self.folder/f"{self.run_id}.{role}-{index}.log").open("x", encoding="utf-8")
        self.logs.append(log)
        child = subprocess.Popen(command, cwd=ROOT, env=env, stdout=log, stderr=log,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0, **options)
        self.children.append({"role": role, "index": index, "process": child})
        return child

    def pids(self, role):
        return [item["process"].pid for item in self.children if item["role"] == role]

    def exits(self, role):
        return {str(item["process"].pid): item["process"].poll()
                for item in self.children if item["role"] == role}

    def assert_running(self):
        if any(item["process"].poll() is not None for item in self.children):
            raise RuntimeError("owned_load_process_exited")

    async def start_api(self, env, count, *, app="messenger_platform_api.main:app", timeout=20,
                        routing="shared-socket"):
        if not 1 <= count <= 4 or self.listeners or routing not in ("shared-socket", "round-robin"):
            raise ValueError("owned_api_start_invalid")
        try:
            option = socket.SO_EXCLUSIVEADDRUSE if os.name == "nt" else socket.SO_REUSEADDR
            for _ in range(count if routing == "round-robin" else 1):
                listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.listeners.append(listener)
                listener.setsockopt(socket.SOL_SOCKET, option, 1)
                listener.bind(("127.0.0.1", 0))
                listener.listen(2048)
            for index in range(count):
                listener = self.listeners[index if routing == "round-robin" else 0]
                child_env = child_environment(env)
                marker = self.folder/f"{self.run_id}.api-{index}.ready"
                self.markers.append(marker)
                child = self.spawn("api", index, direct_command(child_env, "scripts.load_api_child"), child_env,
                    stdin=subprocess.PIPE, **({"pass_fds": (listener.fileno(),)} if os.name != "nt" else {}))
                payload = {"ready_path": str(marker), "app": app}
                if os.name == "nt":
                    payload["socket_share"] = base64.b64encode(listener.share(child.pid)).decode("ascii")
                else:
                    payload["socket_fd"] = listener.fileno()
                child.stdin.write(json.dumps(payload).encode()+b"\n")
                child.stdin.close()
            deadline = time.monotonic()+timeout
            while True:
                self.assert_running()
                if all(marker.exists() for marker in self.markers):
                    return [f"http://127.0.0.1:{listener.getsockname()[1]}" for listener in self.listeners]
                if time.monotonic() >= deadline:
                    raise TimeoutError("owned_api_start_timeout")
                await asyncio.sleep(0.05)
        except BaseException:
            await self.close()
            raise

    def start_jobs(self, env, count):
        for index in range(count):
            child_env = jobs_environment(env, self.run_id, index, count)
            self.spawn("jobs", index, jobs_command(child_env), child_env)

    async def close(self):
        # Each stop signals before its first await, then waits/reaps. A failure
        # on one child cannot prevent attempts to stop the remaining children.
        # Parent listeners close after all attempts; never stop existing PIDs.
        results = await asyncio.gather(*(stop_worker(item["process"]) for item in self.children),
                                      return_exceptions=True)
        for listener in self.listeners:
            listener.close()
        self.listeners.clear()
        for marker in self.markers:
            marker.unlink(missing_ok=True)
        for log in self.logs:
            log.close()
        if any(isinstance(result, BaseException) for result in results):
            raise RuntimeError("owned_process_shutdown_incomplete")


def process_group_resources(probe, pids):
    if not pids:
        return None
    readings = {str(pid): probe.process(pid) for pid in pids}
    missing = [int(pid) for pid, reading in readings.items() if reading is None]
    result = {"pids": list(pids), "missing_pids": missing, "by_pid": readings}
    for source, target in (("rss_bytes", "rss_bytes"), ("cpu_seconds", "cpu_seconds"),
            ("peak_rss_bytes", "sum_process_lifetime_peak_rss_bytes")):
        values = [reading.get(source) if reading else None for reading in readings.values()]
        # Process lifetime peaks need not occur together. Their sum is an upper
        # bound, not the peak of the role's simultaneously sampled RSS.
        result[target] = sum(values) if all(value is not None for value in values) else None
    return result


def note_group_resource_availability(report, role, initial, samples):
    if initial is None or not samples:
        report["unmeasured"].append(f"{role} process RSS/CPU (no process probe; existing API requires --api-pid)")
    elif any(row is None or row.get("missing_pids") or row["cpu_seconds"] is None
             for row in [initial, *samples]):
        report["unmeasured"].append(f"{role} process RSS/CPU for some intervals (missing/unreadable PID or CPU probe; aggregate is null)")


def note_final_measurement(report, owned_api):
    report["final_measurement"] = "owned jobs stopped and reaped; client request coroutines settled; sink handlers settled; "
    if owned_api:
        report["final_measurement"] += "owned API children also stopped and reaped; no surviving owned API handlers"
    else:
        report["final_measurement"] += (
            "existing API left running; server-side completion after client timeout/transport error is unknown; "
            "final counters may still change")
        report["unmeasured"].append(
            "Existing API server-side completion after client timeout/transport error; "
            "client completion does not prove server handlers have finished")


class WindowsResources:
    """No process command lines, usernames, hostnames or environment are read."""
    def __init__(self):
        self.previous_cpu = None

    def host(self):
        result = {"os": platform.platform(), "architecture": platform.machine(),
            "python": platform.python_version(), "logical_cpus": os.cpu_count()}
        if os.name == "nt":
            class Memory(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (name, ctypes.c_ulonglong) for name in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
            memory = Memory()
            memory.length = ctypes.sizeof(memory)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
                result.update(ram_total_bytes=memory.total, ram_available_bytes=memory.available)
        return result

    def process(self, pid):
        if os.name != "nt" or not pid:
            return None
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in ("peak_rss", "rss", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x1000 | 0x0010, False, pid)
        if not handle:
            return None
        try:
            counters = Counters()
            counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            if not psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)]*4
            ok = kernel.GetProcessTimes(handle, *[ctypes.byref(item) for item in times])
            cpu = sum((item.dwHighDateTime << 32) + item.dwLowDateTime for item in times[2:]) / 1e7 if ok else None
            return {"rss_bytes": counters.rss, "peak_rss_bytes": counters.peak_rss, "cpu_seconds": cpu}
        finally:
            kernel.CloseHandle(handle)


class HMACSink:
    def __init__(self):
        self.accounts, self.events, self.requests = {}, {}, 0
        self.invalid, self.duplicates = 0, 0
        self.server = None
        self.connections = set()

    async def start(self):
        self.server = await asyncio.start_server(self.receive, "127.0.0.1", 0, limit=16384)
        return self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.server.close()
        await self.server.wait_closed()
        if self.connections:
            await asyncio.wait_for(asyncio.gather(*self.connections, return_exceptions=True), 6)

    async def receive(self, reader, writer):
        task = asyncio.current_task()
        self.connections.add(task)
        status = 400
        try:
            async with asyncio.timeout(5):
                raw_headers = await reader.readuntil(b"\r\n\r\n")
                lines = raw_headers.decode("ascii").split("\r\n")
                method, target, version = lines[0].split(" ")
                headers = {}
                for line in lines[1:]:
                    if line:
                        name, value = line.split(":", 1)
                        name = name.lower()
                        if name in headers:
                            raise ValueError("duplicate_header")
                        headers[name] = value.strip()
                account = self.accounts.get(target)
                length = int(headers.get("content-length", "-1"))
                if (method != "POST" or version != "HTTP/1.1" or not account or not 0 <= length <= 65536
                        or "transfer-encoding" in headers):
                    raise ValueError("invalid_sink_request")
                raw = await reader.readexactly(length)
                received = utcnow()
                timestamp = headers.get("x-mp-timestamp", "")
                if not timestamp.isascii() or not timestamp.isdecimal() or len(timestamp) > 12:
                    raise ValueError("invalid_timestamp")
                if abs(time.time()-int(timestamp)) > 300:
                    raise ValueError("expired_timestamp")
                expected = sign_webhook(account["secret"], int(timestamp), raw)
                if not hmac.compare_digest(expected, headers.get("x-mp-signature", "")):
                    raise ValueError("invalid_signature")
                body = json.loads(raw)
                event_id = str(UUID(body["event_id"]))
                if (body.get("synthetic") is not True or body["account_id"] != account["id"]
                        or body["workspace_id"] != account["tenant_id"]
                        or headers.get("x-mp-event-id") != event_id):
                    raise ValueError("invalid_event_scope")
                self.requests += 1
                if event_id in self.events:
                    self.duplicates += 1
                else:
                    self.events[event_id] = received
                status = 204
        except (ValueError, KeyError, UnicodeError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            self.invalid += 1
        finally:
            try:
                writer.write(f"HTTP/1.1 {status} Result\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
                await writer.drain()
            except (ConnectionError, OSError):
                pass
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
            self.connections.discard(task)


async def create_fixtures(engine, config, env, run_id, sink, port, checkpoint):
    fixtures, rows = [], {table: [] for table in (m.users, m.workspaces, m.memberships,
        m.accounts, bm.subscriptions, bm.periods, m.quotas, bm.account_allocations,
        bm.seat_allocations, m.api_keys, m.webhook_endpoints, m.worker_assignments)}
    groups = fixture_worker_groups(run_id, config["tenants"], config["jobs_workers"])
    for number in range(config["tenants"]):
        tenant, user, key, membership, subscription, period = (uuid4() for _ in range(6))
        now = utcnow()
        account_ids = [uuid4() for _ in range(config["accounts_per_tenant"])]
        token, verifier = create_api_key(tenant, key)
        fixtures.append({"tenant": tenant, "user": user, "token": token, "accounts": account_ids})
        rows[m.users].append(dict(id=user, email=f"load-{run_id}-{number}@example.invalid"))
        rows[m.workspaces].append(dict(id=tenant, created_by_user_id=user, name=f"load-{run_id}-{number}", region="local"))
        rows[m.memberships].append(dict(id=membership, tenant_id=tenant, user_id=user, role="owner", all_accounts=True))
        # Capacity credentials are explicitly owned fixtures with finite caps.
        # The legacy label and absent currency/payment do not claim a paid plan.
        rows[bm.subscriptions].append(dict(id=subscription, tenant_id=tenant,
            plan_version_id=bm.LEGACY_PLAN_ID, current_period_id=period,
            billing_mode="legacy_synthetic", state="active", account_slot_limit=1000,
            operator_seat_limit=1000, storage_bytes_limit=10*1024*1024, synthetic=True, created_at=now))
        rows[bm.periods].append(dict(id=period, tenant_id=tenant, subscription_id=subscription,
            kind="legacy_synthetic", begins_at=now, ends_at=now+timedelta(days=30),
            send_limit=config["scheduled_attempts"]+100, reserved=0, committed=0,
            synthetic=True, created_at=now))
        rows[m.quotas].append(dict(tenant_id=tenant, current_billing_period_id=period,
            send_limit=config["scheduled_attempts"]+100))
        rows[bm.seat_allocations].append(dict(id=uuid4(), tenant_id=tenant,
            membership_id=membership, state="allocated", allocated_at=now, synthetic=True, created_at=now))
        rows[m.worker_assignments].append(dict(tenant_id=tenant, worker_group=groups[number]))
        rows[m.api_keys].append(dict(id=key, tenant_id=tenant, created_by_user_id=user, prefix=key.hex[:12],
            verifier=verifier, account_ids=account_ids, actions=["messages:send", "messages:read", "accounts:read"],
            label="Synthetic capacity fixture", expires_at=utcnow()+timedelta(hours=2)))
        for account_id in account_ids:
            path = "/sink/"+str(account_id)
            secret = secrets.token_urlsafe(32)
            sink.accounts[path] = {"id": str(account_id), "tenant_id": str(tenant), "secret": secret}
            rows[m.accounts].append(dict(id=account_id, tenant_id=tenant, name="Synthetic capacity account",
                connector_type="simulator", status="connected"))
            rows[bm.account_allocations].append(dict(id=uuid4(), tenant_id=tenant,
                account_id=account_id, state="allocated", allocated_at=now, synthetic=True, created_at=now))
            rows[m.webhook_endpoints].append(dict(id=uuid4(), tenant_id=tenant, account_id=account_id,
                url=f"http://127.0.0.1:{port}{path}", secret_ciphertext=encrypt_secret(secret, env["APP_ENCRYPTION_KEY"]),
                transport_mode="development_loopback", verification_state="development_exempt"))
    # IDs only, encrypted before committing any fixture. No plaintext API/HMAC keys.
    checkpoint.write_bytes(Fernet(env["APP_ENCRYPTION_KEY"].encode()).encrypt(json.dumps({
        "run_id": run_id, "tenants": [str(f["tenant"]) for f in fixtures],
        "users": [str(f["user"]) for f in fixtures]}).encode()))
    async with engine.begin() as connection:
        for table, items in rows.items():
            await connection.execute(insert(table), items)
    return fixtures


async def snapshot(engine, tenant_ids):
    async with engine.connect() as connection:
        # One observation must not mix independently committed message/usage
        # states from successive statements while workers are active.
        connection = await connection.execution_options(isolation_level="REPEATABLE READ")
        result = {}
        for name, table, state in (("messages", m.messages, m.messages.c.status),
                ("outbox", m.outbox, m.outbox.c.state), ("deliveries", m.deliveries, m.deliveries.c.state),
                ("usage", m.usage, m.usage.c.state)):
            result[name] = dict((await connection.execute(select(state, func.count()).where(
                table.c.tenant_id.in_(tenant_ids)).group_by(state))).all())
        quota = (await connection.execute(select(func.coalesce(func.sum(m.quotas.c.reserved), 0),
            func.coalesce(func.sum(m.quotas.c.committed), 0)).where(m.quotas.c.tenant_id.in_(tenant_ids)))).one()
        result["quota"] = {"reserved": int(quota[0]), "committed": int(quota[1])}
        period_usage = (await connection.execute(select(func.coalesce(func.sum(bm.periods.c.reserved), 0),
            func.coalesce(func.sum(bm.periods.c.committed), 0)).where(bm.periods.c.tenant_id.in_(tenant_ids)))).one()
        # PostgreSQL SUM(BIGINT) returns NUMERIC/Decimal. Counters remain exact
        # JSON integers so checkpoint and final reports need no lossy fallback.
        result["billing_period"] = {"reserved": int(period_usage[0]), "committed": int(period_usage[1])}
        oldest = await connection.scalar(select(func.min(m.outbox.c.created_at)).where(
            m.outbox.c.tenant_id.in_(tenant_ids), m.outbox.c.state.in_(["pending", "dispatching"])))
        result["oldest_send_seconds"] = max(0, (utcnow()-oldest).total_seconds()) if oldest else 0
        result["pending_sends"] = sum(result["outbox"].get(state, 0) for state in ("pending", "dispatching"))
        result["pending_webhooks"] = sum(result["deliveries"].get(state, 0) for state in ("pending", "delivering"))
        return result


async def send_phase(client, accounts, run_id, phase, rate, duration, inflight, offset):
    clients = list(client) if isinstance(client, (list, tuple)) else [client]
    if not clients:
        raise ValueError("api_target_required")
    started = time.perf_counter()
    semaphore, tasks = asyncio.Semaphore(inflight), set()
    statuses, accepted, latency, lag = Counter(), [], [], []
    accepted_latency, errors, error_types, issued_times = [], Counter(), Counter(), []
    targets = [dict(issued=0, accepted=0, statuses=Counter(), errors=Counter(), error_types=Counter(), latency=[])
               for _ in clients]
    active, maximum_active = 0, 0
    planned = rate*duration

    async def send(index, due, account):
        nonlocal active, maximum_active
        issued = time.perf_counter()
        issued_times.append(issued)
        active += 1
        maximum_active = max(maximum_active, active)
        lag.append((issued-due)*1000)
        target_index = index % len(clients)
        target = targets[target_index]
        target["issued"] += 1
        try:
            response = await clients[target_index].post("/v1/messages", headers={"Authorization": "Bearer "+account["token"],
                "Idempotency-Key": f"load-{run_id}-{index}"}, json={"account_id": str(account["id"]),
                "destination": {"chat_id": "synthetic-capacity-chat"},
                "content": {"type": "text", "text": "Synthetic local capacity payload"},
                "client_reference": "capacity-"+phase})
            elapsed = (time.perf_counter()-issued)*1000
            statuses[str(response.status_code)] += 1
            target["statuses"][str(response.status_code)] += 1
            if response.status_code == 202:
                accepted.append(str(UUID(response.json()["message_id"])))
                accepted_latency.append(elapsed)
                target["accepted"] += 1
                target["latency"].append(elapsed)
            else:
                errors["http_"+str(response.status_code)] += 1
                target["errors"]["http_"+str(response.status_code)] += 1
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            errors["transport_or_invalid_response"] += 1
            target["errors"]["transport_or_invalid_response"] += 1
            category = "transport" if isinstance(exc, httpx.HTTPError) else "invalid_response"
            code = category+"."+type(exc).__name__
            error_types[code] += 1
            target["error_types"][code] += 1
        except Exception as exc:
            errors["harness_send_error"] += 1
            target["errors"]["harness_send_error"] += 1
            code = "harness."+type(exc).__name__
            error_types[code] += 1
            target["error_types"][code] += 1
        finally:
            latency.append((time.perf_counter()-issued)*1000)
            active -= 1
            semaphore.release()

    try:
        for local_index in range(planned):
            due = started+local_index/rate
            await asyncio.sleep(max(0, due-time.perf_counter()))
            # Backpressure delays the original schedule; it never discards an attempt.
            await semaphore.acquire()
            index = offset+local_index
            task = asyncio.create_task(send(index, due, accounts[index % len(accounts)]))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        if tasks:
            await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    dispatch_elapsed = max(issued_times, default=started)-started+(1/rate if planned else 0)
    elapsed = time.perf_counter()-started
    return {"phase": phase, "target_rate": rate, "scheduled_seconds": duration,
        "scheduled_attempts": planned, "issued_attempts": len(latency), "http_statuses": dict(statuses),
        "errors": dict(errors), "error_types": dict(error_types), "accepted": len(accepted), "inflight_peak": maximum_active,
        "api_targets": [dict(target_index=index, issued_attempts=target["issued"], accepted=target["accepted"],
            http_statuses=dict(target["statuses"]), errors=dict(target["errors"]), error_types=dict(target["error_types"]),
            api_acceptance_latency_ms=quantiles(target["latency"])) for index, target in enumerate(targets)],
        "issue_elapsed_seconds": round(dispatch_elapsed, 3), "completion_elapsed_seconds": round(elapsed, 3),
        "achieved_issue_rate": round(planned/max(duration, dispatch_elapsed, 0.001), 3),
        "achieved_acceptance_rate": round(len(accepted)/max(duration, elapsed, 0.001), 3),
        "all_request_latency_ms": quantiles(latency), "api_acceptance_latency_ms": quantiles(accepted_latency),
        "schedule_lag_ms": quantiles(lag)}, accepted


async def revoke_fixtures(engine, tenants):
    if not tenants:
        return
    async with engine.begin() as connection:
        await connection.execute(update(m.worker_assignments).where(m.worker_assignments.c.tenant_id.in_(tenants)).values(enabled=False))
        await connection.execute(update(m.api_keys).where(m.api_keys.c.tenant_id.in_(tenants)).values(revoked_at=utcnow()))


async def remove_fixtures(engine, tenants, users):
    if not tenants:
        return
    if any(not isinstance(identifier, UUID) for identifier in (*tenants, *users)):
        raise ValueError("fixture_cleanup_requires_exact_UUIDs")
    async with engine.begin() as connection:
        # Reflect current FK order, including migrations added after this harness.
        # Every mutation is limited to IDs allocated by this invocation/checkpoint.
        metadata = MetaData()
        await connection.run_sync(lambda sync: metadata.reflect(bind=sync, schema="public"))
        # Reflection loses use_alter on deferred subscription and media cycles.
        # They are ignored only for sort order; PostgreSQL validates the final
        # exact empty tree before immutable guards are restored in this transaction.
        deferred_cycles = {
            "public.billing_subscriptions": {"fk_billing_subscription_current_period", "fk_billing_subscription_current_intent"},
            "public.media_storage_admissions": {"fk_media_admission_upload"},
        }
        for table_name, names in deferred_cycles.items():
            if table_name in metadata.tables:
                for constraint in metadata.tables[table_name].foreign_key_constraints:
                    if constraint.name in names:
                        constraint.use_alter = True
        subscription = metadata.tables["public.billing_subscriptions"]
        await connection.execute(update(subscription).where(subscription.c.tenant_id.in_(tenants))
            .values(current_intent_id=None))
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        await connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))
        guards = [(table, trigger) for table, trigger in {bm.changes: "billing_change_immutable",
            **pm.IMMUTABLE_TENANT_TABLES, **rm.IMMUTABLE_TENANT_TABLES}.items()
            if "public." + table.name in metadata.tables]
        guards += [(table, trigger) for table, triggers in ic.GUARDED_TENANT_TABLES.items()
            if "public." + table.name in metadata.tables for trigger in triggers]
        guards += [(table, trigger) for table, triggers in rt.GUARDED_TENANT_TABLES.items()
            if "public." + table.name in metadata.tables for trigger in triggers]
        guards += [(table, trigger) for table, triggers in storage.GUARDED_TENANT_TABLES.items()
            if "public." + table.name in metadata.tables for trigger in triggers]
        installed = set((await connection.execute(text("""SELECT c.relname,t.tgname FROM pg_trigger t
            JOIN pg_class c ON c.oid=t.tgrelid WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal"""))).all())
        guards = list(dict.fromkeys((table, trigger) for table, trigger in guards if (table.name, trigger) in installed))
        for table, trigger in guards:
            await connection.execute(text(f'ALTER TABLE "{table.name}" DISABLE TRIGGER "{trigger}"'))
        for table in reversed(metadata.sorted_tables):
            if "tenant_id" in table.c:
                await connection.execute(delete(table).where(table.c.tenant_id.in_(tenants)))
            elif table.name == "workspaces":
                await connection.execute(delete(table).where(table.c.id.in_(tenants)))
            elif table.name == "users":
                await connection.execute(delete(table).where(table.c.id.in_(users)))
        await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        for table, trigger in guards:
            await connection.execute(text(f'ALTER TABLE "{table.name}" ENABLE TRIGGER "{trigger}"'))


async def stop_worker(worker):
    if worker:
        if worker.poll() is None:
            worker.terminate()
        try:
            await asyncio.to_thread(worker.wait, timeout=10)
        except subprocess.TimeoutExpired:
            worker.kill()
            await asyncio.to_thread(worker.wait, timeout=5)


async def run(config, args):
    env = guarded_environment()
    run_id = uuid4().hex
    folder = ROOT/"work"/"load"
    folder.mkdir(parents=True, exist_ok=True)
    report_path, checkpoint = folder/(run_id+".json"), folder/(run_id+".fixtures.fernet")
    engine = make_engine(env["DATABASE_ADMIN_URL"], pool_size=2, max_overflow=0)
    sink, probe, owned = HMACSink(), WindowsResources(), OwnedProcesses(folder, run_id)
    fixtures, samples, accepted, monitor = [], [], [], None
    api_pids = [args.api_pid] if args.api_pid else []
    report = {"run_id": run_id, "started_at": utcnow().isoformat(), "status": "starting", "plan": config,
        "source_revision": source_revision(),
        "host": probe.host(), "synthetic_only": True, "real_browser_sessions": 0,
        "duration_clock": {"name": "perf_counter", "implementation": time.get_clock_info("perf_counter").implementation,
                           "resolution_seconds": time.get_clock_info("perf_counter").resolution},
        "wall_clock_reference": "UTC application datetime / same-host PostgreSQL; no cross-host clock guarantee",
        "shared_local_contention": "PostgreSQL, console, other app processes and background jobs may compete; not isolated hardware.",
        "harness_api": {"owned_process_count": config["api_workers"], "identity_database_credentials": False,
            "mode": ("owned dedicated loopback listeners with client round-robin" if config["api_routing"] == "round-robin"
                else "owned shared loopback socket") if config["api_workers"] else "existing API",
            "distribution": "request-index round-robin; one PID per target" if config["api_routing"] == "round-robin"
                else "single target; shared-socket request distribution across PIDs is not measured"},
        "harness_jobs": {"own_subprocess": True, "process_count": config["jobs_workers"], "concurrency_per_process": 32,
                         "scheduling": "completion-driven fair tenant queue",
                         "idle_initial_seconds": 0.25, "idle_max_seconds": 1,
                         "unique_assignment_groups": True, "inherited_tenant_ids_cleared": True, "warmup_seconds": 2,
                         "tenant_shard_counts": dict(Counter(fixture_worker_groups(run_id, config["tenants"], config["jobs_workers"])))},
        "versions": {name: importlib.metadata.version(name) for name in ("fastapi", "sqlalchemy", "asyncpg", "httpx", "httpcore")},
        "unmeasured": ["browser CPU/RSS/profile disk/reconnect", "real connector throughput", "storage/egress price", "soak/fault/restart recovery"],
        "phases": [], "cleanup": "pending"}
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Capacity run {run_id}; metrics: {report_path}", flush=True)
    try:
        api_urls = [config["api_url"]]
        if config["api_workers"]:
            api_urls = await owned.start_api(env, config["api_workers"], routing=config["api_routing"])
            api_pids = owned.pids("api")
            report["source_revision"]["scope"] = "owned API/jobs imported from this checkout; no reload during run"
        if config["api_routing"] == "round-robin":
            report["unmeasured"].append("External production load balancer: harness routes directly to owned API listeners")
        per_target_pool = max(1, math.ceil(config["inflight"]/len(api_urls)))
        report["harness_api"].update(process_pids=api_pids, effective_urls=api_urls,
            http_pool_connections_per_target=per_target_pool,
            targets=[dict(target_index=index, url=url,
                process_pids=[api_pids[index]] if config["api_routing"] == "round-robin" else api_pids)
                for index, url in enumerate(api_urls)],
            direct_interpreter_not_venv_redirector=bool(config["api_workers"]))
        async with AsyncExitStack() as client_stack:
            clients = [await client_stack.enter_async_context(httpx.AsyncClient(base_url=url,
                timeout=httpx.Timeout(15), trust_env=False, follow_redirects=False,
                limits=httpx.Limits(max_connections=per_target_pool, max_keepalive_connections=per_target_pool)))
                for url in api_urls]
            for client in clients:
                health = await client.get("/health/ready")
                if health.status_code != 200 or health.json().get("mode") != "simulator":
                    raise RuntimeError("running_simulator_api_required")
            async with engine.connect() as connection:
                report["postgres_version"] = await connection.scalar(text("SHOW server_version"))
                report["schema_revision"] = await connection.scalar(text("SELECT version_num FROM alembic_version"))
            port = await sink.start()
            fixtures = await create_fixtures(engine, config, env, run_id, sink, port, checkpoint)
            tenants = [item["tenant"] for item in fixtures]
            accounts = [dict(id=account, token=item["token"]) for item in fixtures for account in item["accounts"]]
            owned.start_jobs(env, config["jobs_workers"])
            await asyncio.sleep(2)
            owned.assert_running()
            report["harness_jobs"]["process_pids"] = owned.pids("jobs")
            report["harness_jobs"]["direct_interpreter_not_venv_redirector"] = True
            report["resources_initial"] = {"jobs": process_group_resources(probe, owned.pids("jobs")),
                                           "api": process_group_resources(probe, api_pids),
                                           "harness": probe.process(os.getpid())}
            started = time.perf_counter()

            async def observe():
                while True:
                    owned.assert_running()
                    sample = await snapshot(engine, tenants)
                    sample.update(at_seconds=round(time.perf_counter()-started, 3),
                                  jobs=process_group_resources(probe, owned.pids("jobs")),
                                  api=process_group_resources(probe, api_pids), harness=probe.process(os.getpid()))
                    samples.append(sample)
                    await asyncio.sleep(0.5)

            monitor = asyncio.create_task(observe())
            offset = 0
            for phase in ("baseline", "burst"):
                seconds = config[f"{phase}_seconds"]
                if seconds:
                    phase_task = asyncio.create_task(send_phase(clients, accounts, run_id, phase,
                        config[f"{phase}_rate"], seconds, config["inflight"], offset))
                    try:
                        done, _ = await asyncio.wait((phase_task, monitor), return_when=asyncio.FIRST_COMPLETED)
                        if monitor in done:
                            await monitor  # Fail promptly if an owned child exits.
                        result, ids = await phase_task
                    finally:
                        if not phase_task.done():
                            phase_task.cancel()
                        await asyncio.gather(phase_task, return_exceptions=True)
                    report["phases"].append(result)
                    accepted.extend(ids)
                    offset += result["scheduled_attempts"]
                    report["status"] = "load_in_progress"
                    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
                    print(f"{phase}: accepted {result['accepted']}/{result['scheduled_attempts']}; rate {result['achieved_acceptance_rate']}/s", flush=True)
            drain_start = time.perf_counter()
            report["status"] = "draining"
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            while True:
                owned.assert_running()
                final = await snapshot(engine, tenants)
                if final["pending_sends"] == 0 and final["pending_webhooks"] == 0:
                    report["drained"] = True
                    break
                if time.perf_counter()-drain_start >= config["drain_timeout"]:
                    report["drained"] = False
                    break
                await asyncio.sleep(0.5)
            report["drain_seconds"] = round(time.perf_counter()-drain_start, 3)
            report["drain_end_observation"] = final
            report["jobs_exit_codes_before_cleanup"] = owned.exits("jobs")
            report["api_exit_codes_before_cleanup"] = owned.exits("api")
            # Sample all live PIDs before shutdown; expected shutdown must not
            # turn a successful probe into a missing-PID observation.
            monitor.cancel()
            observed = await asyncio.gather(monitor, return_exceptions=True)
            if isinstance(observed[0], Exception):
                raise RuntimeError("load_monitor_failed")
            monitor = None
            samples.append({**final, "at_seconds": round(time.perf_counter()-started, 3),
                "jobs": process_group_resources(probe, owned.pids("jobs")),
                "api": process_group_resources(probe, api_pids), "harness": probe.process(os.getpid())})
            # Stop all harness-owned processes before final reconciliation.
            # Otherwise a timed-out drain could keep changing events between
            # final counters and exact ID queries. A killed in-flight claim
            # remains visible as unfinished; it is never reported as drained.
            await owned.close()
            if sink.connections:
                await asyncio.wait_for(asyncio.gather(*sink.connections, return_exceptions=True), 6)
            final = await snapshot(engine, tenants)
            report["final"] = final
            note_final_measurement(report, bool(config["api_workers"]))
            async with engine.connect() as connection:
                stored_ids = set(str(value) for value in (await connection.execute(select(m.messages.c.id).where(m.messages.c.tenant_id.in_(tenants)))).scalars())
                events = (await connection.execute(select(m.events.c.id, m.events.c.created_at).where(m.events.c.tenant_id.in_(tenants)))).all()
                account_count = await connection.scalar(select(func.count()).select_from(m.accounts).where(m.accounts.c.tenant_id.in_(tenants)))
            event_ids = {str(row.id) for row in events}
            dispatch = [(sink.events[str(row.id)]-row.created_at).total_seconds()*1000 for row in events if str(row.id) in sink.events]
            report["webhook_dispatch_upper_bound_ms"] = quantiles(dispatch)
            report["webhook_latency_definition"] = "sink complete-body receipt minus event_log.created_at (transaction-start timestamp before commit): conservative upper bound for commit-to-dispatch-start on same-host clocks; not an exact commit timestamp or exact worker send-start timer."
            report["counts"] = {"logical_accounts": account_count, "http_accepted": len(accepted), "stored_messages": len(stored_ids),
                "duplicate_accepted_ids": len(accepted)-len(set(accepted)), "lost_accepted": len(set(accepted)-stored_ids),
                "unacknowledged_persisted": len(stored_ids-set(accepted)), "stored_events": len(events),
                "signed_webhook_requests": sink.requests, "unique_webhook_events": len(sink.events),
                "missing_webhook_events": len(event_ids-set(sink.events)), "unexpected_webhook_events": len(set(sink.events)-event_ids),
                "webhook_duplicates": sink.duplicates, "invalid_hmac_or_scope": sink.invalid}
            report["checks"] = {"no_lost_accepted": report["counts"]["lost_accepted"] == 0,
                "fixture_account_count": account_count == config["logical_accounts"],
                "unique_accepted_ids": len(accepted) == len(set(accepted)),
                "all_attempts_accepted": len(accepted) == config["scheduled_attempts"],
                "no_unacknowledged_persisted": stored_ids == set(accepted),
                "no_invalid_webhooks": sink.invalid == 0,
                "all_attempts_accounted": sum(p["issued_attempts"] for p in report["phases"]) == config["scheduled_attempts"],
                "no_api_errors": all(not p["errors"] for p in report["phases"]),
                "all_stored_provider_accepted": final["messages"].get("provider_accepted", 0) == len(stored_ids),
                "one_usage_per_stored": sum(final["usage"].values()) == len(stored_ids),
                "all_usage_committed": final["usage"].get("committed", 0) == len(stored_ids),
                "quota_matches_committed": final["quota"]["committed"] == final["usage"].get("committed", 0),
                "no_reservations_after_drain": final["quota"]["reserved"] == 0,
                "billing_period_matches_quota": final["billing_period"] == final["quota"],
                "no_period_reservations_after_drain": final["billing_period"]["reserved"] == 0,
                "all_events_received": event_ids == set(sink.events) and len(events) == len(stored_ids),
                "all_deliveries_acknowledged": final["deliveries"].get("delivered", 0) == len(events),
                "api_p95_under_500ms": all(p["api_acceptance_latency_ms"]["p95"] is not None and p["api_acceptance_latency_ms"]["p95"] < 500 for p in report["phases"]),
                "webhook_upper_bound_p95_under_2000ms": bool(dispatch) and quantiles(dispatch)["p95"] < 2000,
                "target_rate_achieved_within_5pct": all(min(p["achieved_issue_rate"], p["achieved_acceptance_rate"]) >= 0.95*p["target_rate"] for p in report["phases"])}
            report["status"] = "passed_measured_checks" if report["drained"] and all(report["checks"].values()) else "failed_measured_checks"
    except BaseException as exc:
        report["status"] = "interrupted" if isinstance(exc, (KeyboardInterrupt, asyncio.CancelledError)) else "harness_error"
        report["error_type"] = type(exc).__name__  # Never persist raw exception/URL/SQL parameters.
    finally:
        if monitor:
            monitor.cancel()
            result = await asyncio.gather(monitor, return_exceptions=True)
            if result and isinstance(result[0], Exception):
                report["monitor_error_type"] = type(result[0]).__name__
                report["status"] = "harness_error"
        report["queue_peaks"] = {name: max((sample[name] for sample in samples), default=None)
            for name in ("pending_sends", "pending_webhooks", "oldest_send_seconds")}
        report["samples"] = samples
        for role in ("api", "jobs"):
            note_group_resource_availability(report, role, report.get("resources_initial", {}).get(role),
                [sample.get(role) for sample in samples])
        report["resource_summary"] = {}
        for process in ("jobs", "api", "harness"):
            readings = [sample[process] for sample in samples if sample.get(process)]
            initial = report.get("resources_initial", {}).get(process)
            report["resource_summary"][process] = {"peak_rss_bytes": max((row["rss_bytes"] for row in readings
                if row["rss_bytes"] is not None), default=None),
                "cpu_seconds_delta": (max(row["cpu_seconds"] for row in readings)-initial["cpu_seconds"])
                if readings and initial and initial["cpu_seconds"] is not None and all(row["cpu_seconds"] is not None for row in readings) else None}
        # Even error paths must stop every owned child before any fixture delete.
        # Leave the encrypted checkpoint if a child cannot be reaped.
        processes_stopped = False
        try:
            await owned.close()
            processes_stopped = True
        except Exception as exc:
            report["shutdown_error_type"] = type(exc).__name__
            report["status"] = "harness_error"
        report["owned_process_exit_codes"] = {role: owned.exits(role) for role in ("api", "jobs")}
        try:
            if not fixtures:
                try:
                    if checkpoint.exists():
                        recorded = json.loads(Fernet(env["APP_ENCRYPTION_KEY"].encode()).decrypt(checkpoint.read_bytes()))
                        fixtures = [dict(tenant=UUID(tenant), user=UUID(user)) for tenant, user in zip(recorded["tenants"], recorded["users"], strict=True)]
                except Exception as exc:
                    # A partial write or unreadable checkpoint is not evidence
                    # of fixture ownership. Retain it and skip every DB mutation,
                    # while still closing the sink/engine and saving the report.
                    report["checkpoint_decode_error_type"] = type(exc).__name__
                    raise
            tenants, users = [item["tenant"] for item in fixtures], [item["user"] for item in fixtures]
            await revoke_fixtures(engine, tenants)
            if not processes_stopped:
                raise RuntimeError("owned_process_shutdown_incomplete")
            await remove_fixtures(engine, tenants, users)
            checkpoint.unlink(missing_ok=True)
            report["cleanup"] = "own_fixture_ids_removed"
        except Exception as exc:
            report["cleanup"] = "incomplete_encrypted_fixture_checkpoint_retained"
            report["cleanup_error_type"] = type(exc).__name__
        if sink.server:
            try:
                await sink.close()
            except Exception as exc:
                report["sink_shutdown_error_type"] = type(exc).__name__
                report["status"] = "harness_error"
        await engine.dispose()
        report["finished_at"] = utcnow().isoformat()
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"{report['status']}; cleanup={report['cleanup']}; report={report_path}", flush=True)
    return 0 if report["status"] == "passed_measured_checks" and report["cleanup"] == "own_fixture_ids_removed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Actually create local synthetic fixtures and issue load")
    parser.add_argument("--profile", choices=("smoke", "target"), default="smoke")
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-pid", type=int)
    parser.add_argument("--api-workers", type=int, choices=range(5), default=0,
                        help="Own 1..4 API processes on an ephemeral loopback socket; 0 uses existing API")
    parser.add_argument("--api-routing", choices=("shared-socket", "round-robin"), default="shared-socket",
                        help="Shared listener or dedicated owned listeners with client round-robin; production load balancer is not measured")
    parser.add_argument("--jobs-workers", type=int, choices=range(1, 5), default=1,
                        help="Own 1..4 jobs processes with disjoint tenant assignment groups")
    parser.add_argument("--inflight", type=int, default=150)
    for name in ("tenants", "accounts-per-tenant", "baseline-rate", "baseline-seconds", "burst-rate", "burst-seconds", "drain-timeout"):
        parser.add_argument("--"+name, type=int)
    args = parser.parse_args()
    config = plan_from_args(args)
    if not args.run:
        print(json.dumps({"execution": "plan_only_add_--run", **config}, indent=2))
        return 0
    return asyncio.run(run(config, args))


if __name__ == "__main__":
    raise SystemExit(main())
