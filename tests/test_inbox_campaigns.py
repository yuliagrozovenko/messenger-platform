"""Campaign preview admission and live consent rechecks in the simulator worker."""
from uuid import uuid4

from sqlalchemy import insert, select

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.provider_inbox import IncomingText, ingest_event
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_campaign_admits_reviewed_contacts_once_and_checks_consent_before_io(control_case, monkeypatch):
    case = control_case
    owner = case.owner
    prefix = f"/v1/accounts/{case.account_id}"
    campaigns = prefix + "/inbox-campaigns"
    contacts = {label: uuid4() for label in ("approved", "withdrawal", "unknown", "unlinked")}
    async with tenant_session(case.base.engine, case.tenant) as session:
        await session.execute(insert(cm.contacts), [{"id": contact, "tenant_id": case.tenant,
            "account_id": case.account_id, "provider_user_id": f"synthetic-{label}", "synthetic": True}
            for label, contact in contacts.items()])
    grant = await connector(case)
    for label in ("approved", "withdrawal", "unknown"):
        incoming = IncomingText(provider_event_id=str(uuid4()), provider_message_id=str(uuid4()),
            provider_chat_id=label, occurred_at=utcnow(), text="Synthetic support request")
        result = await ingest_event(case.base.engine, case.settings, grant["token"], incoming)
        async with tenant_session(case.base.engine, case.tenant) as session:
            conversation_id = await session.scalar(select(m.messages.c.conversation_id)
                .where(m.messages.c.id == result["message_id"]))
        linked = await owner.put(f"{prefix}/inbox-contact-links/{conversation_id}",
            json={"contact_id": str(contacts[label]), "expected_version": 0})
        assert linked.status_code == 200

    async def consent(label, version, status="granted"):
        body = {"status": status, "expected_version": version}
        if status == "granted":
            body |= {"source": "form", "reference": f"synthetic-consent-{version}"}
        saved = await owner.put(f"{prefix}/inbox-contact-consent/{contacts[label]}", json=body)
        assert saved.status_code == 200

    for label in ("approved", "withdrawal", "unlinked"):
        await consent(label, 0)
    segment_id = str(uuid4())
    segment = await owner.put(f"{prefix}/inbox-contact-segments/{segment_id}",
        json={"name": "Synthetic audience", "filters": {"sample": "synthetic"}, "expected_version": 0})
    assert segment.status_code == 200

    async def create_campaign():
        path = campaigns + "/" + str(uuid4())
        payload = {"name": " Synthetic update ", "body": "Synthetic update for opted-in contacts",
                   "segment_id": segment_id, "expected_version": 0}
        saved = await owner.put(path, json=payload)
        assert saved.status_code == 200 and saved.json()["version"] == 1
        assert saved.json()["name"] == payload["name"].strip()
        return path, payload

    path, payload = await create_campaign()
    assert (await case.operators[0].get(campaigns)).status_code == 403
    assert (await case.operators[0].post(path + "/launch",
        json={"expected_version": 1, "preview_token": "0"*64})).status_code == 403
    reviewed = (await owner.get(path + "/preview")).json()
    assert (reviewed["total"], reviewed["with_consent"], reviewed["ready"]) == (4, 3, 2)
    assert {row["id"] for row in reviewed["items"]} == {str(contacts[label]) for label in ("approved", "withdrawal")}
    await consent("approved", 1)
    assert (await owner.post(path + "/launch",
        json={"expected_version": 1, "preview_token": reviewed["preview_token"]})).status_code == 409
    preview = (await owner.get(path + "/preview")).json()
    assert preview["preview_token"] != reviewed["preview_token"]
    command = {"expected_version": 1, "preview_token": preview["preview_token"]}
    started = await owner.post(path + "/launch", json=command)
    assert started.status_code == 200 and started.json()["queued"] == 2 and started.json()["version"] == 2
    assert (await owner.post(path + "/launch", json=command)).json() == started.json()
    assert (await owner.put(path, json={**payload, "expected_version": 2})).status_code == 409

    await consent("withdrawal", 1, "withdrawn")
    worker = Worker(case.base.engine, case.settings)
    assert await worker.process_one(case.tenant)
    assert await worker.process_one(case.tenant)
    assert not await worker.process_one(case.tenant)
    status = (await owner.get(campaigns)).json()["items"][0]
    assert (status["queued"], status["accepted"], status["failed"]) == (0, 1, 1)

    async with tenant_session(case.base.engine, case.tenant) as session:
        messages = (await session.execute(select(m.messages).where(m.messages.c.actor_origin == "campaign"))).mappings().all()
        sent = {row["destination_id"]: row for row in messages}
        assert set(sent) == {"approved", "withdrawal"}
        assert all(row["synthetic"] and row["reply_covers_incoming_sequence"] == 0 and row["actor_user_id"] is None
                   for row in messages)
        assert sent["approved"]["status"] == "provider_accepted"
        assert sent["withdrawal"]["status"] == "failed" and sent["withdrawal"]["error_code"] == "authorization_revoked"
        assert await session.scalar(select(m.usage.c.state)
            .where(m.usage.c.message_id == sent["withdrawal"]["id"])) == "released"

    next_path, _ = await create_campaign()
    next_preview = (await owner.get(next_path + "/preview")).json()
    assert next_preview["ready"] == 1
    assert (await owner.post(next_path + "/launch",
        json={"expected_version": 1, "preview_token": next_preview["preview_token"]})).status_code == 200
    original_claim = worker.claim_one

    async def withdraw_after_claim(tenant):
        queued = await original_claim(tenant)
        assert queued and not queued["completed"]
        await consent("approved", 2, "withdrawn")
        return queued

    monkeypatch.setattr(worker, "claim_one", withdraw_after_claim)
    assert await worker.process_one(case.tenant)
    trials = (await owner.get(campaigns)).json()["items"]
    next_status = next(row for row in trials if row["id"] == next_path.rsplit("/", 1)[1])
    assert (next_status["queued"], next_status["accepted"], next_status["failed"]) == (0, 0, 1)

    hosted = await owner.post("/v1/accounts", json={"name": "Synthetic web account", "connector_type": "web_chat"})
    assert hosted.status_code == 201
    hosted_prefix = f"/v1/accounts/{hosted.json()['id']}"
    assert (await owner.post(hosted_prefix + "/start")).status_code == 200
    hosted_segment = str(uuid4())
    assert (await owner.put(f"{hosted_prefix}/inbox-contact-segments/{hosted_segment}",
        json={"name": "Hosted audience", "filters": {}, "expected_version": 0})).status_code == 200
    hosted_path = f"{hosted_prefix}/inbox-campaigns/{uuid4()}"
    assert (await owner.put(hosted_path, json={**payload, "segment_id": hosted_segment})).status_code == 200
    assert (await owner.get(hosted_path + "/preview")).json()["preview_token"] is None
    refused = await owner.post(hosted_path + "/launch", json=command)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "campaign_simulator_unavailable"
