"""Mock MAX HTTP with real PostgreSQL durability; never provider credentials/I/O."""
import asyncio
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from messenger_connector_max.text_transport import MaxBotTextTransport, MaxContractError, SendResult
from messenger_platform_api import connection_models as cm, dispatch_models as dm, models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.max_connections import _encrypt_token
from messenger_platform_api.security import utcnow
from messenger_platform_api.inbox import ensure_conversation, allocate_message_link
from messenger_platform_api import conversation_models as conv
from messenger_platform_jobs.max_dispatch import (
    DESTINATION_INTERVAL, build_command, require_synthetic_adapter, result_evidence,
)
from messenger_platform_jobs.worker import Worker
from messenger_platform_jobs import worker_statements as sql
from test_postgres import db_case as _database_fixture

db_case = _database_fixture
TOKEN = "max-dispatch-synthetic-token"
BOT = "9007199254740993"


def receipt(request, *, bot_id=BOT, mid="synthetic-max-mid"):
    user = request.url.params.get("user_id")
    chat = request.url.params.get("chat_id")
    return httpx.Response(200, json={"message": {
        "sender": {"user_id": int(bot_id), "is_bot": True}, "timestamp": 1780000000000,
        "recipient": {"chat_type": "dialog" if user else "chat", "user_id": int(user) if user else None,
            "chat_id": None if user else int(chat)},
        "body": {"mid": mid, "seq": 1, "text": "Synthetic integration test"}}})


def adapter(handler):
    return MaxBotTextTransport(transport=httpx.MockTransport(handler))


async def seed(case, *, demo=None, kind="chat", identifier="-9007199254740993", idem="max-test", bot=BOT,
               connection=None, actor=False):
    demo = demo or case.a
    tenant, account = UUID(demo["tenant_id"]), UUID(demo["account_id"])
    # This focused fixture accepts via the existing durable API first. The full
    # protected onboarding + MAX admission vertical has separate end-to-end tests.
    if connection is None:
        response = await case.client.post("/v1/messages", headers=case.headers(demo, idem),
            json=case.body(demo, destination={"chat_id": identifier}))
        assert response.status_code == 202
        now = utcnow()
        connection = dict(id=uuid4(), tenant_id=tenant, account_id=account, attempt_id=uuid4(), generation=1,
            provider_bot_id=bot, state="ready", synthetic=True, verification_source="mock_max_get_me",
            contract_version="max-bot-v1", verified_at=now)
        connection["token_ciphertext"] = _encrypt_token(connection, TOKEN, case.settings.encryption_key,
            "max_bot_connection_v1")
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(insert(cm.attempts).values(id=connection["attempt_id"], tenant_id=tenant,
                account_id=account, generation=1, actor_user_id=UUID(demo["user_id"]), actor_session_id=uuid4(),
                state="succeeded", synthetic=True, expires_at=now + timedelta(minutes=5), finished_at=now))
            await session.execute(insert(cm.identity_owners).values(provider_bot_id=bot, tenant_id=tenant, account_id=account))
            await session.execute(insert(cm.connections).values(**connection))
            await session.execute(update(m.accounts).where(m.accounts.c.id == account)
                .values(connector_type="max_bot_api", status="test_connected"))
    else:
        # Queue a second accepted simulator command, then restore the MAX fixture.
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.accounts).where(m.accounts.c.id == account)
                .values(connector_type="simulator", status="connected"))
        response = await case.client.post("/v1/messages", headers=case.headers(demo, idem),
            json=case.body(demo, destination={"chat_id": identifier}))
        assert response.status_code == 202
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.accounts).where(m.accounts.c.id == account)
                .values(connector_type="max_bot_api", status="test_connected"))
    message = UUID(response.json()["message_id"])
    async with tenant_session(case.engine, tenant) as session:
        if kind == "user":
            # The simulator admission used a chat destination. This explicit
            # synthetic fixture moves it to a correctly scoped user thread,
            # rather than violating the new immutable message identity FK.
            await session.execute(select(m.accounts).where(m.accounts.c.id == account).with_for_update(key_share=True))
            old_conversation = UUID(response.json()["conversation_id"])
            thread = await ensure_conversation(session, tenant_id=tenant, account_id=account,
                destination_kind=kind, destination_id=identifier, synthetic=True)
            linkage = await allocate_message_link(session, thread)
            await session.execute(update(m.messages).where(m.messages.c.id == message).values(destination_kind=kind,
                destination_id=identifier, chat_id=None, **linkage))
            still_used = select(m.messages.c.id).where(m.messages.c.conversation_id == old_conversation).exists()
            await session.execute(delete(conv.conversations).where(conv.conversations.c.id == old_conversation, ~still_used))
        await session.execute(update(m.outbox).where(m.outbox.c.message_id == message)
            .values(connection_id=connection["id"], generation=connection["generation"]))
        if actor:
            await session.execute(update(m.api_keys).where(m.api_keys.c.id == UUID(demo["api_key_id"]))
                .values(created_by_user_id=UUID(demo["user_id"])))
            await session.execute(update(m.memberships).where(m.memberships.c.user_id == UUID(demo["user_id"]))
                .values(all_accounts=True))
    return tenant, message, connection


