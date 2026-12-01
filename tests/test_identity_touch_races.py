"""A session touch cannot revive authority read before a real identity-row wait."""
import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from messenger_platform_api import identity_models as im
from test_identity import identity_case as _identity_fixture
from test_postgres import db_case as _database_fixture
from test_send_authorization_races import drain, sender, sender_context, wait_for_owned_lock

identity_case = _identity_fixture
db_case = _database_fixture


@pytest.mark.parametrize("change", ["revocation", "absolute_expiry", "inactivity"])
async def test_current_user_rechecks_session_after_actual_identity_touch_wait(identity_case, monkeypatch, change):
    case = identity_case
    email = await case.register(case.client)
    await case.login(case.client, email)
    session_id = UUID((await case.client.get('/v1/auth/me')).json()['session_id'])
    async with case.engine.connect() as connection:
        before = dict((await connection.execute(select(im.sessions).where(im.sessions.c.id == session_id))).mappings().one())
    waiting, backend = asyncio.Event(), {}
    original = AsyncConnection.execute

    async def observed(connection, statement, *args, **kwargs):
        sql = str(statement)
        # The old implementation reads an unlocked snapshot and waits at UPDATE;
        # the fixed implementation waits at SELECT FOR UPDATE. Observe either,
        # then prove that this backend is blocked by our exact transaction.
        target = sql.startswith(('SELECT user_sessions.', 'UPDATE user_sessions '))
        if sender_context.get() and target and not waiting.is_set():
            backend['pid'] = (await original(connection, text('SELECT pg_backend_pid()'))).scalar_one()
            waiting.set()
        return await original(connection, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncConnection, 'execute', observed)
    pending = None
    try:
        async with case.engine.begin() as blocker:
            blocker_pid = await blocker.scalar(text('SELECT pg_backend_pid()'))
            now = await blocker.scalar(select(func.clock_timestamp()))
            values = {'revoked_at': now} if change == 'revocation' else (
                {'expires_at': now - timedelta(seconds=1)} if change == 'absolute_expiry' else
                {'last_seen_at': now - timedelta(minutes=31)})
            await blocker.execute(update(im.sessions).where(im.sessions.c.id == session_id).values(**values))
            pending = asyncio.create_task(sender(case.client.get('/v1/auth/me')))
            await wait_for_owned_lock(case.base.admin, waiting, backend, blocker_pid)
        response = await asyncio.wait_for(pending, 5)
        assert response.status_code == 401
        assert response.json()['error']['code'] == 'session_invalid'
        async with case.engine.connect() as connection:
            after = dict((await connection.execute(select(im.sessions).where(im.sessions.c.id == session_id))).mappings().one())
        assert after == {**before, **values}
    finally:
        if pending is not None:
            await drain(pending)
