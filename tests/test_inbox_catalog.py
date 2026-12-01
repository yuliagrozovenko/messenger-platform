"""Account-scoped catalogs and independent collection CAS on PostgreSQL."""
import asyncio
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from messenger_platform_api import conversation_models as cm, inbox_collaboration_models as ic, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_catalog import (
    CatalogArchive, LabelBody, LabelEdit, SavedReplyBody, SavedReplyEdit, ThreadLabels,
    fingerprint, label_name_key, page_cursor, parse_cursor,
)
from messenger_platform_api.security import utcnow
from test_identity import identity_case as _identity_fixture
from test_inbox_control import control, control_case as _control_fixture
from test_postgres import db_case as _database_fixture

control_case = _control_fixture
db_case = _database_fixture
identity_case = _identity_fixture


@pytest.mark.parametrize("value", ["", " ", "NUL\0text", "\ud800", "a" * 65])
def test_label_rejects_empty_nul_surrogate_and_character_overflow(value):
    with pytest.raises(ValidationError):
        LabelBody(name=value, color="blue")


@pytest.mark.parametrize("color", ["#fff", "BLUE", "cyan", "background:url(test)"])
def test_label_color_is_a_fixed_allowlist(color):
    with pytest.raises(ValidationError):
        LabelBody(name="Synthetic", color=color)


@pytest.mark.parametrize("version", [True, "1", 0, -1, 2**63-1])
def test_all_catalog_and_collection_versions_are_strict_and_bounded(version):
    for cls, values in ((CatalogArchive, {}), (LabelEdit, {"name": "Synthetic", "color": "blue"}),
            (SavedReplyEdit, {"title": "Synthetic", "body": "Internal operator draft"})):
        with pytest.raises(ValidationError):
            cls(expected_version=version, **values)
    with pytest.raises(ValidationError):
        ThreadLabels(expected_labels_version=version, label_ids=[])


def test_labels_normalize_only_the_name_key_and_do_not_rewrite_customer_text():
    assert label_name_key(" ＵＲＧＥＮＴ ") == label_name_key("urgent")
    assert label_name_key("Straße") == label_name_key("STRASSE")
    reply = SavedReplyBody(title="Synthetic", body="  ＣＵＳＴＯＭＥＲ\nText  ")
    assert reply.body == "  ＣＵＳＴＯＭＥＲ\nText  "
    identifier = uuid4()
    with pytest.raises(ValidationError):
        ThreadLabels(expected_labels_version=1, label_ids=[identifier, identifier])
    with pytest.raises(ValidationError):
        ThreadLabels(expected_labels_version=1, label_ids=[uuid4() for _ in range(21)])
    # NFKC can expand a valid short display name beyond the stored key budget.
    with pytest.raises(ValidationError):
        LabelBody(name="\ufdfa" * 64, color="blue")


def test_catalog_cursor_is_query_bound_and_uses_timestamp_uuid_tiebreaker():
    from fastapi import HTTPException
    row = {"created_at": utcnow(), "id": uuid4()}
    hashed = fingerprint("labels", account_id=str(uuid4()), archived=False)
    value = page_cursor(row, hashed)
    assert parse_cursor(value, hashed) == (row["created_at"], row["id"])
    with pytest.raises(HTTPException) as error:
        parse_cursor(value, fingerprint("labels", account_id=str(uuid4()), archived=False))
    assert error.value.detail == "cursor_query_conflict"


async def label_create(case, *, client=None, account=None, name="Synthetic urgent", key=None):
    return await (client or case.owner).post(f"/v1/accounts/{account or case.account_id}/inbox-labels",
        headers={"Idempotency-Key": key or f"synthetic-{uuid4().hex}"}, json={"name": name, "color": "red"})


async def reply_create(case, *, key=None, title="Synthetic greeting", body="Synthetic customer draft"):
    return await case.owner.post(f"/v1/accounts/{case.account_id}/saved-replies",
        headers={"Idempotency-Key": key or f"synthetic-{uuid4().hex}"}, json={"title": title, "body": body})


