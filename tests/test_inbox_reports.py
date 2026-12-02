"""Verify that Inbox reports count the underlying scoped evidence."""
import csv
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import httpx
from sqlalchemy import text, update

from messenger_platform_api import models as m
from messenger_platform_api.inbox_views_schema import FIRST_REPLY_CLOCKS
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_identity import ORIGIN, identity_case as _identity_case
from test_inbox_attention import connector, incoming
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_report_uses_delivery_control_and_queue_records_and_respects_scope(control_case):
    case = control_case
    owner = case.owner
    report_path = "/v1/inbox-report?days=7&sample=synthetic"
    empty_activity = {"inbound": 0, "replies": 0, "resolutions": 0}
    empty_load = {"open": 0, "unassigned": 0, "assigned": 0, "snoozed": 0, "needs_reply": 0, "overdue": 0}
    empty = await owner.get(report_path)
    assert empty.status_code == 200 and empty.json()["current"] == empty_load
    assert (await owner.get("/v1/inbox-report?days=3")).status_code == 422
    assert (await owner.get(f"{report_path}&account_id={uuid4()}")).status_code == 404
    assert (await case.operators[0].get(report_path)).status_code == 403

    grant = await connector(case)
    await incoming(case, grant, source="history_import")
    await incoming(case, grant)
    account = UUID((await owner.post("/v1/accounts", json={
        "name": "Synthetic service desk", "connector_type": "web_chat",
    })).json()["id"])
    account_path = f"/v1/accounts/{account}"
    assert (await owner.post(account_path + "/start")).status_code == 200
    site = (await owner.put(account_path + "/web-chat", json={"enabled": True, "expected_version": 0})).json()
    assert (await owner.put(account_path + "/inbox-first-reply",
        json={"working_minutes": 5, "expected_version": 0})).status_code == 200
    transport = httpx.ASGITransport(app=owner._transport.app)
    visitor_path = f"/v1/web-chat/{case.tenant}/{account}/{site['publication_id']}"
    created = []
    for label in ("solved", "awaiting", "snoozed"):
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"Origin": ORIGIN}) as guest:
            assert (await guest.get(report_path)).status_code == 401
            assert (await guest.post(visitor_path + "/session")).status_code == 204
            command = {"message_id": str(uuid4()), "text": f"Synthetic {label}"}
            receipt = await guest.post(visitor_path + "/messages", json=command)
            assert receipt.status_code == 201
            assert (await guest.post(visitor_path + "/messages", json=command)).json() == receipt.json()
            created.append(receipt.json()["id"])

    rows = (await owner.get(f"/v1/conversations?account_id={account}")).json()["items"]
    solved, awaiting, snoozed = [next(row for row in rows if row["last_message"]["message_id"] == identifier)
                               for identifier in created]
    reply = await owner.post(f"/v1/conversations/{solved['id']}/messages",
        json={"text": "Synthetic supported reply", "expected_control_version": solved["control_version"]},
        headers={"Idempotency-Key": "report-reply"})
    assert reply.status_code == 202
    assert (await owner.get(report_path)).json()["activity"]["replies"] == 0
    assert await Worker(case.base.engine, case.settings).process_one(case.tenant)

    status_path = f"/v1/conversations/{solved['id']}/status"
    resolution = {"expected_control_version": solved["control_version"], "status": "resolved"}
    for _ in range(2):
        assert (await owner.patch(status_path, json=resolution,
            headers={"Idempotency-Key": "report-resolution"})).status_code == 200
    team = uuid4()
    assert (await owner.put(f"{account_path}/inbox-teams/{team}", json={
        "name": "=Synthetic deliveries", "archived": False, "member_ids": [], "expected_version": 0,
    })).status_code == 200
    assert (await owner.put(f"{account_path}/inbox-team-assignments/{awaiting['id']}",
        json={"team_id": str(team), "expected_version": 0})).status_code == 200
    assert (await owner.post(f"/v1/conversations/{awaiting['id']}/assign", json={
        "assignee_membership_id": str(case.owner_membership), "expected_control_version": awaiting["control_version"],
    }, headers={"Idempotency-Key": "report-assign"})).status_code == 200
    assert (await owner.put(f"{account_path}/inbox-snoozes/{snoozed['id']}", json={
        "until": (utcnow() + timedelta(hours=2)).isoformat(), "expected_version": 0, "expected_inbound_sequence": 1,
    })).status_code == 200
    async with case.base.admin.begin() as conn:
        await conn.execute(text(f"""
            UPDATE {FIRST_REPLY_CLOCKS} SET received_at=answered_at-interval '5 minutes',
                starts_at=answered_at-interval '5 minutes', due_at=answered_at
            WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
        """), {"tenant": case.tenant, "account": account, "conversation": UUID(solved["id"])})
        await conn.execute(text(f"""
            UPDATE {FIRST_REPLY_CLOCKS} SET received_at=clock_timestamp()-interval '10 minutes',
                starts_at=clock_timestamp()-interval '10 minutes', due_at=clock_timestamp()-interval '5 minutes'
            WHERE tenant_id=:tenant AND account_id=:account AND conversation_id=:conversation
        """), {"tenant": case.tenant, "account": account, "conversation": UUID(awaiting["id"])})
        await conn.execute(update(m.memberships).where(m.memberships.c.id == case.operator_memberships[0])
            .values(role="supervisor"))

    response = await owner.get(report_path)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    report = response.json()
    assert datetime.fromisoformat(report["as_of"]) - datetime.fromisoformat(report["since"]) == timedelta(days=7)
    assert report["current"] == {"open": 3, "unassigned": 1, "assigned": 1, "snoozed": 1, "needs_reply": 2, "overdue": 1}
    assert report["activity"] == {"inbound": 4, "replies": 1, "resolutions": 1}
    assert report["first_reply"] == {"due": 2, "on_time": 1}
    assert report["queue_count"] == 3 and {row["team_name"] for row in report["queues"]} == {None, "=Synthetic deliveries"}
    assert report["channels"] == [
        {"connector": "web_chat", "open": 2, "inbound": 3, "replies": 1, "resolutions": 1},
        {"connector": "simulator", "open": 1, "inbound": 1, "replies": 0, "resolutions": 0},
    ]
    assert report["agents"] == [{"membership_id": str(case.owner_membership), "role": "owner",
        "revoked": False, "open": 1, "replies": 1, "resolutions": 1}]
    filtered = (await owner.get(f"/v1/inbox-report?days=30&sample=synthetic&account_id={account}")).json()
    assert filtered["activity"] == {"inbound": 3, "replies": 1, "resolutions": 1}
    assert datetime.fromisoformat(filtered["as_of"]) - datetime.fromisoformat(filtered["since"]) == timedelta(days=30)
    live = (await owner.get("/v1/inbox-report")).json()
    assert live["activity"] == empty_activity and live["current"] == empty_load and not live["channels"]

    supervisor = case.operators[0]
    restricted = (await supervisor.get(report_path)).json()
    assert [row["id"] for row in restricted["accounts"]] == [str(case.account_id)]
    assert restricted["channels"] == report["channels"][1:]
    assert restricted["agents"] == [] and restricted["first_reply"] == {"due": 0, "on_time": 0}
    assert (await supervisor.get(f"{report_path}&account_id={account}")).status_code == 404
    csv_path = "/v1/inbox-report.csv?days=7&sample=synthetic"
    downloaded = await owner.get(f"{csv_path}&account_id={account}")
    assert downloaded.status_code == 200 and downloaded.headers["Content-Type"].startswith("text/csv")
    assert downloaded.headers["Content-Disposition"] == 'attachment; filename="inbox-report.csv"'
    assert downloaded.headers["Cache-Control"] == "no-store"
    exported = list(csv.DictReader(downloaded.content.decode("utf-8-sig").splitlines()))
    assert exported[0]["section"] == "total" and exported[0]["inbound"] == "3"
    assert all(row["filter_account_id"] == str(account) and row["sample"] == "synthetic" for row in exported)
    assert {row["team_name"] for row in exported if row["section"] == "queue"} == {"", "'=Synthetic deliveries"}
    assert not any(row["connector"] == "simulator" or row["account_id"] == str(case.account_id) for row in exported)
    assert (await supervisor.get(f"{csv_path}&account_id={account}")).status_code == 404
    supervisor_export = (await supervisor.get(csv_path)).content.decode("utf-8-sig")
    assert "Synthetic service desk" not in supervisor_export and str(account) not in supervisor_export
    assert (await case.operators[1].get(csv_path)).status_code == 403
    secret = (await owner.post("/v1/api-keys", json={"label": "Synthetic report denial",
        "account_ids": [str(account)], "actions": ["messages:read", "accounts:read"]})).json()["secret"]
    assert (await owner.get(report_path, headers={"Authorization": "Bearer " + secret})).status_code == 403
