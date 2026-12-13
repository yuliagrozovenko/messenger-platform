"""Worker/store composition with scripted transport and inspector, not real PG or AV."""

import asyncio
import hashlib
import json
import threading
from uuid import UUID

import pytest

from messenger_platform_api.media_blob_crypto import MediaBlobBinding, MediaKeyRing, seal_blob
from messenger_platform_jobs import media_scan_worker as worker_module
from messenger_platform_jobs.media_inspection import InspectionResult, MediaInspector
from messenger_platform_jobs.media_scan_store import ScannerSqlStore
from test_media_scan_store import Connection, DATABASE, NOW, RPC, Scenario, encoded, uid


PAYLOAD = b"synthetic scanner composition"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()
TENANT, ACCOUNT, JOB, WORKER = uid(1), uid(2), uid(3), uid(4)
CONVERSATION, UPLOAD, BLOB = uid(7), uid(8), uid(9)


class ComposedScenario(Scenario):
    def __init__(self, ring, *, fail_claim_commit=False):
        super().__init__(None)
        self.ring = ring
        self.fail_claim_commit = fail_claim_commit
        self.events = []
        self.operations = []
        self.claim_request = None
        self.capture_reference = None

    async def connect(self, *, timeout):
        assert 0 < timeout <= 30
        connection = ComposedConnection(self)
        self.connections.append(connection)
        return connection

    def response(self, kind, parameters):
        if kind == "discover":
            tenant, account, purpose, after, after_job, maximum = parameters
            assert (tenant, account, after, after_job, maximum) == (TENANT, ACCOUNT, None, None, 1)
            if purpose == "project":
                return None
            assert purpose == "claim"
            return encoded({"job_id": str(JOB), "created_at": "2026-10-24T12:00:00+07:00"})
        if kind == "claim":
            tenant, account, job, worker, request, lease, secret, lookup = parameters
            assert (tenant, account, job, worker, lookup) == (TENANT, ACCOUNT, JOB, WORKER, False)
            assert isinstance(request, UUID) and isinstance(lease, UUID) and len(secret) == 32
            self.claim_request = parameters
            return encoded({"tenant_id": str(tenant), "account_id": str(account),
                "conversation_id": str(CONVERSATION), "upload_id": str(UPLOAD), "job_id": str(job),
                "blob_id": str(BLOB), "generation": 1, "worker_id": str(worker),
                "request_id": str(request), "lease_id": str(lease), "upload_version": 2,
                "required_profile": 1, "byte_length": len(PAYLOAD), "sha256": DIGEST,
                "media_type": "text/plain", "claimed_at_us": NOW, "deadline_us": NOW + 45_000_000,
                "quarantine_expires_us": NOW + 3_600_000_000, "server_now_us": NOW + 1,
                "admissible": True})
        if kind == "read":
            assert self.claim_request is not None
            tenant, account, job, worker, lease, secret, generation = parameters
            assert (tenant, account, job, worker, lease, secret, generation) == (
                *self.claim_request[:4], self.claim_request[5], self.claim_request[6], 1)
            binding = MediaBlobBinding(tenant, account, CONVERSATION, UPLOAD, BLOB,
                                       DIGEST, len(PAYLOAD), "text/plain")
            blob = seal_blob(binding, PAYLOAD, self.ring)
            return [{"tenant_id": tenant, "account_id": account, "conversation_id": CONVERSATION,
                "upload_id": UPLOAD, "job_id": job, "blob_id": BLOB, "upload_version": 2,
                "required_profile": 1, "byte_length": len(PAYLOAD), "sha256": DIGEST,
                "media_type": "text/plain", "ciphertext": blob.ciphertext,
                "payload_nonce": blob.payload_nonce, "wrapped_dek": blob.wrapped_dek,
                "wrap_nonce": blob.wrap_nonce, "key_id": blob.key_id,
                "aad_version": blob.aad_version, "wrap_version": blob.wrap_version,
                "deadline_us": NOW + 45_000_000, "server_now_us": NOW + 2}]
        if kind == "capture":
            assert self.events[-1] == ("inspect", "settled")
            tenant, account, job, worker, lease, secret, generation, observation, digest, structural, av = parameters
            assert (tenant, account, job, worker, lease, secret, generation) == (
                *self.claim_request[:4], self.claim_request[5], self.claim_request[6], 1)
            structural, av = json.loads(structural), json.loads(av)
            assert structural["outcome"] == structural["code"] == "structural_ok"
            assert (av["outcome"], av["code"]) == ("not_run", "av_gate_closed")
            expected = {"format_version": 1, "kind": "capture", "claim_request_id": str(self.claim_request[4]),
                "lease_id": str(lease), "secret_verifier": hashlib.sha256(secret).hexdigest(),
                "generation": generation, "job_id": str(job), "observation_id": str(observation),
                "structural": structural, "antivirus": av}
            canonical = json.dumps(expected, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode("ascii")
            assert hashlib.sha256(canonical).hexdigest() == digest
            self.capture_reference = {"tenant_id": str(tenant), "account_id": str(account),
                "job_id": str(job), "generation": generation, "observation_id": str(observation),
                "request_digest": digest}
            return encoded({"reference": self.capture_reference, "received_at_us": NOW + 2_000_000, "replay": False})
        assert kind == "project" and self.capture_reference is not None
        tenant, account, job, generation, observation, digest = parameters
        assert self.capture_reference == {"tenant_id": str(tenant), "account_id": str(account),
            "job_id": str(job), "generation": generation, "observation_id": str(observation),
            "request_digest": digest}
        return encoded({"reference": self.capture_reference, "projection_id": str(uid(12)),
            "disposition": "retry_wait", "projected_at_us": NOW + 3_000_000,
            "retry_not_before_us": NOW + 32_000_000, "replay": False})


class ComposedConnection(Connection):
    async def prepare(self, statement, *, name):
        assert name == "media_scan_rpc"
        kind = next(kind for kind, sql in RPC.items() if sql == statement)
        await self.scenario.checkpoint("prepare")
        return ComposedPrepared(self, kind)

    async def execute(self, statement, *parameters):
        if statement == "COMMIT" and self.scenario.fail_claim_commit and self.operation == "claim":
            self.scenario.events.append((self.operation, "commit_unknown"))
            raise ConnectionError("synthetic missing commit acknowledgement")
        result = await super().execute(statement, *parameters)
        if statement == "COMMIT":
            self.scenario.events.append((self.operation, "commit"))
        return result

    async def close(self):
        await super().close()
        self.scenario.events.append((self.operation, "closed"))


class ComposedPrepared:
    def __init__(self, connection, kind):
        self.connection, self.kind = connection, kind

    async def fetch(self, *parameters):
        assert self.kind == "read"
        return self.result(parameters)

    async def fetchval(self, *parameters):
        assert self.kind != "read"
        return self.result(parameters)

    def result(self, parameters):
        scenario = self.connection.scenario
        label = "discover_" + parameters[2] if self.kind == "discover" else self.kind
        self.connection.operation = label
        scenario.operations.append(label)
        return scenario.response(self.kind, parameters)


@pytest.fixture
def composed(monkeypatch):
    monkeypatch.setattr(worker_module, "_PROCESS_PERMIT", threading.BoundedSemaphore(1))
    monkeypatch.setattr(worker_module, "_PROCESS_POISON", threading.Event())
    ring = MediaKeyRing("composition_test", {"composition_test": b"K" * 32})
    inspections = []

    def make(*, fail_claim_commit=False):
        scenario = ComposedScenario(ring, fail_claim_commit=fail_claim_commit)
        store = ScannerSqlStore(scenario.connect, tenant_id=TENANT, account_id=ACCOUNT,
                                worker_id=WORKER, expected_database=DATABASE)
        instance = worker_module.ScannerWorker(store, ring, MediaInspector(),
                                               tenant_id=TENANT, account_id=ACCOUNT, worker_id=WORKER)

        async def inspect(_self, data, media_type):
            assert data == PAYLOAD and media_type == "text/plain"
            assert scenario.operations == ["discover_project", "discover_claim", "claim", "read"]
            assert all(connection.is_closed() for connection in scenario.connections)
            assert scenario.events[-2:] == [("read", "commit"), ("read", "closed")]
            inspections.append(data)
            scenario.events.append(("inspect", "settled"))
            return InspectionResult("structural_ok", "structural_ok", media_type, len(data), DIGEST)

        monkeypatch.setattr(MediaInspector, "inspect", inspect)
        return instance, store, scenario

    return make, inspections


async def test_worker_real_store_commits_and_closes_before_scripted_inspection(composed):
    make, inspections = composed
    worker, store, scenario = make()
    assert await worker.turn() is worker_module.ScanTurnOutcome.PROJECTED
    assert scenario.operations == ["discover_project", "discover_claim", "claim", "read", "capture", "project"]
    assert inspections == [PAYLOAD]
    assert all(connection.is_closed() for connection in scenario.connections)
    assert all((name, "commit") in scenario.events and (name, "closed") in scenario.events
               for name in scenario.operations)
    assert not worker.poisoned and not store.poisoned and worker.pending_capture is None
    await worker.close()
    await store.close()


async def test_turn_deadline_never_rounds_above_the_store_limit(composed, monkeypatch):
    make, inspections = composed
    worker, store, scenario = make()
    # One Windows clock tick can cover admission and the first SQL operation.
    # Adding 30 across a power of two rounds the absolute deadline upwards.
    tick = 2018.001
    assert (tick + 30) - tick > 30
    with monkeypatch.context() as patch:
        patch.setattr(asyncio.get_running_loop(), "time", lambda: tick)
        assert await worker.turn() is worker_module.ScanTurnOutcome.PROJECTED
    assert inspections == [PAYLOAD]
    assert all(connection.is_closed() for connection in scenario.connections)
    await worker.close()
    await store.close()


async def test_unknown_claim_commit_poison_prevents_inspection_and_readmission(composed):
    make, inspections = composed
    worker, store, scenario = make(fail_claim_commit=True)
    with pytest.raises(worker_module.ScanWorkerError, match="media_scan_worker_cleanup_unconfirmed"):
        await worker.turn()
    assert scenario.operations == ["discover_project", "discover_claim", "claim"]
    assert ("claim", "commit_unknown") in scenario.events
    assert worker.poisoned and store.poisoned and inspections == []
    before = len(scenario.connections)
    with pytest.raises(worker_module.ScanWorkerError, match="media_scan_worker_poisoned"):
        await worker.turn()
    assert len(scenario.connections) == before and inspections == []
