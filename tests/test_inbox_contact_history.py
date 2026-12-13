"""Account isolation, manual association and durable contact-history pagination."""
from uuid import uuid4

from sqlalchemy import insert, select

from messenger_platform_api import conversation_models as cm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox import ensure_conversation
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


async def test_history_includes_explicit_chat_links_and_preserves_provider_identity(control_case):
    case = control_case
    operator = case.operators[0]
    other_account = await case.account(case.owner)
    provider_id = "history_customer"
    async with tenant_session(case.base.engine, case.tenant) as session:
        direct = await ensure_conversation(session, tenant_id=case.tenant, account_id=case.account_id,
            destination_kind="user", destination_id=provider_id, synthetic=True)
        other = await ensure_conversation(session, tenant_id=case.tenant, account_id=other_account,
            destination_kind="user", destination_id=provider_id, synthetic=True)
        same_id_chat = uuid4()
        await session.execute(insert(cm.conversations).values(id=same_id_chat, tenant_id=case.tenant,
            account_id=case.account_id, destination_kind="chat", destination_id=provider_id, synthetic=True))
    contact = direct["primary_contact_id"]
    prefix = f"/v1/accounts/{case.account_id}"
    history = f"{prefix}/inbox-contact-history/{contact}"
    link = f"{prefix}/inbox-contact-links/{case.conversation_id}"
    thread = f"/v1/conversations/{case.conversation_id}"
    directory = f"{prefix}/inbox-contact-directory"
    initial = await operator.get(history)
    assert initial.status_code == 200
    assert [row["id"] for row in initial.json()["items"]] == [str(direct["id"])]
    assert (await operator.get(f"{prefix}/inbox-contact-history/{other['primary_contact_id']}")).status_code == 404
    assert (await operator.get(history.replace(str(case.account_id), other_account))).status_code == 404

    profile = await case.owner.put(f"{prefix}/inbox-contact-profiles/{contact}",
        json={"name": "Алина Демо", "organization": "", "expected_version": 0})
    assert profile.status_code == 200
    assert (await operator.get(directory, params={"q": "алина"})).status_code == 403
    matches = await case.owner.get(directory, params={"q": "алина"})
    assert matches.json() == {"items": [{"id": str(contact), "provider_user_id": provider_id,
                                       "name": "Алина Демо"}], "has_more": False}
    assert (await case.owner.get(directory, params={"q": "history_"})).json() == matches.json()
    assert (await case.owner.get(directory, params={"q": "HISTORY_"})).json()["items"] == []
    assert (await case.owner.get(directory, params={"q": "%"})).json()["items"] == []

    body = {"contact_id": str(contact), "expected_version": 0}
    assert (await operator.put(link, json=body)).status_code == 403
    assert (await case.owner.put(link, json={**body, "contact_id": str(other["primary_contact_id"])})).status_code == 422
    direct_link = link.replace(str(case.conversation_id), str(direct["id"]))
    assert (await case.owner.put(direct_link, json=body)).status_code == 409
    added = await case.owner.put(link, json=body)
    assert added.status_code == 200
    assert added.json() == {"conversation_id": str(case.conversation_id), "contact_id": str(contact), "version": 1}
    assert (await case.owner.put(link, json=body)).status_code == 409

    await case.login(operator, case.operator_emails[0])
    linked_thread = (await operator.get(thread)).json()
    assert linked_thread["destination"] == {"kind": "chat", "id": "synthetic-control-thread"}
    assert linked_thread["primary_contact_id"] is None
    assert linked_thread["contact"]["id"] == str(contact)
    assert linked_thread["contact_link"] == {"contact_id": str(contact), "version": 1, "can_edit": False}
    first_page = (await operator.get(history, params={"limit": 1})).json()
    cursor = first_page["next_cursor"]
    assert cursor
    second_page = (await operator.get(history, params={"limit": 1, "cursor": cursor})).json()
    assert second_page["next_cursor"] is None
    assert [row["id"] for row in first_page["items"] + second_page["items"]] == [
        str(direct["id"]), str(case.conversation_id)]
    assert (await case.operators[1].get(history, params={"cursor": cursor})).status_code == 422

    removed = await case.owner.put(link, json={"contact_id": None, "expected_version": 1})
    assert removed.status_code == 200 and removed.json()["version"] == 2
    assert "contact" not in (await operator.get(thread)).json()
    assert (await operator.get(history)).json() == initial.json()
    async with tenant_session(case.base.engine, case.tenant) as session:
        records = await session.scalars(select(m.audit.c.action).where(m.audit.c.object_id == case.conversation_id))
        assert sorted(records.all()) == ["conversation.contact_linked", "conversation.contact_unlinked"]
