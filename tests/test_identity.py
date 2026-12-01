import json
import os
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pyotp
import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.exc import DBAPIError

from messenger_platform_api import models as m, identity_models as im
from messenger_platform_api.db import make_engine, tenant_session
from messenger_platform_api.identity import assert_identity_role, digest
from messenger_platform_api.main import create_app
from messenger_platform_api.security import utcnow
from messenger_platform_jobs.worker import Worker
from test_postgres import db_case as _fixture, purge_fixture_tenants

db_case=_fixture
PASSWORD="Synthetic-password-for-tests-219!"
ORIGIN="http://127.0.0.1:5173"


@pytest.fixture
async def identity_case(db_case):
    url=os.getenv("TEST_IDENTITY_DATABASE_URL")
    if not url:
        pytest.skip("Dedicated PostgreSQL identity role required")
    engine=make_engine(url)
    async with engine.connect() as connection:
        await assert_identity_role(connection)
    mail=Path(__file__).resolve().parents[1]/"work"/"identity-test-mail"/str(uuid4())
    settings=replace(db_case.settings,identity_database_url=url,development_mail_dir=str(mail),public_origin=ORIGIN)
    app=create_app(settings,db_case.engine,engine)
    class Case:
        def __init__(self):
            self.users=[]
            self.tenants=[]
            self.engine=engine
            self.base=db_case
            self.settings=settings

        async def register(self,client):
            email=f"synthetic-{uuid4().hex}@example.com"
            result=await client.post("/v1/auth/register",json={"email":email,"password":PASSWORD})
            assert result.status_code==202
            assert "token" not in result.json()
            async with engine.connect() as connection:
                self.users.append(await connection.scalar(select(m.users.c.id).where(m.users.c.email==email)))
            token=next(json.loads(path.read_text())['token'] for path in mail.glob("*.json")
                       if json.loads(path.read_text())["recipient"]==email and json.loads(path.read_text())["purpose"]=="verify_email")
            result=await client.post("/v1/auth/verify-email",json={"token":token})
            assert result.status_code==200
            replay=await client.post("/v1/auth/verify-email",json={"token":token})
            assert replay.status_code==400
            return email

        async def login(self,client,email):
            response=await client.post("/v1/auth/login",json={"email":email,"password":PASSWORD})
            assert response.status_code==200
            assert "HttpOnly" in response.headers["set-cookie"] and "SameSite=strict" in response.headers["set-cookie"]
            client.headers["X-CSRF-Token"]=response.json()["csrf_token"]

        async def mfa(self,client):
            enrollment=await client.post("/v1/auth/mfa/enroll")
            assert enrollment.status_code==200
            totp=pyotp.parse_uri(enrollment.json()["provisioning_uri"])
            confirmed=await client.post("/v1/auth/mfa/confirm",json={"otp":totp.now()})
            assert confirmed.status_code==200
            client.headers["X-CSRF-Token"]=confirmed.json()["csrf_token"]
            return totp

        async def workspace(self,client,name="Synthetic workspace"):
            response=await client.post("/v1/workspaces",json={"name":name,"region":"local"})
            assert response.status_code==201
            tenant=response.json()["id"]
            self.tenants.append(UUID(tenant))
            client.headers["X-Workspace-ID"]=tenant
            return tenant

        async def account(self,client):
            response=await client.post("/v1/accounts",json={"name":"Synthetic account","connector_type":"simulator"})
            assert response.status_code==201
            account=response.json()["id"]
            response=await client.post(f"/v1/accounts/{account}/start")
            assert response.status_code==200
            return account

        def body(self,account):
            return {"account_id":account,"destination":{"chat_id":"identical-chat"},"content":{"type":"text","text":"Synthetic identity test"}}

    case=Case()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url=ORIGIN,
                                 headers={"Origin":ORIGIN}) as client:
        case.client=client
        try:
            yield case
        finally:
            async with db_case.admin.begin() as connection:
                await purge_fixture_tenants(connection, case.tenants)
                await connection.execute(delete(m.users).where(m.users.c.id.in_(case.users)))
                await connection.execute(delete(im.rates).where(im.rates.c.bucket==digest("ip:127.0.0.1")))
            await engine.dispose()


async def test_registration_session_csrf_mfa_and_two_workspaces(identity_case):
    case=identity_case
    client=case.client
    email=await case.register(client)
    bad=await client.post("/v1/auth/login",headers={"Origin":"https://attacker.example"},json={"email":email,"password":PASSWORD})
    assert bad.status_code==403
    await case.login(client,email)
    assert (await client.post("/v1/workspaces",json={"name":"Blocked owner","region":"local"})).status_code==403
    assert (await client.post("/v1/auth/mfa/enroll",headers={"X-CSRF-Token":"invalid"})).status_code==403
    previous_cookie=client.cookies.get("mp_dev_session")
    totp=await case.mfa(client)
    assert client.cookies.get("mp_dev_session")!=previous_cookie
    first=await case.workspace(client,"First")
    account=await case.account(client)
    second=await case.workspace(client,"Second")
    assert first!=second
    assert len((await client.get("/v1/workspaces")).json()["items"])==2
    assert (await client.get(f"/v1/accounts/{account}/capabilities")).status_code==404
    client.headers["X-Workspace-ID"]=first
    assert (await client.get(f"/v1/accounts/{account}/capabilities")).status_code==200
    # Same time-step OTP is a replay, including during a separate login.
    replay=await client.post("/v1/auth/login",json={"email":email,"password":PASSWORD,"otp":totp.now()})
    assert replay.status_code==401
    assert (await client.post("/v1/auth/logout")).status_code==204
    assert (await client.get("/v1/auth/me")).status_code==401


