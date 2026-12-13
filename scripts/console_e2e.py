"""Run the complete Windows browser suite on a dedicated, synthetic local installation."""
import argparse
from contextlib import ExitStack, contextmanager
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from uuid import UUID, uuid4

import httpx

import local

FEED = "http://127.0.0.1:8001"
CONSOLE = local.ROOT / "apps" / "console"


@contextmanager
def owned_process(command, **options):
    child = subprocess.Popen(command, creationflags=subprocess.CREATE_NO_WINDOW, **options)
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)


def ready(url, children):
    deadline = time.monotonic() + 45
    with httpx.Client(timeout=2, trust_env=False) as client:
        while time.monotonic() < deadline and all(child.poll() is None for child in children):
            try:
                if client.get(url).status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(0.25)
    raise SystemExit("Local services did not become ready. Check work/*.log")


@contextmanager
def feed_api():
    # Only the second API is restarted. The venv redirector must not own the server.
    executable, settings = local.local_python_runtime(local.environment())
    env = local.local_child_environment({**settings, "BILLING_FAKE_ENABLED": "0"}, "api")
    env.update(DATABASE_POOL_SIZE="3", DATABASE_MAX_OVERFLOW="0", IDENTITY_MAIL_TRANSPORT="local",
               ALLOW_SMTP_IDENTITY_EMAIL="0", ALLOW_PUBLIC_WEBHOOKS="0", MEDIA_UPLOADS_ENABLED="0")
    command = [executable, "-m", "uvicorn", "messenger_platform_api.main:app",
               "--host", "127.0.0.1", "--port", "8001", "--no-access-log"]
    with (local.WORK / "e2e-feed.log").open("a", encoding="utf-8") as log:
        with owned_process(command, cwd=local.ROOT, env=env, stdout=log, stderr=log) as child:
            ready(FEED + "/health/ready", [child])
            yield child


def run_browser(children):
    barrier = local.WORK / "realtime-browser-barriers" / str(uuid4())
    barrier.mkdir(parents=True)
    request, done = barrier / "request.json", barrier / "done.json"
    env = local.local_child_environment(os.environ, "console")
    # Playwright looks up system-wide Edge installations through these Windows paths.
    env.update({k: v for k, v in os.environ.items() if k.lower() in {"programfiles", "programfiles(x86)", "appdata"}})
    env["MP_REALTIME_BARRIER_DIR"] = str(barrier)
    command = [shutil.which("node"), "node_modules/@playwright/test/cli.js",
               "test", "--config", "playwright.e2e.config.ts"]
    with ExitStack() as processes:
        feed = processes.enter_context(ExitStack())
        api = feed.enter_context(feed_api())
        log = processes.enter_context((local.WORK / "console-e2e.log").open("w", encoding="utf-8"))
        browser = processes.enter_context(owned_process(command, cwd=CONSOLE, env=env, stdout=log, stderr=log))
        while browser.poll() is None:
            if any(child.poll() is not None for child in [api, *children]):
                raise SystemExit("A local service exited during browser tests")
            if request.exists() and not done.exists():
                try:
                    message = json.loads(request.read_text(encoding="utf-8"))
                except json.JSONDecodeError:  # Playwright may still be writing the request.
                    time.sleep(0.1)
                    continue
                nonce = str(UUID(message["nonce"]))
                if message != {"nonce": nonce, "action": "restart_api2"}:
                    raise SystemExit("Unexpected realtime controller request")
                feed.close()
                api = feed.enter_context(feed_api())
                done.write_text(json.dumps({"nonce": nonce, "ok": True}), encoding="utf-8")
            time.sleep(0.1)
        if browser.returncode:
            raise SystemExit("Browser tests failed. Inspect work/console-e2e.log locally")
        if not done.exists():
            raise SystemExit("The realtime restart was not exercised")
        print("Browser tests and realtime API restart passed. Results in work/console-e2e.log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fake-billing", action="store_true", required=True,
                        help="Enable synthetic billing and write test fixtures to this local demo database")
    parser.add_argument("--smoke", action="store_true", help="Also run the signed loopback webhook smoke test")
    args = parser.parse_args()
    if sys.platform != "win32" or not (CONSOLE / "node_modules/@playwright/test/cli.js").is_file():
        parser.error("Run scripts/dev.ps1 -SetupOnly on Windows first")
    for port in (5173, 8000, 8001):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            probe.bind(("127.0.0.1", port))
    with local.services(fake_billing=args.fake_billing, feed_target=FEED) as children:
        ready("http://127.0.0.1:8000/health/ready", children)
        ready("http://127.0.0.1:5173/", children)
        if args.smoke:
            local.run([sys.executable, "scripts/smoke.py"])
        run_browser(children)


if __name__ == "__main__":
    main()