def command_fixture(kind="chat", identifier="-9007199254740993"):
    now = utcnow()
    message = {"operation_id": uuid4(), "tenant_id": uuid4(), "account_id": uuid4(),
        "destination_kind": kind, "destination_id": identifier, "text": "plain text",
        "expires_at": now + timedelta(minutes=1)}
    connection = {"id": uuid4(), "generation": 3, "provider_bot_id": BOT, "verified_at": now}
    return message, connection


@pytest.mark.parametrize("kind,identifier", [("chat", "-9223372036854775808"), ("user", "9007199254740993")])
def test_v2_command_preserves_destination_and_connection(kind, identifier):
    command, identity, destination = build_command(*command_fixture(kind, identifier))
    assert command.schema_version == "v2" and command.destination.id == identifier
    assert command.connection_generation == 3 and identity.provider_account_id == BOT
    assert getattr(destination, kind + "_id") == identifier


@pytest.mark.parametrize("identifier", [True, 1.5, 123, "01", "+1", "1.0", "9223372036854775808", "١"])
def test_max_stored_destination_is_strict_int64(identifier):
    with pytest.raises((ValidationError, MaxContractError)):
        build_command(*command_fixture("user", identifier))


def test_only_exact_mock_adapter_and_test_environment_can_dispatch():
    from messenger_platform_api.config import Settings
    settings = Settings("postgresql+asyncpg://unused", environment="test")
    require_synthetic_adapter(adapter(lambda _: httpx.Response(401)), settings)
    for candidate, config in ((MaxBotTextTransport(), settings),
            (adapter(lambda _: httpx.Response(401)), replace(settings, environment="production"))):
        with pytest.raises(ValueError, match="synthetic_max_adapter_required"):
            require_synthetic_adapter(candidate, config)


def test_local_claim_and_simulator_recovery_statements_filter_connector():
    claim = sql.CLAIM_ACCOUNT.compile()
    assert "messenger_accounts.connector_type IN" in str(claim)
    assert set(claim.params["connector_type_1"]) == {"simulator", "web_chat", "telegram_bot_api"}
    assert set(claim.params["connector_type_2"]) == {"web_chat", "telegram_bot_api"}

    recovery = sql.RECOVER_ACCOUNT.compile()
    assert "messenger_accounts.connector_type =" in str(recovery)
    assert recovery.params["connector_type_1"] == "simulator"