async def domain_snapshot(case):
    async with tenant_session(case.base.engine, case.tenant) as session:
        rows = {table.name: [dict(row) for row in (await session.execute(select(table).where(
            table.c.tenant_id == case.tenant).order_by(table.c.id))).mappings()]
            for table in (m.messages, m.outbox, m.events, m.usage, m.deliveries)}
        account_sequence = await session.scalar(select(m.accounts.c.next_sequence).where(m.accounts.c.id == case.account_id))
        control_version = await session.scalar(select(cm.conversations.c.control_version)
            .where(cm.conversations.c.id == case.conversation_id))
        return rows, account_sequence, control_version


async def test_catalog_mutations_are_private_and_actor_replay_does_not_repeat_resources(control_case):
    case = control_case
    before = await domain_snapshot(case)
    initial = await label_create(case, key="catalog-lost-response")
    replay = await label_create(case, key="catalog-lost-response")
    assert initial.status_code == replay.status_code == 201 and replay.json() == initial.json()
    assert set(initial.json()["label"]) == {"id", "account_id", "version"}
    conflict = await label_create(case, key="catalog-lost-response", name="Different intent")
    assert conflict.status_code == 409 and "Synthetic urgent" not in conflict.text
    actor = await label_create(case, client=case.operators[0], key="catalog-lost-response")
    assert actor.status_code == 409 and "Synthetic urgent" not in actor.text
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(ic.labels)) == 1
        assert await session.scalar(select(func.count()).select_from(ic.changes)) == 1
        usage = (await session.execute(select(ic.resource_usage))).mappings().one()
        change = (await session.execute(select(ic.changes))).mappings().one()
        assert usage["labels"] == usage["changes"] == 1
        assert usage["retained_content_bytes"] == change["retained_metadata_bytes"]
        assert change["resource_metadata"] == {"label_name": "Synthetic urgent", "color": "red"}
    assert await domain_snapshot(case) == before


async def test_parallel_same_label_command_has_one_catalog_row_and_receipt(control_case):
    case = control_case
    results = await asyncio.gather(*(label_create(case, key="same-parallel-label") for _ in range(4)))
    assert {row.status_code for row in results} == {201}
    assert len({row.json()["label"]["id"] for row in results}) == 1
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(ic.labels)) == 1
        assert await session.scalar(select(func.count()).select_from(ic.changes)) == 1


async def test_normalized_active_name_conflict_and_archived_reuse_keep_stable_identity(control_case):
    case = control_case
    created = await label_create(case, name=" ＵＲＧＥＮＴ ")
    identifier = created.json()["label"]["id"]
    conflict = await label_create(case, name="urgent")
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "label_name_conflict"
    edited = await case.owner.patch(f"/v1/inbox-labels/{identifier}", headers={"Idempotency-Key": "rename-one"},
        json={"name": "Urgent renamed", "color": "blue", "expected_version": 1})
    assert edited.status_code == 200 and edited.json()["label"]["id"] == identifier
    stale = await case.owner.patch(f"/v1/inbox-labels/{identifier}", headers={"Idempotency-Key": "rename-stale"},
        json={"name": "Wrong overwrite", "color": "red", "expected_version": 1})
    assert stale.status_code == 409
    archived = await case.owner.post(f"/v1/inbox-labels/{identifier}/archive",
        headers={"Idempotency-Key": "archive-one"}, json={"expected_version": 2})
    assert archived.status_code == 200 and archived.json()["label"]["version"] == 3
    duplicate = await label_create(case, name="Urgent renamed")
    assert duplicate.status_code == 201 and duplicate.json()["label"]["id"] != identifier
    replay = await case.owner.patch(f"/v1/inbox-labels/{identifier}", headers={"Idempotency-Key": "rename-one"},
        json={"name": "Urgent renamed", "color": "blue", "expected_version": 1})
    assert replay.json() == edited.json()
    current = (await case.owner.get(f"/v1/inbox-labels/{identifier}")).json()
    assert current["name"] == "Urgent renamed" and current["archived_at"] and current["version"] == 3


