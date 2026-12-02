import hashlib
import json
from datetime import timedelta
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert, select, update, text, func
from sqlalchemy.ext.asyncio import AsyncSession

from . import models as m
from . import billing_models as bm
from .billing_entitlements import (activate_account_slot, init_trial, lock_subscription,
    reconcile_membership_seat, release_account_slot, require_subscription, reserve_account_slot,
    SEAT_ROLES)
from .db import set_tenant
from .identity import current_user, identity_engine
from .permissions import ROLE_ACTIONS, KEY_ACTIONS, membership_can
from .security import create_api_key, utcnow
from .email_test import EMAIL, email_test_available
from .telegram_test import TELEGRAM_BOT, telegram_test_available


class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid")


class WorkspaceCreate(Strict):
    name: str=Field(min_length=1,max_length=100)
    region: Literal["local","ru","international"]


class AccountCreate(Strict):
    name: str=Field(min_length=1,max_length=100)
    connector_type: Literal["simulator","web_chat","telegram_bot_api","email","max_web","max_bot_api","whatsapp_web","whatsapp_cloud","max_open_client"]


class KeyCreate(Strict):
    label: str=Field(min_length=1,max_length=64)
    account_ids: list[UUID]=Field(min_length=1,max_length=1000)
    actions: list[str]=Field(min_length=1,max_length=32)
    expires_in_days: int=Field(default=30,ge=1,le=365)


class MembershipUpdate(Strict):
    role: Literal["owner","admin","developer","supervisor","operator","billing_viewer"]
    all_accounts: bool=False
    account_ids: list[UUID]=Field(default_factory=list,max_length=1000)
    revoked: bool=False


async def record(auth,action,object_id):
    await auth.session.execute(insert(m.audit).values(id=uuid4(),tenant_id=auth.tenant_id,
        actor_key_id=auth.key_id,actor_user_id=auth.user_id,action=action,object_id=object_id))


async def membership_administrator(auth):
    auth.require("memberships:write")
    if auth.key_id is not None:
        raise HTTPException(403,"user_session_required")
    # Serialize workspace mutations without blocking tenant FK KEY SHARE
    # checks from a sender/finalizer that already holds the billing guard.
    await auth.session.execute(select(m.workspaces.c.id).with_for_update(key_share=True))
    actor=(await auth.session.execute(select(m.memberships).where(m.memberships.c.user_id==auth.user_id,
        m.memberships.c.revoked_at.is_(None)).with_for_update(read=True))).mappings().first()
    if not actor or not (actor["role"]=="owner" or (actor["role"]=="admin" and actor["all_accounts"])):
        raise HTTPException(403,"workspace_admin_required")
    if actor["role"]=="owner" and not auth.mfa_verified:
        raise HTTPException(403,"mfa_required")
    return actor


async def management_deadlines(auth, request, key, member):
    """Original cookie/key deadline after every guard wait and before commit."""
    now = await auth.session.scalar(select(func.clock_timestamp()))
    if key is not None:
        if key["revoked_at"] or key["expires_at"] <= now:
            raise HTTPException(401, "invalid_api_key")
    else:
        current = await current_user(request)
        if current["id"] != auth.user_id or current["session_id"] != auth.session_id:
            raise HTTPException(401, "session_invalid")
        if member is None:
            raise HTTPException(403, "action_not_allowed")
        if member["role"] == "owner" and not current["mfa_verified"]:
            raise HTTPException(403, "mfa_required")
        now = await auth.session.scalar(select(func.clock_timestamp()))
    return now