def test_result_evidence_never_copies_arbitrary_exception_or_request_fields():
    result, evidence = result_evidence(SendResult("failed", error_code="secret token and request body"))
    assert result.status == "outcome_unknown" and evidence["error_code"] == "adapter_result_uncertain"
    assert TOKEN not in str(evidence) and "text" not in evidence and "token" not in evidence
    assert DESTINATION_INTERVAL.total_seconds() == 0.5


@pytest.mark.parametrize("kind,identifier", [("chat", "-9007199254740993"), ("user", "9007199254740995")])
async def test_mock_max_send_is_durable_and_http_holds_no_sql_lock(db_case, kind, identifier):
    case = db_case
    tenant, message, connection = await seed(case, kind=kind, identifier=identifier)
    calls = []

    async def handler(request):
        calls.append(request)
        assert request.headers["Authorization"] == TOKEN
        assert request.url.params.get(kind + "_id") == identifier
        # A separate transaction can acquire the dispatch account lock while HTTP
        # is in progress. A SQL transaction around await transport would fail.
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(select(m.accounts).with_for_update(key_share=True, nowait=True))
            assert await session.scalar(select(m.outbox.c.dispatch_phase)) == "started"
            assert await session.scalar(select(m.attempts.c.dispatch_phase)) == "started"
        return receipt(request)

    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    assert await worker.process_one(tenant)
    assert not await worker.process_one(tenant)
    assert len(calls) == 1
    async with tenant_session(case.engine, tenant) as session:
        row = (await session.execute(select(m.messages).where(m.messages.c.id == message))).mappings().one()
        assert row["status"] == "provider_accepted" and row["destination_id"] == identifier
        assert row["chat_id"] == (identifier if kind == "chat" else None)
        assert await session.scalar(select(m.usage.c.state)) == "committed"
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert await session.scalar(select(m.outbox.c.state)) == "done"
        evidence = await session.scalar(select(m.attempts.c.result_evidence))
        assert evidence["applied"] and evidence["synthetic"]
        events = (await session.execute(select(m.events.c.body))).scalars().all()
        assert len(events) == 1 and events[0]["synthetic"] is True
        assert TOKEN not in str(events) and TOKEN not in str(evidence)


async def test_default_worker_leaves_max_pending_and_started_claim_untouched(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    normal = Worker(case.engine, case.settings)
    assert not await normal.process_one(tenant)
    injected = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await injected.claim_one(tenant)
    assert await injected.start_dispatch(claim)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert not await normal.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == "sending"


async def test_expired_prepared_claim_is_safe_to_reclaim_with_fresh_id(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    first = await dispatcher.claim_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await dispatcher.recover_one(tenant)
    assert await dispatcher.start_dispatch(first) is None
    second = await dispatcher.claim_one(tenant)
    assert first.claim_id != second.claim_id and first.attempt_id != second.attempt_id
    assert await dispatcher.start_dispatch(second)
    assert await dispatcher.record_result(second, SendResult("failed", error_code="provider_forbidden", http_status=403))
    async with tenant_session(case.engine, tenant) as session:
        attempts = (await session.execute(select(m.attempts).order_by(m.attempts.c.created_at))).mappings().all()
        assert len(attempts) == 2 and attempts[0]["status"] == "abandoned_before_dispatch"
        assert attempts[1]["status"] == "failed" and await session.scalar(select(m.usage.c.state)) == "released"


async def test_started_crash_never_resends_or_releases_reserve_and_late_proof_is_retained(db_case):
    case = db_case
    tenant, _, connection = await seed(case)
    calls = []
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request))).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.start_dispatch(claim)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
    assert await dispatcher.recover_one(tenant)
    assert not await dispatcher.record_result(claim, SendResult("provider_accepted", provider_message_id="late-mid", occurred_at=utcnow()))
    await seed(case, connection=connection, idem="after-unknown")
    assert not await dispatcher.process_one(tenant) and calls == []
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status).where(m.messages.c.id == claim.message_id)) == "outcome_unknown"
        assert await session.scalar(select(dm.owners.c.state)) == "uncertain"
        assert await session.scalar(select(m.quotas.c.reserved)) == 2
        evidence = await session.scalar(select(m.attempts.c.result_evidence).where(m.attempts.c.id == claim.attempt_id))
        assert evidence["provider_message_id"] == "late-mid" and not evidence["applied"]


