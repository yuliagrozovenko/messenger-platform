"""Cookie-only durable conversation control, fenced by scoped membership and CAS.

Controls do not alter message/outbox/provider state. A started send may already
have an external effect; takeover only changes this conversation's future policy.
"""
import hashlib
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import func, insert, or_, select, update

from . import conversation_models as cm, models as m
from .db import tenant_session
from .identity import current_user
from .permissions import membership_can


MANAGER_ROLES = frozenset({"owner", "admin", "supervisor"})
CONTROL_PERMISSIONS = {
    "claim": "conversations:claim", "release": "conversations:release",
    "assign": "conversations:assign", "takeover": "conversations:takeover",
    "resume-automation": "conversations:resume", "status": "conversations:status",
}


class ControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_control_version: StrictInt = Field(ge=1, le=2**63-2)


class AssignRequest(ControlRequest):
    assignee_membership_id: UUID | None


class StatusRequest(ControlRequest):
    status: Literal["open", "resolved"]


@dataclass(frozen=True)
class ControlActor:
    tenant_id: UUID
    user_id: UUID
    session_id: UUID
    membership_id: UUID


class ControlConflict(HTTPException):
    def __init__(self, code, conversation):
        super().__init__(409, code)
        self.conversation = conversation


def control_actions(auth, conversation, member=None):
    """Present available controls; service always checks live authority again."""
    if auth.key_id is not None:
        return []
    role = member["role"] if member is not None else auth.role
    membership_id = member["id"] if member is not None else getattr(auth, "membership_id", None)
    if role not in MANAGER_ROLES | {"operator"} or membership_id is None:
        return []
    if member is not None and not membership_can(member, "conversations:read", conversation["account_id"]):
        return []
    if conversation["account_id"] not in auth.account_ids:
        return []
    assignee, actions = conversation["assignee_membership_id"], []
    own = assignee == membership_id
    if assignee is None:
        actions.append("claim")
    if own:
        actions.append("release")
    if role in MANAGER_ROLES:
        actions.append("assign")
    if own and conversation["control_mode"] != "manual":
        actions.append("takeover")
    if (own or role in MANAGER_ROLES) and conversation["control_mode"] == "manual":
        actions.append("resume_automation")
    if own or role in MANAGER_ROLES:
        actions.append("resolve" if conversation["status"] == "open" else "reopen")
    return actions