async def test_assigned_operator_labels_use_own_collection_cas_and_preserve_control_version(control_case):
    case = control_case
    first = (await label_create(case, name="First label")).json()["label"]["id"]
    second = (await label_create(case, name="Second label")).json()["label"]["id"]
    route = f"/v1/conversations/{case.conversation_id}/labels"
    body = {"expected_labels_version": 1, "label_ids": [first]}
    denied = await case.operators[0].put(route, headers={"Idempotency-Key": "unassigned-set"}, json=body)
    assert denied.status_code == 409
    assert (await control(case, case.operators[0], "claim")).status_code == 200
    before = await domain_snapshot(case)
    accepted = await case.operators[0].put(route, headers={"Idempotency-Key": "assigned-set"}, json=body)
    assert accepted.status_code == 200 and accepted.json()["labels_version"] == 2
    assert await domain_snapshot(case) == before
    competing = await asyncio.gather(*(case.owner.put(route, headers={"Idempotency-Key": f"replace-{index}"},
        json={"expected_labels_version": 2, "label_ids": [identifier]}) for index, identifier in enumerate((first, second))))
    assert sorted(row.status_code for row in competing) == [200, 409]
    current = (await case.owner.get(route)).json()
    assert current["labels_version"] == 3 and len(current["items"]) == 1
    replay = await case.operators[0].put(route, headers={"Idempotency-Key": "assigned-set"}, json=body)
    assert replay.json() == accepted.json()


async def test_catalog_and_links_reject_foreign_account_ids_before_mutating(control_case):
    case = control_case
    other = UUID(await case.account(case.owner))
    foreign = (await label_create(case, account=other, name="Other account private label")).json()["label"]["id"]
    assert (await case.operators[0].get(f"/v1/inbox-labels/{foreign}")).status_code == 404
    assert (await case.operators[0].get(f"/v1/accounts/{other}/inbox-labels")).status_code == 404
    route = f"/v1/conversations/{case.conversation_id}/labels"
    response = await case.owner.put(route, headers={"Idempotency-Key": "foreign-label"},
        json={"expected_labels_version": 1, "label_ids": [foreign]})
    assert response.status_code == 404 and "Other account private label" not in response.text
    current = (await case.owner.get(route)).json()
    assert current["labels_version"] == 1 and current["items"] == []


async def test_archived_existing_label_can_remain_linked_but_cannot_be_attached_again(control_case):
    case = control_case
    first = (await label_create(case, name="Retained archived link")).json()["label"]["id"]
    second = (await label_create(case, name="Active new link")).json()["label"]["id"]
    route = f"/v1/conversations/{case.conversation_id}/labels"
    assert (await case.owner.put(route, headers={"Idempotency-Key": "initial-label-link"},
        json={"expected_labels_version": 1, "label_ids": [first]})).status_code == 200
    async with tenant_session(case.base.engine, case.tenant) as session:
        original_link = dict((await session.execute(select(ic.conversation_labels))).mappings().one())
    assert (await case.owner.post(f"/v1/inbox-labels/{first}/archive",
        headers={"Idempotency-Key": "archive-linked-label"}, json={"expected_version": 1})).status_code == 200
    retained = await case.owner.put(route, headers={"Idempotency-Key": "retain-archived-and-add"},
        json={"expected_labels_version": 2, "label_ids": [first, second]})
    assert retained.status_code == 200
    view = (await case.owner.get(route)).json()
    assert len(view["items"]) == 2 and next(row for row in view["items"] if row["id"] == first)["archived_at"]
    async with tenant_session(case.base.engine, case.tenant) as session:
        kept = dict((await session.execute(select(ic.conversation_labels).where(
            ic.conversation_labels.c.label_id == UUID(first)))).mappings().one())
        assert kept == original_link
    assert (await case.owner.put(route, headers={"Idempotency-Key": "remove-archived-label"},
        json={"expected_labels_version": 3, "label_ids": [second]})).status_code == 200
    reattach = await case.owner.put(route, headers={"Idempotency-Key": "reattach-archived-label"},
        json={"expected_labels_version": 4, "label_ids": [first, second]})
    assert reattach.status_code == 404
    assert (await case.owner.get(route)).json()["labels_version"] == 4