async def revalidate_management_access(auth, request, action, account_id=None):
    auth.require(action, account_id)
    key, member, user_id = None, None, auth.user_id
    if auth.key_id is not None:
        key = (await auth.session.execute(select(m.api_keys).where(m.api_keys.c.id == auth.key_id)
            .with_for_update(read=True))).mappings().first()
        if key is None or key["revoked_at"]:
            raise HTTPException(401, "invalid_api_key")
        if action not in key["actions"]:
            raise HTTPException(403, "action_not_allowed")
        if account_id is not None and account_id not in key["account_ids"]:
            raise HTTPException(404, "not_found")
        user_id = key["created_by_user_id"]
    if user_id is not None:
        member = (await auth.session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.user_id == user_id)
            .with_for_update(read=True))).mappings().first()
        if key is not None and (member is None or member["revoked_at"]):
            raise HTTPException(401, "invalid_api_key")
        if member and account_id is not None and not member["all_accounts"] and account_id not in member["account_ids"]:
            raise HTTPException(404, "not_found")
        if not membership_can(member, action, account_id):
            raise HTTPException(403, "action_not_allowed")
        auth.membership_id, auth.role, auth.all_accounts = member["id"], member["role"], member["all_accounts"]
    await management_deadlines(auth, request, key, member)
    return key, member