@pytest.mark.parametrize("change,expected", [("generation", "stale_connection"), ("revoked_key", "authorization_revoked"),
    ("membership", "authorization_revoked"), ("expired", "message_expired"), ("ciphertext", "connection_credential_invalid")])
async def test_admission_is_rechecked_before_http(db_case, change, expected):
    case = db_case
    tenant, message, _ = await seed(case, actor=True)
    calls = []
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request))).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.prepare_dispatch(claim)
    async with tenant_session(case.engine, tenant) as session:
        if change == "generation":
            await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
        elif change == "revoked_key":
            await session.execute(update(m.api_keys).values(revoked_at=utcnow()))
        elif change == "membership":
            await session.execute(update(m.memberships).values(revoked_at=utcnow()))
        elif change == "expired":
            await session.execute(update(m.messages).values(expires_at=utcnow() - timedelta(seconds=1)))
        else:
            await session.execute(update(cm.connections).values(token_ciphertext="invalid encrypted credential"))
    assert await dispatcher.start_dispatch(claim) is None and calls == []
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.error_code).where(m.messages.c.id == message)) == expected
        assert await session.scalar(select(m.usage.c.state)) == "released"


async def test_stale_admission_generation_cannot_use_new_connection(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    assert await dispatcher.claim_one(tenant) is True
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.error_code)) == "stale_generation"
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 0


async def test_changed_owner_token_releases_only_prepared_claim(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(dm.owners).values(lease_token=uuid4(), owner_id=uuid4()))
    assert await dispatcher.start_dispatch(claim) is None
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.outbox.c.state)) == "pending"
        assert await session.scalar(select(m.usage.c.state)) == "reserved"


async def test_response_lost_after_single_post_remains_unknown(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("sensitive token or URL must not be recorded", request=request)

    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    assert await worker.process_one(tenant) and not await worker.process_one(tenant)
    assert len(calls) == 1
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == "outcome_unknown"
        assert await session.scalar(select(m.usage.c.state)) == "reserved"
        assert "sensitive" not in str(await session.scalar(select(m.attempts.c.result_evidence)))


async def test_generation_changes_during_http_quarantines_receipt_evidence(db_case):
    case = db_case
    tenant, _, _ = await seed(case)

    async def handler(request):
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.accounts).values(generation=m.accounts.c.generation + 1))
        return receipt(request)

    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    assert await worker.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == "outcome_unknown"
        evidence = await session.scalar(select(m.attempts.c.result_evidence))
        assert evidence["status"] == "provider_accepted" and not evidence["applied"]
        assert await session.scalar(select(m.usage.c.state)) == "reserved"


async def test_durable_rate_budget_waits_and_never_sends_more_than_two_per_second(db_case):
    case = db_case
    tenant, _, connection = await seed(case)
    await seed(case, connection=connection, idem="second")
    calls = []
    worker = Worker(case.engine, case.settings, max_adapter=adapter(lambda request: calls.append(request) or receipt(request)))
    assert await worker.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        # Deliberately hold the durable budget into the future, independent of
        # test-machine speed. The dispatcher must observe the database row.
        await session.execute(update(dm.rates).values(last_started_at=utcnow() + timedelta(seconds=10)))
    assert not await worker.process_one(tenant) and len(calls) == 1
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(dm.rates).values(last_started_at=utcnow() - timedelta(seconds=1)))
    assert await worker.process_one(tenant) and len(calls) == 2
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.quotas.c.committed)) == 2
        assert await session.scalar(select(func.count()).select_from(dm.rates)) == 1