def control_request_hash(action, body, actor):
    # A new cookie session for the same membership may recover a lost response.
    # Original session ID remains journal evidence, not a different intent.
    payload = {"action": action, "user_id": str(actor.user_id), "membership_id": str(actor.membership_id),
               "body": body.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def control_values(action, body, conversation, member, target=None):
    """Pure state transition; immutable replay is handled before this function."""
    own = conversation["assignee_membership_id"] == member["id"]
    manager = member["role"] in MANAGER_ROLES
    if action == "claim":
        if conversation["assignee_membership_id"] is not None:
            raise HTTPException(409, "ownership_conflict")
        return {"assignee_membership_id": member["id"]}
    if action == "release":
        if not own:
            raise HTTPException(409, "ownership_conflict")
        return {"assignee_membership_id": None}
    if action == "assign":
        if not manager:
            raise HTTPException(403, "action_not_allowed")
        if body.assignee_membership_id is not None and not membership_can(
                target, "messages:send", conversation["account_id"]):
            raise HTTPException(404, "assignee_not_found")
        return {"assignee_membership_id": body.assignee_membership_id}
    if action == "takeover":
        if not own:
            raise HTTPException(409, "ownership_conflict")
        return {"control_mode": "manual"}
    if action in ("resume-automation", "status"):
        if not own and not manager:
            raise HTTPException(409, "ownership_conflict")
        return {"control_mode": "shared"} if action == "resume-automation" else {"status": body.status}
    raise ValueError("unknown_control_action")


def _snapshot(conversation, auth, member):
    # Lazy import avoids a read-policy/control-policy module cycle.
    from .inbox import conversation_view
    return {"conversation": conversation_view(conversation, auth, member)}


class ConversationControlService:
    def __init__(self, engine):
        self.engine = engine

    async def _identity_check(self, request, actor, member):
        user = await current_user(request)
        if user["id"] != actor.user_id or user["session_id"] != actor.session_id:
            raise HTTPException(401, "session_invalid")
        if member["role"] == "owner" and not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")

    async def execute(self, request, auth, conversation_id, action, body, idempotency_key):
        if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
            raise HTTPException(403, "user_session_required")
        if not getattr(auth, "membership_id", None):
            raise HTTPException(404, "not_found")
        if action not in CONTROL_PERMISSIONS:
            raise ValueError("unknown_control_action")
        if not idempotency_key or len(idempotency_key) > 128 or not idempotency_key.isascii() or any(
                ord(value) < 33 or ord(value) > 126 for value in idempotency_key):
            raise HTTPException(400, "idempotency_key_required")
        actor = ControlActor(auth.tenant_id, auth.user_id, auth.session_id, auth.membership_id)
        request_hash = control_request_hash(action, body, actor)
        async with tenant_session(self.engine, auth.tenant_id) as session:
            located = (await session.execute(select(cm.conversations.c.account_id).where(
                cm.conversations.c.id == conversation_id))).first()
            if located is None:
                raise HTTPException(404, "not_found")
            account_id = located.account_id
            auth.require(CONTROL_PERMISSIONS[action], account_id)
            account = (await session.execute(select(m.accounts).where(m.accounts.c.id == account_id,
                m.accounts.c.tenant_id == auth.tenant_id).with_for_update())).mappings().first()
            if not account or account["status"] == "deleted":
                raise HTTPException(404, "not_found")
            conversation = (await session.execute(select(cm.conversations).where(
                cm.conversations.c.id == conversation_id, cm.conversations.c.account_id == account_id,
                cm.conversations.c.tenant_id == auth.tenant_id).with_for_update())).mappings().first()
            if not conversation:
                raise HTTPException(404, "not_found")
            # The stable membership lock order also covers assigning the actor.
            target_id = body.assignee_membership_id if action == "assign" else None
            member_ids = sorted({actor.membership_id} | ({target_id} if target_id else set()), key=str)
            members = (await session.execute(select(m.memberships).where(
                m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.id.in_(member_ids))
                .order_by(m.memberships.c.id).with_for_update(read=True))).mappings().all()
            by_id = {member["id"]: member for member in members}
            member = by_id.get(actor.membership_id)
            if not member or member["user_id"] != actor.user_id or not membership_can(
                    member, "conversations:read", account_id):
                raise HTTPException(404, "not_found")
            if not membership_can(member, CONTROL_PERMISSIONS[action], account_id):
                raise HTTPException(403, "action_not_allowed")
            # Original identity can revoke or expire while tenant locks wait.
            await self._identity_check(request, actor, member)
            replay = (await session.execute(select(cm.changes).where(
                cm.changes.c.tenant_id == auth.tenant_id, cm.changes.c.account_id == account_id,
                cm.changes.c.conversation_id == conversation_id,
                cm.changes.c.idempotency_key == idempotency_key))).mappings().first()
            if replay is not None:
                if (replay["actor_user_id"] != actor.user_id or replay["actor_membership_id"] != actor.membership_id
                        or replay["action"] != action.replace("-", "_") or replay["request_hash"] != request_hash):
                    raise ControlConflict("idempotency_conflict", _snapshot(conversation, auth, member)["conversation"])
                await self._identity_check(request, actor, member)
                return replay["response_snapshot"]
            if account["status"] in ("deleting", "suspended"):
                raise HTTPException(409, "account_state_conflict")
            if conversation["control_version"] != body.expected_control_version:
                raise ControlConflict("ownership_conflict", _snapshot(conversation, auth, member)["conversation"])
            try:
                values = control_values(action, body, conversation, member, by_id.get(target_id))
            except HTTPException as exc:
                if exc.status_code == 409:
                    raise ControlConflict(exc.detail, _snapshot(conversation, auth, member)["conversation"]) from None
                raise
            values["control_version"] = conversation["control_version"] + 1
            from .inbox_realtime import append_refresh, prepare_stream
            realtime = await prepare_stream(session, auth.tenant_id, account_id,
                synthetic=conversation["synthetic"])
            result = {**conversation, **values}
            response = _snapshot(result, auth, member)
            now = await session.scalar(select(func.clock_timestamp()))
            await session.execute(update(cm.conversations).where(cm.conversations.c.id == conversation_id)
                .values(**values))
            if values.get("status") == "resolved":
                from .inbox_snoozes import clear_snooze
                await clear_snooze(session, auth.tenant_id, account_id, conversation_id)
            if values.get("status") == "open":
                from .inbox_merges import end_merge
                from .inbox_transfers import end_transfer
                await end_merge(session, auth.tenant_id, account_id, conversation_id, "reopened")
                await end_transfer(session, auth.tenant_id, account_id, conversation_id, "reopened")
            await session.execute(insert(cm.changes).values(id=uuid4(), tenant_id=auth.tenant_id,
                account_id=account_id, conversation_id=conversation_id, control_version=result["control_version"],
                actor_user_id=actor.user_id, actor_membership_id=actor.membership_id, actor_session_id=actor.session_id,
                action=action.replace("-", "_"), idempotency_key=idempotency_key,
                request_hash=request_hash, response_snapshot=response,
                old_assignee_membership_id=conversation["assignee_membership_id"],
                new_assignee_membership_id=result["assignee_membership_id"],
                old_control_mode=conversation["control_mode"], new_control_mode=result["control_mode"],
                old_status=conversation["status"], new_status=result["status"], occurred_at=now,
                synthetic=conversation["synthetic"]))
            await session.execute(insert(m.audit).values(id=uuid4(), tenant_id=auth.tenant_id,
                actor_user_id=actor.user_id, action="conversation."+action.replace("-", "_"), object_id=conversation_id))
            await append_refresh(session, realtime, ("list", "thread", "attention", "presence"))
            # Journal/audit/FK writes can wait too. Failed authority rolls the
            # entire control and immutable intent back before acknowledgement.
            await self._identity_check(request, actor, member)
        # tenant_session commits before the response can acknowledge ownership.
        return response

    async def assignees(self, request, auth, account_id, *, after=None, limit=200):
        if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
            raise HTTPException(403, "user_session_required")
        auth.require("conversations:assign", account_id)
        if not getattr(auth, "membership_id", None):
            raise HTTPException(404, "not_found")
        actor = ControlActor(auth.tenant_id, auth.user_id, auth.session_id, auth.membership_id)
        async with tenant_session(self.engine, auth.tenant_id) as session:
            account = (await session.execute(select(m.accounts).where(m.accounts.c.id == account_id,
                m.accounts.c.tenant_id == auth.tenant_id).with_for_update(read=True))).mappings().first()
            if not account or account["status"] == "deleted":
                raise HTTPException(404, "not_found")
            # The roster uses the same scoped directory as personal assignment.
            candidates = select(m.memberships.c.id).where(
                m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.revoked_at.is_(None),
                m.memberships.c.role.in_(MANAGER_ROLES | {"operator"}),
                or_(m.memberships.c.all_accounts.is_(True), m.memberships.c.account_ids.contains([account_id])))
            if after is not None:
                candidates = candidates.where(m.memberships.c.id > after)
            identifiers = list((await session.execute(candidates.order_by(m.memberships.c.id).limit(limit + 1))).scalars())
            candidate_ids = identifiers[:limit]
            lock_ids = sorted(set(candidate_ids) | {actor.membership_id}, key=str)
            members = (await session.execute(select(m.memberships).where(m.memberships.c.tenant_id == auth.tenant_id,
                m.memberships.c.id.in_(lock_ids)).order_by(m.memberships.c.id).with_for_update(read=True))).mappings().all()
            member = next((item for item in members if item["id"] == actor.membership_id), None)
            if not member or member["user_id"] != actor.user_id or not membership_can(member, "conversations:read", account_id):
                raise HTTPException(404, "not_found")
            if not membership_can(member, "conversations:assign", account_id):
                raise HTTPException(403, "action_not_allowed")
            await self._identity_check(request, actor, member)
            items = [{"membership_id": str(item["id"]), "user_id": str(item["user_id"]), "role": item["role"]}
                     for item in members if item["id"] in candidate_ids and membership_can(item, "messages:send", account_id)]
            has_more = len(identifiers) > limit
            result = {"items": items, "has_more": has_more}
            if has_more:
                result["next_after"] = str(candidate_ids[-1])
            return result


def router(authenticate):
    routes = APIRouter(prefix="/v1/conversations/{conversation_id}", tags=["Conversation controls"])

    async def execute(request, auth, conversation_id, action, body, idempotency_key):
        if auth.key_id is not None or auth.user_id is None or auth.session_id is None:
            raise HTTPException(403, "user_session_required")
        auth.require(CONTROL_PERMISSIONS[action])
        await auth.session.rollback()
        try:
            return await ConversationControlService(request.app.state.engine).execute(
                request, auth, conversation_id, action, body, idempotency_key)
        except ControlConflict as exc:
            return JSONResponse(status_code=409, content={"error": {"code": exc.detail,
                "request_id": getattr(request.state, "request_id", "")}, "conversation": exc.conversation})

    @routes.post("/claim")
    async def claim(conversation_id: UUID, body: ControlRequest, request: Request,
                    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                    auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "claim", body, idempotency_key)

    @routes.post("/release")
    async def release(conversation_id: UUID, body: ControlRequest, request: Request,
                      idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                      auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "release", body, idempotency_key)

    @routes.post("/assign")
    async def assign(conversation_id: UUID, body: AssignRequest, request: Request,
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                     auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "assign", body, idempotency_key)

    @routes.post("/takeover")
    async def takeover(conversation_id: UUID, body: ControlRequest, request: Request,
                       idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                       auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "takeover", body, idempotency_key)

    @routes.post("/resume-automation")
    async def resume(conversation_id: UUID, body: ControlRequest, request: Request,
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                     auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "resume-automation", body, idempotency_key)

    @routes.patch("/status")
    async def status(conversation_id: UUID, body: StatusRequest, request: Request,
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
                     auth=Depends(authenticate)):
        return await execute(request, auth, conversation_id, "status", body, idempotency_key)

    result = APIRouter()
    result.include_router(routes)

    @result.get("/v1/accounts/{account_id}/inbox-assignees", tags=["Conversation controls"])
    async def assignees(account_id: UUID, request: Request, after: UUID | None = None,
                        limit: int = Query(200, ge=1, le=200), auth=Depends(authenticate)):
        if auth.key_id is not None:
            raise HTTPException(403, "user_session_required")
        auth.require("conversations:assign", account_id)
        await auth.session.rollback()
        return await ConversationControlService(request.app.state.engine).assignees(
            request, auth, account_id, after=after, limit=limit)

    return result