async def test_key_lifecycle_scopes_and_membership_revocation(identity_case):
    case=identity_case
    client=case.client
    await case.login(client,await case.register(client))
    await case.mfa(client)
    tenant=await case.workspace(client)
    account=await case.account(client)
    response=await client.post("/v1/api-keys",json={"label":"Restricted integration","account_ids":[account],
        "actions":["messages:send","messages:read","accounts:read"]})
    assert response.status_code==201
    key=response.json()
    listed=(await client.get("/v1/api-keys")).json()
    assert key["secret"] not in json.dumps(listed) and "verifier" not in json.dumps(listed)
    response=await client.post("/v1/messages",headers={"Authorization":"Bearer "+key["secret"],"Idempotency-Key":"once"},json=case.body(account))
    assert response.status_code==202
    rotated=await client.post(f"/v1/api-keys/{key['id']}/rotate")
    assert rotated.status_code==201
    assert (await client.get("/v1/accounts",headers={"Authorization":"Bearer "+key["secret"]})).status_code==401
    newkey=rotated.json()["secret"]
    assert (await client.get("/v1/accounts",headers={"Authorization":"Bearer "+newkey})).status_code==200
    # Revoke authorizing membership directly as a fixture; both cookie and key lose access.
    async with tenant_session(case.base.engine,UUID(tenant)) as session:
        await session.execute(update(m.memberships).values(revoked_at=utcnow()))
    assert (await client.get("/v1/accounts")).status_code==404
    assert (await client.get("/v1/accounts",headers={"Authorization":"Bearer "+newkey})).status_code==401
    await Worker(case.base.engine,case.settings).process_one(UUID(tenant))
    async with tenant_session(case.base.engine,UUID(tenant)) as session:
        assert await session.scalar(select(m.messages.c.status))=="failed"
        assert await session.scalar(select(m.quotas.c.reserved))==0


async def test_cookie_send_and_developer_cannot_escalate(identity_case):
    case=identity_case
    client=case.client
    await case.login(client,await case.register(client))
    await case.mfa(client)
    tenant=await case.workspace(client)
    account=await case.account(client)
    sent=await client.post("/v1/messages",headers={"Idempotency-Key":"operator"},json=case.body(account))
    assert sent.status_code==202
    await Worker(case.base.engine,case.settings).process_one(UUID(tenant))
    assert (await client.get("/v1/messages/"+sent.json()["message_id"])).json()["status"]=="provider_accepted"
    async with tenant_session(case.base.engine,UUID(tenant)) as session:
        await session.execute(update(m.memberships).values(role="developer",all_accounts=True))
    assert (await client.get("/v1/messages",params={"account_id":account})).status_code==403
    escalated=await client.post("/v1/api-keys",json={"label":"Escalation","account_ids":[account],"actions":["messages:read"]})
    assert escalated.status_code==403
    allowed=await client.post("/v1/api-keys",json={"label":"Scoped metadata","account_ids":[account],"actions":["accounts:read"]})
    assert allowed.status_code==201


async def test_password_reset_revokes_sessions_and_identity_role_cannot_read_messages(identity_case):
    case=identity_case
    client=case.client
    email=await case.register(client)
    await case.login(client,email)
    old_cookie=client.cookies.get("mp_dev_session")
    assert (await client.post("/v1/auth/password-reset",json={"email":email})).status_code==202
    token=next(json.loads(path.read_text())["token"] for path in Path(case.settings.development_mail_dir).glob("*.json")
               if json.loads(path.read_text())["purpose"]=="reset_password")
    response=await client.post("/v1/auth/password-reset/complete",json={"token":token,"password":PASSWORD+"changed"})
    assert response.status_code==200
    assert (await client.get("/v1/auth/me",headers={"Cookie":"mp_dev_session="+old_cookie})).status_code==401
    assert (await client.post("/v1/auth/password-reset/complete",json={"token":token,"password":PASSWORD})).status_code==400
    with pytest.raises(DBAPIError):
        async with case.engine.begin() as connection:
            await connection.execute(select(m.messages))
    with pytest.raises(DBAPIError):
        async with case.base.engine.begin() as connection:
            await connection.execute(select(im.credentials))
    async with case.engine.connect() as connection:
        assert (await connection.execute(text("SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=current_user"))).one()==(False,False)