async def test_two_workers_cannot_claim_same_account_and_expired_safe_owner_can_change(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    first = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    second = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claims = await asyncio.gather(first.claim_one(tenant), second.claim_one(tenant))
    assert sum(claim is not None for claim in claims) == 1
    winner, loser = (first, second) if claims[0] else (second, first)
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
        await session.execute(update(dm.owners).values(expires_at=utcnow() - timedelta(seconds=1)))
    assert await loser.recover_one(tenant)
    fresh = await loser.claim_one(tenant)
    assert fresh and await loser.start_dispatch(fresh)
    assert await winner.start_dispatch(next(claim for claim in claims if claim)) is None


@pytest.mark.parametrize("with_next", [False, True])
async def test_stale_account_candidate_cannot_claim_a_different_job(db_case, monkeypatch, with_next):
    tenant, message, connection = await seed(db_case)
    if with_next:
        await seed(db_case, connection=connection, idem="second")
    dispatcher = Worker(db_case.engine, db_case.settings, max_adapter=adapter(receipt)).max_dispatcher
    execute = AsyncSession.execute
    snapshot = None

    async def same_candidate(session, statement, *args, **kwargs):
        nonlocal snapshot
        if not statement.is_select or not statement.selected_columns.contains_column(m.accounts.c.id):
            return await execute(session, statement, *args, **kwargs)
        if snapshot is None:
            snapshot = (await execute(session, statement, *args, **kwargs)).freeze()
        else:
            # Reproduce READ COMMITTED: the candidate came from the earlier
            # snapshot, but the account lock was taken after the first commit.
            await execute(session, select(m.accounts.c.id).where(
                m.accounts.c.id == connection["account_id"]).with_for_update(key_share=True))
        return snapshot()

    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "execute", same_candidate)
        claim = await dispatcher.claim_one(tenant)
        assert claim.message_id == message
        assert await dispatcher.claim_one(tenant) is None

    async with tenant_session(db_case.engine, tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == 1
        assert await session.scalar(select(m.outbox.c.claim_id).where(m.outbox.c.message_id == message)) == claim.claim_id


async def test_tenant_rls_and_composite_dispatch_connection_fk(db_case):
    case = db_case
    tenant, _, connection = await seed(case)
    other, _, foreign = await seed(case, demo=case.b, bot="9007199254740995")
    for scope, bot in ((tenant, BOT), (other, "9007199254740995")):
        worker = Worker(case.engine, case.settings, max_adapter=adapter(lambda request, bot=bot: receipt(request, bot_id=bot)))
        assert await worker.process_one(scope)
        async with tenant_session(case.engine, scope) as session:
            assert await session.scalar(select(func.count()).select_from(dm.owners)) == 1
            assert await session.scalar(select(func.count()).select_from(dm.rates)) == 1
    async with case.engine.connect() as conn:
        assert not (await conn.execute(select(dm.owners))).all()
        assert not (await conn.execute(select(dm.rates))).all()
    with pytest.raises(DBAPIError):
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.outbox).values(connection_id=foreign["id"]))


async def test_duplicate_result_preserves_first_applied_proof_and_charges_once(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.start_dispatch(claim)
    result = SendResult("provider_accepted", provider_message_id="accepted-once", occurred_at=utcnow())
    assert await dispatcher.record_result(claim, result)
    assert not await dispatcher.record_result(claim, result)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.quotas.c.committed)) == 1
        assert await session.scalar(select(func.count()).select_from(m.events)) == 1
        assert (await session.scalar(select(m.attempts.c.result_evidence)))["applied"] is True