async def test_saved_replies_append_revisions_archive_retains_occupancy_and_never_send(control_case):
    case = control_case
    before = await domain_snapshot(case)
    body = "PRIVATE-SNIPPET-NEVER-CUSTOMER-MESSAGE"
    created = await reply_create(case, body=body)
    identifier = created.json()["saved_reply"]["id"]
    detail = (await case.operators[0].get(f"/v1/saved-replies/{identifier}")).json()
    assert detail["body"] == body and detail["allowed_actions"] == []
    edits = await asyncio.gather(*(case.owner.patch(f"/v1/saved-replies/{identifier}",
        headers={"Idempotency-Key": f"edit-reply-{index}"}, json={"expected_version": 1,
            "title": "New title", "body": f"Revised private draft {index}"}) for index in range(2)))
    assert sorted(row.status_code for row in edits) == [200, 409]
    async with tenant_session(case.base.engine, case.tenant) as session:
        occupancy_before_archive = await session.scalar(select(ic.resource_usage.c.retained_content_bytes))
    archive = await case.owner.post(f"/v1/saved-replies/{identifier}/archive",
        headers={"Idempotency-Key": "archive-reply"}, json={"expected_version": 2})
    assert archive.status_code == 200 and archive.json()["saved_reply"]["version"] == 3
    current = (await case.owner.get(f"/v1/saved-replies/{identifier}")).json()
    assert current["title"] is current["body"] is None and current["archived_at"]
    assert (await case.owner.get(f"/v1/accounts/{case.account_id}/saved-replies")).json()["items"] == []
    assert len((await case.owner.get(f"/v1/accounts/{case.account_id}/saved-replies",
        params={"archived": True})).json()["items"]) == 1
    async with tenant_session(case.base.engine, case.tenant) as session:
        revisions = list((await session.execute(select(ic.saved_reply_revisions)
            .where(ic.saved_reply_revisions.c.saved_reply_id == UUID(identifier))
            .order_by(ic.saved_reply_revisions.c.version))).mappings())
        assert len(revisions) == 3 and revisions[0]["body"] == body and revisions[2]["body"] is None
        usage = (await session.execute(select(ic.resource_usage))).mappings().one()
        changes = list((await session.execute(select(ic.changes))).mappings())
        assert usage["saved_replies"] == 1 and usage["revisions"] == 3
        assert usage["retained_content_bytes"] > occupancy_before_archive
        assert usage["retained_content_bytes"] == sum(row["original_content_bytes"] for row in revisions) \
            + sum(row["retained_metadata_bytes"] for row in changes)
        assert body not in str([row["response_snapshot"] for row in changes])
        assert body not in str([row["resource_metadata"] for row in changes])
    assert await domain_snapshot(case) == before


async def test_bounded_catalog_cursor_cannot_change_archive_filter(control_case):
    case = control_case
    for index in range(3):
        assert (await label_create(case, name=f"Page label {index}")).status_code == 201
    first = (await case.owner.get(f"/v1/accounts/{case.account_id}/inbox-labels", params={"limit": 1})).json()
    assert first["has_more"] and first["next_cursor"]
    altered = await case.owner.get(f"/v1/accounts/{case.account_id}/inbox-labels",
        params={"limit": 1, "cursor": first["next_cursor"], "archived": True})
    assert altered.status_code == 422 and altered.json()["error"]["code"] == "cursor_query_conflict"
    seen, cursor = [first["items"][0]["id"]], first["next_cursor"]
    while cursor:
        page = (await case.owner.get(f"/v1/accounts/{case.account_id}/inbox-labels",
            params={"limit": 1, "cursor": cursor})).json()
        seen.extend(row["id"] for row in page["items"])
        cursor = page["next_cursor"]
    assert len(seen) == len(set(seen)) == 3


async def test_api_key_never_reads_or_mutates_private_catalog(db_case):
    case = db_case
    for path in (f"/v1/accounts/{case.a['account_id']}/inbox-labels",
            f"/v1/accounts/{case.a['account_id']}/saved-replies"):
        response = await case.client.get(path, headers=case.headers())
        assert response.status_code == 403 and response.json()["error"]["code"] == "cookie_session_required"