def account_create_hash(body, auth):
    payload = {"name": body.name, "connector_type": body.connector_type,
        "user_id": str(auth.user_id) if auth.user_id else None,
        "membership_id": str(auth.membership_id) if auth.membership_id else None,
        "key_id": str(auth.key_id) if auth.key_id else None}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def router(authenticate):
    routes=APIRouter(prefix="/v1",tags=["Workspace management"])

    @routes.get("/workspaces")
    async def workspaces(request:Request,user=Depends(current_user)):
        async with AsyncSession(request.app.state.engine) as session:
            await session.execute(text("SELECT set_config('app.user_id',:user,true)"),{"user":str(user["id"])})
            rows=(await session.execute(select(m.workspaces.c.id,m.workspaces.c.name,m.workspaces.c.region,
                m.memberships.c.role).join(m.memberships,m.memberships.c.tenant_id==m.workspaces.c.id)
                .where(m.memberships.c.user_id==user["id"],m.memberships.c.revoked_at.is_(None)))).mappings().all()
        return {"items":[dict(row) for row in rows]}

    @routes.post("/workspaces",status_code=201)
    async def create_workspace(body:WorkspaceCreate,request:Request,user=Depends(current_user)):
        if not user["mfa_verified"]:
            raise HTTPException(403,"mfa_required")
        if body.region!=request.app.state.settings.deployment_region:
            raise HTTPException(409,"region_not_available")
        tenant_id=uuid4()
        async with AsyncSession(request.app.state.engine) as session,session.begin():
            await session.execute(text("SELECT set_config('app.user_id',:user,true)"),{"user":str(user["id"])})
            await set_tenant(session,tenant_id)
            await session.execute(insert(m.workspaces).values(id=tenant_id,name=body.name,region=body.region,created_by_user_id=user["id"]))
            owner_id = uuid4()
            await session.execute(insert(m.memberships).values(id=owner_id,tenant_id=tenant_id,user_id=user["id"],role="owner",all_accounts=True))
            await init_trial(session, tenant_id, owner_id)
            await session.execute(insert(m.worker_assignments).values(tenant_id=tenant_id,worker_group=request.app.state.settings.worker_group))
            await session.execute(insert(m.audit).values(id=uuid4(),tenant_id=tenant_id,actor_user_id=user["id"],action="workspace.created",object_id=tenant_id))
            current = await current_user(request)
            if current["id"] != user["id"] or current["session_id"] != user["session_id"]:
                raise HTTPException(401, "session_invalid")
            if not current["mfa_verified"]:
                raise HTTPException(403, "mfa_required")
        return {"id":str(tenant_id),"name":body.name,"region":body.region}

    @routes.get("/roles")
    async def roles(auth=Depends(authenticate)):
        auth.require("memberships:read")
        return {"items":[{"role":role,"actions":sorted(actions)} for role,actions in ROLE_ACTIONS.items()]}

    @routes.post("/accounts",status_code=201)
    async def create_account(body:AccountCreate,request:Request,
            idempotency_key:str|None=Header(default=None,alias="Idempotency-Key"),auth=Depends(authenticate)):
        auth.require("accounts:create")
        if idempotency_key is not None and (not 1 <= len(idempotency_key) <= 128 or not idempotency_key.isascii()
                or any(ord(character) < 33 or ord(character) > 126 for character in idempotency_key)):
            raise HTTPException(400, "invalid_idempotency_key")
        # Workspace admission serializes concurrent new objects before the guard.
        await auth.session.execute(select(m.workspaces.c.id).with_for_update(key_share=True))
        key, member = await revalidate_management_access(auth, request, "accounts:create")
        request_hash = account_create_hash(body, auth)
        operation_key = idempotency_key or "internal-" + uuid4().hex
        replay = (await auth.session.execute(select(bm.changes).where(
            bm.changes.c.action == "account.created", bm.changes.c.idempotency_key == operation_key))).mappings().first()
        if replay is not None:
            if (replay["request_hash"] != request_hash or replay["actor_user_id"] != auth.user_id
                    or replay["actor_key_id"] != auth.key_id or replay["actor_membership_id"] != auth.membership_id):
                raise HTTPException(409, "idempotency_conflict")
            await management_deadlines(auth, request, key, member)
            return replay["response_snapshot"]
        if ((body.connector_type == TELEGRAM_BOT and not telegram_test_available(request.app.state.settings))
                or (body.connector_type == EMAIL and not email_test_available(request.app.state.settings))):
            raise HTTPException(409, "capability_not_supported")
        subscription, period, now = await lock_subscription(auth.session, auth.tenant_id)
        now = await management_deadlines(auth, request, key, member)
        require_subscription(subscription, period, now)
        # All accounts require explicit start; no provider identity is fabricated.
        account_id=uuid4()
        await auth.session.execute(insert(m.accounts).values(id=account_id,tenant_id=auth.tenant_id,
            name=body.name,connector_type=body.connector_type,status="created"))
        await reserve_account_slot(auth.session, subscription, account_id, now)
        await record(auth,"account.created",account_id)
        value = {"id":str(account_id),"name":body.name,"connector_type":body.connector_type,"status":"created"}
        await auth.session.execute(insert(bm.changes).values(id=uuid4(), tenant_id=auth.tenant_id,
            subscription_id=subscription["id"], control_version=subscription["control_version"],
            actor_user_id=auth.user_id, actor_membership_id=auth.membership_id,
            actor_session_id=auth.session_id, actor_key_id=auth.key_id, action="account.created",
            idempotency_key=operation_key, request_hash=request_hash, response_snapshot=value,
            occurred_at=now, synthetic=True))
        require_subscription(subscription, period, await management_deadlines(auth, request, key, member))
        await auth.session.commit()
        return value

    @routes.post("/accounts/{account_id}/{operation}")
    async def lifecycle(account_id:UUID,operation:Literal["start","stop","restart","deallocate"],
            request:Request,auth=Depends(authenticate)):
        auth.require("accounts:connect",account_id)
        account=(await auth.session.execute(select(m.accounts).where(m.accounts.c.id==account_id).with_for_update())).mappings().first()
        if not account:
            raise HTTPException(404,"not_found")
        if account["connector_type"] not in {"simulator", "web_chat", TELEGRAM_BOT, EMAIL}:
            raise HTTPException(409,"capability_not_supported")
        if operation in {"start", "restart"} and (
                (account["connector_type"] == TELEGRAM_BOT and not telegram_test_available(request.app.state.settings))
                or (account["connector_type"] == EMAIL and not email_test_available(request.app.state.settings))):
            raise HTTPException(409,"capability_not_supported")
        if account["status"] in ("deleted","deleting","suspended"):
            raise HTTPException(409,"account_state_conflict")
        key, member = await revalidate_management_access(auth, request, "accounts:connect", account_id)
        from .inbox_realtime import append_refresh, prepare_stream
        from .web_chat import web_chat_synthetic
        synthetic = account["connector_type"] in {"simulator", TELEGRAM_BOT, EMAIL} or web_chat_synthetic(request.app.state.settings)
        realtime = await prepare_stream(auth.session, auth.tenant_id, account_id, synthetic=synthetic)
        subscription, period, now = await lock_subscription(auth.session, auth.tenant_id)
        now = await management_deadlines(auth, request, key, member)
        if operation not in {"stop", "deallocate"}:
            require_subscription(subscription, period, now)
            await activate_account_slot(auth.session, subscription, account_id, now)
        elif operation == "deallocate":
            await release_account_slot(auth.session, subscription, account_id, now)
        status="disconnected" if operation in {"stop", "deallocate"} else "connected"
        # Stop/restart fence any claimed-but-not-executed command; accepted idempotency remains.
        generation=account["generation"]+(1 if operation in ("stop","restart","deallocate") or account["status"]!="connected" else 0)
        await auth.session.execute(update(m.accounts).where(m.accounts.c.id==account_id).values(status=status,generation=generation))
        await record(auth,"account."+operation,account_id)
        await append_refresh(auth.session, realtime, ("list", "thread", "attention", "presence"))
        now = await management_deadlines(auth, request, key, member)
        if operation not in {"stop", "deallocate"}:
            require_subscription(subscription, period, now)
        await auth.session.commit()
        return {"account_id":str(account_id),"status":status,"generation":generation,"synthetic":synthetic}

    @routes.get("/api-keys")
    async def list_keys(auth=Depends(authenticate)):
        auth.require("keys:read")
        # Restricted callers cannot enumerate broader keys or their account scopes.
        rows=(await auth.session.execute(select(m.api_keys))).mappings().all()
        items=[]
        for row in rows:
            if not set(row["account_ids"]).issubset(auth.account_ids) or not set(row["actions"]).issubset(auth.actions):
                continue
            items.append({k:row[k] for k in ("id","prefix","label","account_ids","actions","expires_at","revoked_at","last_used_at")})
        return {"items":items}

    async def mint_key(auth,body,*,expires_at=None):
        auth.require("keys:write")
        if auth.key_id is not None:
            raise HTTPException(403,"user_session_required")
        actions=set(body.actions)
        accounts=set(body.account_ids)
        if not actions.issubset(KEY_ACTIONS) or not actions.issubset(auth.actions):
            raise HTTPException(403,"key_scope_escalation")
        if not accounts.issubset(auth.account_ids):
            raise HTTPException(404,"not_found")
        found=set((await auth.session.execute(select(m.accounts.c.id).where(m.accounts.c.id.in_(accounts)))).scalars())
        if found!=accounts:
            raise HTTPException(404,"not_found")
        key_id=uuid4()
        token,verifier=create_api_key(auth.tenant_id,key_id)
        expires_at=expires_at or utcnow()+timedelta(days=body.expires_in_days)
        await auth.session.execute(insert(m.api_keys).values(id=key_id,tenant_id=auth.tenant_id,
            created_by_user_id=auth.user_id,label=body.label,prefix=key_id.hex[:12],verifier=verifier,
            account_ids=sorted(accounts),actions=sorted(actions),expires_at=expires_at))
        await record(auth,"api_key.created",key_id)
        return {"id":str(key_id),"secret":token,"expires_at":expires_at,"shown_once":True}

    @routes.post("/api-keys",status_code=201)
    async def new_key(body:KeyCreate,auth=Depends(authenticate)):
        value=await mint_key(auth,body)
        await auth.session.commit()
        return value

    async def managed_key(auth,key_id):
        auth.require("keys:write")
        if auth.key_id is not None:
            raise HTTPException(403,"user_session_required")
        row=(await auth.session.execute(select(m.api_keys).where(m.api_keys.c.id==key_id).with_for_update())).mappings().first()
        if not row or not set(row["account_ids"]).issubset(auth.account_ids):
            raise HTTPException(404,"not_found")
        if not set(row["actions"]).issubset(auth.actions):
            raise HTTPException(403,"key_scope_escalation")
        return row

    @routes.delete("/api-keys/{key_id}",status_code=204)
    async def revoke_key(key_id:UUID,auth=Depends(authenticate)):
        await managed_key(auth,key_id)
        await auth.session.execute(update(m.api_keys).where(m.api_keys.c.id==key_id).values(revoked_at=utcnow()))
        await record(auth,"api_key.revoked",key_id)
        await auth.session.commit()

    @routes.post("/api-keys/{key_id}/rotate",status_code=201)
    async def rotate_key(key_id:UUID,auth=Depends(authenticate)):
        row=await managed_key(auth,key_id)
        if row["revoked_at"] or row["expires_at"]<=utcnow():
            raise HTTPException(409,"key_inactive")
        body=KeyCreate(label=row["label"],account_ids=row["account_ids"],actions=row["actions"],
                       expires_in_days=max(1,min(365,(row["expires_at"]-utcnow()).days)))
        value=await mint_key(auth,body,expires_at=row["expires_at"])
        await auth.session.execute(update(m.api_keys).where(m.api_keys.c.id==key_id).values(revoked_at=utcnow()))
        await record(auth,"api_key.rotated",key_id)
        await auth.session.commit()
        return value

    @routes.get("/memberships")
    async def list_memberships(request: Request, auth=Depends(authenticate)):
        """List memberships of the selected workspace.

        User sessions receive viewer membership, role, and management eligibility.
        Verified workspace owners and workspace-wide administrators also receive
        member email addresses. Scoped administrators and API keys receive no email addresses.
        """
        auth.require("memberships:read")
        rows = (await auth.session.execute(select(m.memberships)
            .where(m.memberships.c.tenant_id == auth.tenant_id)
            .order_by(m.memberships.c.id))).mappings().all()
        items = [dict(row) for row in rows]
        if auth.key_id is not None:
            return {"items": items}
        can_manage = (auth.role == "owner" and auth.mfa_verified
                      or auth.role == "admin" and auth.all_accounts)
        if can_manage and items:
            user_ids = [item["user_id"] for item in items]
            async with identity_engine(request).connect() as connection:
                addresses = dict((await connection.execute(select(m.users.c.id, m.users.c.email)
                    .where(m.users.c.id.in_(user_ids)))).all())
            for item in items:
                item["email"] = addresses.get(item["user_id"])
        return {"items": items, "viewer": {
            "membership_id": auth.membership_id, "role": auth.role, "can_manage": can_manage}}

    @routes.patch("/memberships/{membership_id}")
    async def update_membership(membership_id:UUID,body:MembershipUpdate,request:Request,auth=Depends(authenticate)):
        # Recheck after the workspace lock: another administrator may have changed
        # this membership while the request was waiting. Restricted administrators
        # cannot grant workspace-wide access, including to themselves.
        actor=await membership_administrator(auth)
        await management_deadlines(auth, request, None, actor)
        row=(await auth.session.execute(select(m.memberships).where(m.memberships.c.id==membership_id)
            .with_for_update())).mappings().first()
        if not row:
            raise HTTPException(404,"not_found")
        if (row["role"]=="owner" or body.role=="owner") and actor["role"]!="owner":
            raise HTTPException(403,"owner_required")
        if row["role"]=="owner" and (body.revoked or body.role!="owner"):
            count=await auth.session.scalar(select(func.count()).select_from(m.memberships).where(m.memberships.c.role=="owner",m.memberships.c.revoked_at.is_(None)))
            if count<=1:
                raise HTTPException(409,"last_owner_required")
        accounts=set(body.account_ids)
        found=set((await auth.session.execute(select(m.accounts.c.id).where(m.accounts.c.id.in_(accounts)))).scalars())
        if found!=accounts:
            raise HTTPException(404,"not_found")
        if body.all_accounts and body.role in ("operator","supervisor"):
            raise HTTPException(422,"explicit_account_scopes_required")
        subscription, period, now = await lock_subscription(auth.session, auth.tenant_id)
        now = await management_deadlines(auth, request, None, actor)
        grows_seats = body.role in SEAT_ROLES and not body.revoked and (row["revoked_at"] is not None or row["role"] not in SEAT_ROLES)
        if grows_seats:
            require_subscription(subscription, period, now)
        await reconcile_membership_seat(auth.session, subscription, membership_id, body.role, body.revoked, now)
        await auth.session.execute(update(m.memberships).where(m.memberships.c.id==membership_id).values(
            role=body.role,all_accounts=body.all_accounts,account_ids=body.account_ids,revoked_at=utcnow() if body.revoked else None,
            access_generation=row["access_generation"] + int(row["revoked_at"] is not None and not body.revoked)))
        await record(auth,"membership.updated",membership_id)
        now = await management_deadlines(auth, request, None, actor)
        if grows_seats:
            require_subscription(subscription, period, now)
        await auth.session.commit()
        return {"id":str(membership_id),"revoked":body.revoked,"role":body.role}

    return routes