async def test_preparation_retry_budget_is_bounded_without_external_effect(db_case):
    from messenger_platform_jobs.max_dispatch import MAX_PREPARATION_ATTEMPTS
    case = db_case
    tenant, _, _ = await seed(case)
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    for _ in range(MAX_PREPARATION_ATTEMPTS):
        assert await dispatcher.claim_one(tenant)
        async with tenant_session(case.engine, tenant) as session:
            await session.execute(update(m.outbox).values(claim_expires_at=utcnow() - timedelta(seconds=1)))
        assert await dispatcher.recover_one(tenant)
    assert await dispatcher.claim_one(tenant) is True
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.error_code)) == "pre_dispatch_attempt_budget_exhausted"
        assert await session.scalar(select(func.count()).select_from(m.attempts)) == MAX_PREPARATION_ATTEMPTS
        assert await session.scalar(select(m.usage.c.state)) == "released"


async def test_cancel_after_http_start_persists_unknown_and_propagates(db_case):
    case = db_case
    tenant, _, _ = await seed(case)
    dispatched = asyncio.Event()
    calls = []

    async def handler(request):
        calls.append(request)
        dispatched.set()
        await asyncio.Event().wait()

    worker = Worker(case.engine, case.settings, max_adapter=adapter(handler))
    processing = asyncio.create_task(worker.process_one(tenant))
    await asyncio.wait_for(dispatched.wait(), timeout=5)
    processing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await processing
    assert len(calls) == 1 and not await worker.process_one(tenant)
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(m.messages.c.status)) == "outcome_unknown"
        assert await session.scalar(select(m.usage.c.state)) == "reserved"
        assert await session.scalar(select(m.messages.c.error_code)) == "send_canceled_after_dispatch"


async def test_result_cooldown_prevents_burst_after_pause_before_actual_post(db_case):
    case = db_case
    tenant, _, connection = await seed(case)
    await seed(case, connection=connection, idem="next-after-paused-send")
    dispatcher = Worker(case.engine, case.settings, max_adapter=adapter(receipt)).max_dispatcher
    claim = await dispatcher.claim_one(tenant)
    assert await dispatcher.start_dispatch(claim)
    # Reproduce a process paused between committing started and dispatching.
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(update(dm.rates).values(last_started_at=utcnow() - timedelta(seconds=10)))
    before_result = utcnow()
    assert await dispatcher.record_result(claim, SendResult("provider_accepted",
        provider_message_id="delayed-accepted", occurred_at=utcnow()))
    async with tenant_session(case.engine, tenant) as session:
        assert await session.scalar(select(dm.rates.c.last_started_at)) >= before_result
        # Make the blocked budget deterministic rather than depend on machine speed.
        await session.execute(update(dm.rates).values(last_started_at=utcnow() + timedelta(seconds=10)))
    assert await dispatcher.claim_one(tenant) is None


async def test_uncertain_max_owner_does_not_starve_another_ready_max_account(db_case):
    case = db_case
    tenant, _, blocked_connection = await seed(case)
    worker = Worker(case.engine, case.settings, max_adapter=adapter(receipt))
    blocked = await worker.max_dispatcher.claim_one(tenant)
    assert await worker.max_dispatcher.start_dispatch(blocked)
    assert await worker.max_dispatcher.record_result(blocked, SendResult("outcome_unknown",
        error_code="provider_transport_uncertain"))
    await seed(case, connection=blocked_connection, idem="queued-behind-unknown")
    healthy = uuid4()
    async with tenant_session(case.engine, tenant) as session:
        await session.execute(insert(m.accounts).values(id=healthy, tenant_id=tenant, name="Synthetic healthy MAX",
            connector_type="simulator", status="connected"))
        from test_postgres import allocate_fixture_account
        await allocate_fixture_account(session, tenant, healthy)
        await session.execute(update(m.api_keys).values(account_ids=[blocked.account_id, healthy]))
    demo = {**case.a, "account_id": str(healthy)}
    _, healthy_message, _ = await seed(case, demo=demo, bot="9007199254740997", idem="healthy-max")
    # The previously created owner belongs to this worker and must still be
    # excluded because its effect is uncertain, irrespective of UUID sort order.
    claim = await worker.max_dispatcher.claim_one(tenant)
    assert claim and claim.account_id == healthy and claim.message_id == healthy_message

