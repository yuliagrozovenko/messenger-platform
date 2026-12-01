"""Real local HTTP + PostgreSQL + jobs + HMAC webhook smoke; synthetic data only."""
import asyncio
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import statistics
import threading
import time
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
received = []


class Sink(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        received.append((dict(self.headers), raw))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


async def main():
    demos = [json.loads((ROOT / f"work/demo-{name}.json").read_text()) for name in ("alpha", "beta")]
    sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    thread = threading.Thread(target=sink.serve_forever, daemon=True)
    thread.start()
    accepted = []
    secrets = {}
    latency = []
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=15, trust_env=False) as client:
            for demo in demos:
                headers = {"Authorization": f"Bearer {demo['api_key']}"}
                response = await client.post("/v1/webhook-endpoints", headers=headers,
                    json={"account_id": demo["account_id"], "url": f"http://127.0.0.1:{sink.server_port}/sink"})
                response.raise_for_status()
                secrets[demo["account_id"]] = response.json()["secret"]
                payload = {"account_id": demo["account_id"], "destination": {"chat_id": "shared-provider-chat-id"},
                           "content": {"type": "text", "text": "Synthetic local smoke"}}
                idem = str(uuid4())
                mark = time.monotonic()
                r = await client.post("/v1/messages", headers={**headers, "Idempotency-Key": idem}, json=payload)
                latency.append((time.monotonic()-mark)*1000)
                assert r.status_code == 202, r.status_code
                message = r.json()
                accepted.append((demo, message))
                retry = await client.post("/v1/messages", headers={**headers, "Idempotency-Key": idem}, json=payload)
                assert retry.status_code == 202 and retry.json()["message_id"] == message["message_id"]
                payload["content"]["text"] = "Changed request"
                conflict = await client.post("/v1/messages", headers={**headers, "Idempotency-Key": idem}, json=payload)
                assert conflict.status_code == 409
            cross = await client.get(f"/v1/messages/{accepted[0][1]['message_id']}",
                                    headers={"Authorization": f"Bearer {demos[1]['api_key']}"})
            assert cross.status_code == 404
            deadline = time.monotonic()+20
            while time.monotonic()<deadline:
                states = []
                for demo, message in accepted:
                    r = await client.get(f"/v1/messages/{message['message_id']}",
                                         headers={"Authorization": f"Bearer {demo['api_key']}"})
                    r.raise_for_status()
                    states.append(r.json()["status"])
                if states == ["provider_accepted", "provider_accepted"] and len(received)>=2:
                    break
                await asyncio.sleep(.2)
            assert states == ["provider_accepted", "provider_accepted"], states
            ids = {message["message_id"] for _, message in accepted}
            verified = set()
            for headers, raw in received:
                event = json.loads(raw)
                if event["payload"]["message_id"] not in ids:
                    continue
                timestamp = headers["X-MP-Timestamp"]
                canonical = b"v1."+timestamp.encode()+b"."+raw
                expected = "v1="+hmac.new(secrets[event["account_id"]].encode(), canonical, hashlib.sha256).hexdigest()
                assert hmac.compare_digest(expected, headers["X-MP-Signature"])
                assert event["synthetic"] is True
                verified.add(event["payload"]["message_id"])
            assert verified == ids
        report = {"result":"passed", "mode":"real_local_http_postgresql_synthetic_connector",
                  "tenants":2,"sends":2,"signed_webhooks_verified":len(verified),
                  "cross_tenant_read":"404", "same_key_retry":"same_message", "changed_payload":"409",
                  "elapsed_seconds":round(time.monotonic()-started,3),
                  "acceptance_ms": [round(x,2) for x in latency], "median_acceptance_ms":round(statistics.median(latency),2),
                  "capacity_claim":False,"live_provider_test":False}
        (ROOT / "work/http-smoke.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps(report,indent=2))
    finally:
        sink.shutdown()
        sink.server_close()


if __name__ == "__main__":
    asyncio.run(main())
