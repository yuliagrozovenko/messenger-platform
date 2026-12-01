"""Merge receipts, account scope, preserved destinations and reopening rules."""
from uuid import uuid4

from sqlalchemy import insert, text

from messenger_platform_api import conversation_models as cm
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_views_schema import MERGES
from test_identity import identity_case as _identity_case
from test_inbox_attention import connector, detail, incoming
from test_inbox_control import control, control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_merge_keeps_history_and_reopens_source_on_new_incoming(control_case):
    case = control_case
    observer = case.operators[0]
    target, foreign = uuid4(), uuid4()
    foreign_account = await case.account(case.owner)
    async with tenant_session(case.base.engine, case.tenant) as session:
        for identifier, account, destination in (
            (target, case.account_id, "synthetic-merge-primary"), (foreign, foreign_account, "synthetic-other-account"),
        ):
            await session.execute(insert(cm.conversations).values(id=identifier, tenant_id=case.tenant,
                account_id=account, destination_kind="chat", destination_id=destination, synthetic=True))

    grant = await connector(case)
    original = await incoming(case, grant)
    original_sequence = original["conversation_sequence"]
    prefix = f"/v1/accounts/{case.account_id}"
    path = f"{prefix}/inbox-merges/{case.conversation_id}"
    sources = f"{prefix}/inbox-merges/{target}/sources"
    targets = f"{prefix}/inbox-merge-targets/{case.conversation_id}"
    source_timeline = f"/v1/conversations/{case.conversation_id}/messages"
    target_timeline = f"/v1/conversations/{target}/messages"
    open_queue = f"/v1/conversations?account_id={case.account_id}&status=open"
    intent = {"id": str(uuid4()), "target_id": str(target), "source_version": 1,
              "source_inbound_sequence": original_sequence, "target_version": 1}
    assert (await observer.post(path, json=intent)).status_code == 403
    assert (await observer.get(targets)).status_code == 403
    assert (await case.owner.post(path, json={**intent, "target_id": str(foreign)})).status_code == 404
    assert (await case.owner.post(path, json={**intent, "target_id": str(case.conversation_id)})).status_code == 422
    assert (await case.owner.post(path, json={**intent, "source_inbound_sequence": 0})).status_code == 409
    assert (await case.owner.get(targets)).json()["items"] == [{
        "id": str(target), "destination_kind": "chat", "destination_id": "synthetic-merge-primary", "control_version": 1,
    }]

    merged = await case.owner.post(path, json=intent)
    assert merged.status_code == 201
    assert (await case.owner.post(path, json=intent)).json() == merged.json()
    altered_replay = await case.owner.post(path, json={**intent, "target_version": 2})
    assert altered_replay.status_code == 409 and altered_replay.json()["error"]["code"] == "merge_idempotency_conflict"
    reused = await case.owner.post(path, json={**intent, "id": str(uuid4()), "source_version": 2})
    assert reused.status_code == 409 and reused.json()["error"]["code"] == "merge_source_unavailable"
    archived = await detail(case, observer)
    assert archived["status"] == "resolved" and archived["control_version"] == 2
    assert archived["merge"] == {"merged_into": str(target), "has_sources": False, "can_merge": False}
    assert [row["id"] for row in (await observer.get(open_queue)).json()["items"]] == [str(target)]
    assert [row["id"] for row in (await observer.get(sources)).json()["items"]] == [str(case.conversation_id)]
    assert (await observer.get(target_timeline)).json()["items"] == []
    assert [row["message_id"] for row in (await observer.get(source_timeline)).json()["items"]] == [str(original["id"])]
    reply = await case.owner.post(source_timeline, headers={"Idempotency-Key": "merged-source"},
        json={"text": "Synthetic reply", "expected_control_version": 2})
    assert reply.status_code == 409 and reply.json()["error"]["code"] == "conversation_resolved"

    await incoming(case, grant, source="history_import")
    assert (await detail(case, observer))["merge"]["merged_into"] == str(target)
    assert (await control(case, case.owner, "status", version=2, status="open")).status_code == 200
    assert (await observer.get(sources)).json()["items"] == []
    assert (await case.owner.post(path, json=intent)).json() == merged.json()

    second = {**intent, "id": str(uuid4()), "source_version": 3}
    assert (await case.owner.post(path, json=second)).status_code == 201
    latest = await incoming(case, grant)
    reopened = await detail(case, observer)
    assert reopened["status"] == "open" and reopened["control_version"] == 5
    assert reopened["merge"]["merged_into"] is None
    assert reopened["destination"] == {"kind": "chat", "id": "synthetic-control-thread"}
    assert reopened["last_message"]["message_id"] == str(latest["id"])
    assert str(case.conversation_id) in {row["id"] for row in (await observer.get(open_queue)).json()["items"]}
    assert (await observer.get(sources)).json()["items"] == []
    async with tenant_session(case.base.engine, case.tenant) as session:
        releases = (await session.execute(text(f"""
            SELECT release_reason FROM {MERGES} WHERE source_id=:source ORDER BY merged_at
        """), {"source": case.conversation_id})).scalars().all()
    assert releases == ["reopened", "incoming"]
