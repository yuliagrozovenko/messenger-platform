"""Durable thread identity and scoped inbox reads; never provider read receipts."""
import base64
import json
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator
from sqlalchemy import and_, func, insert, literal_column, or_, select, text, tuple_, update

from . import conversation_models as cm, models as m
from .email_test import EMAIL, email_reply_ready, email_thread_contexts
from .identity import current_user
from .permissions import ROLE_ACTIONS, membership_can

AUTO_REPLY_ORIGIN = "automation"
CAMPAIGN_ORIGIN = "campaign"


async def ensure_conversation(session, *, tenant_id, account_id, destination_kind,
                              destination_id, synthetic, authenticated_incoming=False):
    """Caller owns the account mutex; every writer uses this identity boundary."""
    row = (await session.execute(select(cm.conversations).where(
        cm.conversations.c.account_id == account_id,
        cm.conversations.c.destination_kind == destination_kind,
        cm.conversations.c.destination_id == destination_id)
        .with_for_update(key_share=True))).mappings().first()
    contact_id = row["primary_contact_id"] if row else None
    if destination_kind == "user":
        contact = (await session.execute(select(cm.contacts).where(
            cm.contacts.c.account_id == account_id, cm.contacts.c.provider_user_id == destination_id)
            .with_for_update(key_share=True))).mappings().first()
        evidence = "authenticated_incoming" if authenticated_incoming else "requested_destination"
        if contact is None:
            contact_id = uuid4()
            await session.execute(insert(cm.contacts).values(id=contact_id, tenant_id=tenant_id,
                account_id=account_id, provider_user_id=destination_id, identity_evidence=evidence,
                synthetic=synthetic))
        else:
            contact_id = contact["id"]
            if authenticated_incoming and contact["identity_evidence"] != evidence:
                await session.execute(update(cm.contacts).where(cm.contacts.c.id == contact_id)
                    .values(identity_evidence=evidence))
    if row is None:
        row = (await session.execute(insert(cm.conversations).values(id=uuid4(), tenant_id=tenant_id,
            account_id=account_id, destination_kind=destination_kind, destination_id=destination_id,
            primary_contact_id=contact_id, synthetic=synthetic)
            .returning(cm.conversations))).mappings().one()
    return row


async def allocate_message_link(session, conversation, *, source="live", direction="outbound", incoming_text=None,
                                reopen_resolved=False):
    """Increment only for a new persisted message; replay/dedup/status never call."""
    values = {"next_sequence": cm.conversations.c.next_sequence + 1}
    if source == "live":
        values.update(last_live_sequence=cm.conversations.c.next_sequence + 1,
            last_activity_at=func.greatest(cm.conversations.c.last_activity_at, func.clock_timestamp()))
        if direction == "inbound":
            values.update(last_inbound_live_sequence=cm.conversations.c.next_sequence + 1,
                attention_version=cm.conversations.c.attention_version + 1)
            if conversation["status"] == "resolved":
                from .inbox_merges import end_merge
                from .inbox_transfers import end_transfer
                scope = (session, conversation["tenant_id"], conversation["account_id"], conversation["id"], "incoming")
                if await end_merge(*scope) or await end_transfer(*scope) or reopen_resolved:
                    values.update(status="open", control_version=cm.conversations.c.control_version + 1)
    row = (await session.execute(update(cm.conversations).where(
        cm.conversations.c.id == conversation["id"]).values(**values)
        .returning(cm.conversations))).mappings().one()
    if source == "live" and direction == "inbound":
        if conversation["last_inbound_live_sequence"] == 0:
            from .inbox_sla import start_first_reply_clock
            if incoming_text is not None:
                from .inbox_rules import apply_routing_rule
                await apply_routing_rule(session, row, incoming_text)
            await start_first_reply_clock(session, row)
        from .inbox_auto_routing import route_live_incoming
        await route_live_incoming(session, row)
    return {"conversation_id": row["id"], "conversation_sequence": row["next_sequence"],
        "reply_covers_incoming_sequence": row["last_inbound_live_sequence"]
            if direction == "outbound" and source == "live" else None}


async def advance_answered_attention(session, message, status):
    """Only call after verified provider success with the account/thread locked.

    Coverage was frozen at admission. A later incoming message remains pending,
    and duplicate/late evidence cannot increment the attention version twice.
    """
    coverage = message.get("reply_covers_incoming_sequence")
    if (status not in {"provider_accepted", "delivered", "read"} or coverage is None
            or message["direction"] != "outbound" or message["source"] != "live"):
        return False
    result = await session.execute(update(cm.conversations).where(
        cm.conversations.c.tenant_id == message["tenant_id"],
        cm.conversations.c.account_id == message["account_id"],
        cm.conversations.c.id == message["conversation_id"],
        cm.conversations.c.last_answered_inbound_sequence < coverage).values(
            last_answered_inbound_sequence=coverage, attention_version=cm.conversations.c.attention_version + 1))
    from .inbox_sla import confirm_first_reply
    await confirm_first_reply(session, message)
    return bool(result.rowcount)


async def lock_message_conversation(session, message):
    """Account must be locked first, before connection/outbox/message locks."""
    return (await session.execute(select(cm.conversations).where(
        cm.conversations.c.id == message["conversation_id"],
        cm.conversations.c.account_id == message["account_id"])
        .with_for_update(key_share=True))).mappings().one()


def send_policy_error(conversation, *, actor_origin, membership_id=None,
                      expected_version=None, role=None):
    if actor_origin in {"integration", AUTO_REPLY_ORIGIN, CAMPAIGN_ORIGIN}:
        if conversation["control_mode"] == "manual":
            return "automation_paused"
    else:
        if expected_version is not None and expected_version != conversation["control_version"]:
            return "ownership_conflict"
        assignee = conversation["assignee_membership_id"]
        if (assignee is not None and assignee != membership_id) or (
                conversation["control_mode"] == "manual" and assignee != membership_id):
            return "ownership_conflict"
        if assignee is None and role == "operator":
            return "assignment_required"
    if conversation["status"] == "resolved":
        return "conversation_resolved"
    return None


async def dispatch_policy_error(session, message, conversation):
    """Recheck before possible I/O; a started send keeps its real result."""
    member = None
    if message["actor_origin"] == "operator" and message["actor_user_id"] is not None:
        member = (await session.execute(select(m.memberships).where(
            m.memberships.c.user_id == message["actor_user_id"],
            m.memberships.c.tenant_id == message["tenant_id"]).with_for_update(read=True))).mappings().first()
        if not membership_can(member, "messages:send", message["account_id"]):
            return "authorization_revoked"
        if message["actor_membership_id"] is not None and message["actor_membership_id"] != member["id"]:
            return "authorization_revoked"
    return send_policy_error(conversation, actor_origin=message["actor_origin"],
        membership_id=member["id"] if member else None,
        expected_version=message["conversation_control_version"], role=member["role"] if member else None)


def conversation_view(row, auth, member=None):
    from .inbox_control import control_actions
    actions = control_actions(auth, row, member) if auth.key_id is None else []
    origin = "operator" if auth.key_id is None else "integration"
    if auth.key_id is None and "messages:send" in auth.actions and send_policy_error(row, actor_origin=origin,
            membership_id=member["id"] if member else auth.membership_id,
            role=member["role"] if member else auth.role) is None:
        actions = [*actions, "reply"]
    if (auth.key_id is None and "inbox:write" in getattr(auth, "actions", [])
            and (auth.role in {"owner", "admin", "supervisor"}
                or row["assignee_membership_id"] == auth.membership_id)):
        actions = [*actions, "set_labels"]
    return {"id": str(row["id"]), "account_id": str(row["account_id"]),
        "destination": {"kind": row["destination_kind"], "id": row["destination_id"]},
        "primary_contact_id": str(row["primary_contact_id"]) if row["primary_contact_id"] else None,
        "assignee_membership_id": str(row["assignee_membership_id"]) if row["assignee_membership_id"] else None,
        "status": row["status"], "control_mode": row["control_mode"],
        "control_version": row["control_version"], "history_only": row["last_live_sequence"] == 0,
        "last_activity_at": row["last_activity_at"].isoformat() if row["last_activity_at"] else None,
        "created_at": row["created_at"].isoformat(), "synthetic": row["synthetic"],
        "allowed_actions": actions}


def contact_view(row):
    return {"id": str(row["id"]), "account_id": str(row["account_id"]),
        "provider_user_id": row["provider_user_id"], "identity_evidence": row["identity_evidence"],
        "synthetic": row["synthetic"], "created_at": row["created_at"].isoformat()}


async def revalidate_read(auth, request, account_id=None, *, action="messages:read"):
    """Hold IAM SHARE locks and re-read the original identity after waits."""
    auth.require(action, account_id)
    key, member, user_id = None, None, auth.user_id
    if auth.key_id is not None:
        key = (await auth.session.execute(select(m.api_keys).where(m.api_keys.c.id == auth.key_id)
            .with_for_update(read=True))).mappings().first()
        if key is None or key["revoked_at"] or action not in key["actions"]:
            raise HTTPException(401, "invalid_api_key")
        user_id = key["created_by_user_id"]
    if user_id is not None:
        member = (await auth.session.execute(select(m.memberships).where(
            m.memberships.c.tenant_id == auth.tenant_id, m.memberships.c.user_id == user_id)
            .with_for_update(read=True))).mappings().first()
        if key is not None and (member is None or member["revoked_at"]):
            raise HTTPException(401, "invalid_api_key")
        if not membership_can(member, action):
            raise HTTPException(403, "action_not_allowed")
        if (auth.key_id is None and action.startswith("inbox:")
                and member["access_generation"] != getattr(auth, "membership_generation", 1)):
            raise HTTPException(404, "not_found")
        auth.membership_id, auth.role = member["id"], member["role"]
        allowed = auth.account_ids if member["all_accounts"] else member["account_ids"]
        auth.account_ids = list(set(auth.account_ids) & set(allowed))
        auth.actions = list(set(auth.actions) & ROLE_ACTIONS.get(member["role"], set()))
    if key is not None:
        auth.account_ids = list(set(auth.account_ids) & set(key["account_ids"]))
    if account_id is not None and account_id not in auth.account_ids:
        raise HTTPException(404, "not_found")
    await read_deadlines(auth, request, key, member)
    return key, member


async def read_deadlines(auth, request, key, member):
    now = await auth.session.scalar(select(func.clock_timestamp()))
    if key is not None:
        if key["expires_at"] <= now:
            raise HTTPException(401, "invalid_api_key")
    else:
        user = await current_user(request)
        if user["id"] != auth.user_id or user["session_id"] != auth.session_id:
            raise HTTPException(401, "session_invalid")
        if member is None:
            raise HTTPException(403, "action_not_allowed")
        if member["role"] == "owner" and not user["mfa_verified"]:
            raise HTTPException(403, "mfa_required")


def encode_cursor(row, query_hash=None):
    # Opaque navigation only. Account/tenant authorization never comes from it.
    stamp = row["last_activity_at"] or row["created_at"]
    data = [stamp.isoformat(), str(row["id"])]
    if query_hash is not None:
        data = [query_hash, *data]
    raw = json.dumps(data, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(value, query_hash=None):
    try:
        if len(value) > 256 or not value.isascii():
            raise ValueError
        data = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if type(data) is not list or len(data) != (3 if query_hash is not None else 2) or not all(type(item) is str for item in data):
            raise ValueError
        if query_hash is not None:
            if data[0] != query_hash:
                raise HTTPException(422, "cursor_query_conflict")
            data = data[1:]
        stamp, identifier = datetime.fromisoformat(data[0]), UUID(data[1])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            raise ValueError
        return stamp, identifier
    except (ValueError, TypeError, UnicodeError, json.JSONDecodeError):
        raise HTTPException(422, "invalid_cursor") from None


class ThreadReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    expected_control_version: StrictInt = Field(ge=1, le=2**63-1)

    @field_validator("text")
    @classmethod
    def valid_text(cls, value):
        if "\0" in value:
            raise ValueError("invalid_text")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("invalid_text") from None
        return value


def router(authenticate, send):
    from .inbox_auto_reply import auto_reply_installed
    from .inbox_contact_history import load_contact_link
    from .inbox_escalations import escalations_installed, select_escalation
    from .inbox_rules import rule_hit_view, rules_installed, select_rule_hit
    from .inbox_merges import merge_summary
    from .inbox_sla import first_reply_view, select_first_reply, sla_installed
    from .inbox_snoozes import select_snooze, snooze_installed, snooze_view
    from .inbox_teams import select_team_assignment, team_assignment_view, teams_installed
    from .inbox_transfers import received_transfer, transfer_summary, transfers_installed
    from .inbox_views import conversation_following, follows_installed
    from .inbox_follow_mail import follow_mail_configured, follow_mail_installed

    routes = APIRouter()

    async def find(auth, conversation_id, *, include_inbox_metadata=False):
        query = select(cm.conversations).where(
            cm.conversations.c.id == conversation_id, cm.conversations.c.account_id.in_(auth.account_ids))
        if include_inbox_metadata:
            query = query.add_columns(m.accounts.c.connector_type, m.accounts.c.status.label("account_status")).join(
                m.accounts, and_(m.accounts.c.tenant_id == cm.conversations.c.tenant_id,
                                 m.accounts.c.id == cm.conversations.c.account_id))
            if await snooze_installed(auth.session):
                query, _ = select_snooze(query)
            if await teams_installed(auth.session):
                query, _ = select_team_assignment(query)
            if await sla_installed(auth.session):
                query, _ = select_first_reply(query)
                if await escalations_installed(auth.session):
                    query = select_escalation(query)
            if await rules_installed(auth.session):
                query = select_rule_hit(query)
        row = (await auth.session.execute(query)).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        return row

    async def decorate(auth, row):
        from .main import message_view
        result = conversation_view(row, auth)
        email = await email_thread_contexts(auth.session, [row])
        if row["id"] in email:
            result["email"] = email[row["id"]]
        if auth.key_id is None and "inbox:read" in auth.actions:
            from .inbox_attention import private_conversation_fields
            from .inbox_priorities import priorities_for_conversations
            result.update(await private_conversation_fields(auth, row))
            priorities = await priorities_for_conversations(auth, [row])
            if row["id"] in priorities:
                result["priority"] = priorities[row["id"]]
            if "snooze_version" in row:
                result["snooze"] = snooze_view(auth, row)
            if "routing_team_version" in row:
                result["team_assignment"] = team_assignment_view(auth, row)
            if row.get("first_reply_due_at") is not None:
                result["first_reply_sla"] = first_reply_view(row)
            if row.get("rule_applied_at") is not None:
                result["routing_rule"] = rule_hit_view(row)
        if row["last_live_sequence"]:
            latest = (await auth.session.execute(select(m.messages).where(
                m.messages.c.conversation_id == row["id"],
                m.messages.c.conversation_sequence == row["last_live_sequence"]))).mappings().first()
            if latest:
                result["last_message"] = message_view(latest)
        return result

    async def decorate_page(auth, rows):
        from .main import message_view
        latest = {}
        links = [(row["id"], row["last_live_sequence"]) for row in rows if row["last_live_sequence"]]
        if links:
            messages = (await auth.session.execute(select(m.messages).where(
                m.messages.c.tenant_id == auth.tenant_id, m.messages.c.account_id.in_(auth.account_ids),
                tuple_(m.messages.c.conversation_id, m.messages.c.conversation_sequence).in_(links)))).mappings()
            latest = {row["conversation_id"]: message_view(row) for row in messages}
        private = {}
        priorities = {}
        if auth.key_id is None and "inbox:read" in auth.actions:
            from .inbox_attention import private_conversation_page_fields
            from .inbox_priorities import priorities_for_conversations
            private = await private_conversation_page_fields(auth, rows)
            priorities = await priorities_for_conversations(auth, rows)
        email = await email_thread_contexts(auth.session, rows)
        result = []
        for row in rows:
            item = {**conversation_view(row, auth), **private.get(row["id"], {})}
            if row["id"] in email:
                item["email"] = email[row["id"]]
            if row["id"] in latest:
                item["last_message"] = latest[row["id"]]
            if row["id"] in priorities:
                item["priority"] = priorities[row["id"]]
            if "snooze_version" in row:
                item["snooze"] = snooze_view(auth, row)
            if "transfer_received" in row:
                item["transfer_received"] = row["transfer_received"]
            if "routing_team_version" in row:
                item["team_assignment"] = team_assignment_view(auth, row)
            if row.get("first_reply_due_at") is not None:
                item["first_reply_sla"] = first_reply_view(row)
            if row.get("rule_applied_at") is not None:
                item["routing_rule"] = rule_hit_view(row)
            result.append((row, item))
        return result

    @routes.get("/v1/conversations")
    async def conversations(request: Request, account_id: UUID | None = None,
            queue: Literal["unassigned", "mine", "all"] = "all",
            status: Literal["open", "resolved"] | None = None, cursor: str | None = None,
            q: str | None = None, label_id: UUID | None = None,
            unread: bool | None = None, needs_reply: bool | None = None,
            sort: Literal["newest", "oldest"] = "newest", snoozed: bool = False, team_id: UUID | None = None,
            sla_overdue: bool = False,
            limit: int = Query(50, ge=1, le=100), auth=Depends(authenticate)):
        private_filters = (q is not None or label_id is not None or unread is not None
                           or needs_reply is not None or snoozed or team_id is not None or sla_overdue)
        if auth.key_id is not None and private_filters:
            raise HTTPException(403, "cookie_session_required")
        if auth.key_id is None:
            auth.require("inbox:read", account_id)
            wanted_accounts = [account_id] if account_id is not None else auth.account_ids
            available = list((await auth.session.execute(select(m.accounts.c.id).where(
                m.accounts.c.tenant_id == auth.tenant_id, m.accounts.c.id.in_(wanted_accounts),
                m.accounts.c.status.not_in(("deleted", "deleting")))
                .order_by(m.accounts.c.id).with_for_update(read=True))).scalars())
            auth.account_ids = list(set(auth.account_ids) & set(available))
            if account_id is not None and account_id not in auth.account_ids:
                raise HTTPException(404, "not_found")
        key, member = await revalidate_read(auth, request, account_id,
            action="inbox:read" if auth.key_id is None else "messages:read")
        query_hash = None
        if private_filters or sort == "oldest":
            from .inbox_catalog import fingerprint
            query_hash = fingerprint("conversation_filters", account_id=str(account_id) if account_id else None,
                queue=queue, status=status, q=q, label_id=str(label_id) if label_id else None,
                unread=unread, needs_reply=needs_reply, membership_id=str(auth.membership_id),
                membership_generation=auth.membership_generation,
                account_scope=sorted(str(identifier) for identifier in auth.account_ids))
            if sort == "oldest":
                query_hash = fingerprint("conversation_sort", filters=query_hash, sort=sort)
            if snoozed:
                query_hash = fingerprint("conversation_snoozed", filters=query_hash)
            if team_id is not None:
                query_hash = fingerprint("conversation_team", filters=query_hash, team_id=str(team_id))
            if sla_overdue:
                query_hash = fingerprint("conversation_first_reply_overdue", filters=query_hash)
        query = select(cm.conversations).where(cm.conversations.c.account_id.in_(auth.account_ids))
        if account_id is not None:
            query = query.where(cm.conversations.c.account_id == account_id)
        if status is not None:
            query = query.where(cm.conversations.c.status == status)
        eligible_activity = cm.conversations.c.last_live_sequence > 0
        teams_available = False
        sla_available = False
        escalation_available = False
        rules_available = False
        if auth.key_id is None:
            teams_available = await teams_installed(auth.session)
            if teams_available:
                query, routing_team = select_team_assignment(query)
                if team_id is not None:
                    query = query.where(routing_team == team_id)
            elif team_id is not None:
                raise HTTPException(503, "inbox_teams_not_installed")
            if await transfers_installed(auth.session):
                transfer_flag = received_transfer()
                query = query.add_columns(transfer_flag.label("transfer_received"))
                eligible_activity = or_(eligible_activity, transfer_flag)
            if await snooze_installed(auth.session):
                query, until = select_snooze(query)
                query = query.where(until.is_not(None) if snoozed else until.is_(None))
            elif snoozed:
                raise HTTPException(503, "inbox_snoozes_not_installed")
            sla_available = await sla_installed(auth.session)
            if sla_available:
                query, overdue = select_first_reply(query)
                if sla_overdue:
                    query = query.where(overdue)
                escalation_available = await escalations_installed(auth.session)
                if escalation_available:
                    query = select_escalation(query)
            elif sla_overdue:
                raise HTTPException(503, "inbox_first_reply_not_installed")
            rules_available = await rules_installed(auth.session)
            if rules_available:
                query = select_rule_hit(query)
        if private_filters:
            from . import inbox_collaboration_models as ic
            if unread is not None:
                marker = select(ic.read_markers.c.seen_inbound_sequence).where(
                    ic.read_markers.c.tenant_id == auth.tenant_id,
                    ic.read_markers.c.account_id == cm.conversations.c.account_id,
                    ic.read_markers.c.conversation_id == cm.conversations.c.id,
                    ic.read_markers.c.membership_id == auth.membership_id,
                    ic.read_markers.c.membership_generation == auth.membership_generation).scalar_subquery()
                condition = cm.conversations.c.last_inbound_live_sequence > func.coalesce(marker, 0)
                query = query.where(condition if unread else ~condition)
            if needs_reply is not None:
                condition = cm.conversations.c.last_inbound_live_sequence > cm.conversations.c.last_answered_inbound_sequence
                query = query.where(condition if needs_reply else ~condition)
            if label_id is not None:
                exists = select(ic.labels.c.id).where(ic.labels.c.tenant_id == auth.tenant_id,
                    ic.labels.c.id == label_id, ic.labels.c.account_id.in_(auth.account_ids))
                if account_id is not None:
                    exists = exists.where(ic.labels.c.account_id == account_id)
                if not await auth.session.scalar(exists):
                    raise HTTPException(404, "label_not_found")
                query = query.where(select(ic.conversation_labels.c.id).where(
                    ic.conversation_labels.c.tenant_id == auth.tenant_id,
                    ic.conversation_labels.c.account_id == cm.conversations.c.account_id,
                    ic.conversation_labels.c.conversation_id == cm.conversations.c.id,
                    ic.conversation_labels.c.label_id == label_id).exists())
            if q is not None:
                from .inbox_search import search_terms
                terms = search_terms(q)
                await auth.session.execute(text("SET LOCAL statement_timeout = '2000ms'"))
                tsquery = func.plainto_tsquery(literal_column("'simple'::regconfig"), terms)
                message_hit = select(m.messages.c.id).where(m.messages.c.tenant_id == auth.tenant_id,
                    m.messages.c.account_id == cm.conversations.c.account_id,
                    m.messages.c.conversation_id == cm.conversations.c.id,
                    m.messages.c.search_vector.op("@@")(tsquery)).exists()
                note_deadline = select(func.max(ic.note_revisions.c.body_expires_at)).select_from(ic.notes).join(ic.note_revisions,
                    (ic.note_revisions.c.tenant_id == ic.notes.c.tenant_id)
                    & (ic.note_revisions.c.account_id == ic.notes.c.account_id)
                    & (ic.note_revisions.c.note_id == ic.notes.c.id)
                    & (ic.note_revisions.c.version == ic.notes.c.version)).where(
                    ic.notes.c.tenant_id == auth.tenant_id, ic.notes.c.account_id == cm.conversations.c.account_id,
                    ic.notes.c.conversation_id == cm.conversations.c.id, ic.notes.c.redacted_at.is_(None),
                    ic.note_revisions.c.body_purged_at.is_(None),
                    ic.note_revisions.c.body_expires_at > func.clock_timestamp(),
                    ic.note_revisions.c.search_vector.op("@@")(tsquery)).scalar_subquery()
                from sqlalchemy import case
                query = query.add_columns(case((message_hit, None), else_=note_deadline).label("note_matching_until"))
                query = query.where(or_(message_hit, note_deadline.is_not(None)))
        if queue == "mine":
            if auth.key_id is not None or auth.membership_id is None:
                raise HTTPException(403, "cookie_session_required")
            query = query.where(cm.conversations.c.assignee_membership_id == auth.membership_id)
        elif queue == "unassigned":
            query = query.where(cm.conversations.c.assignee_membership_id.is_(None),
                eligible_activity)
        activity = func.coalesce(cm.conversations.c.last_activity_at, cm.conversations.c.created_at)
        position = tuple_(activity, cm.conversations.c.id)
        oldest_first = sort == "oldest"
        if cursor:
            stamp, identifier = decode_cursor(cursor, query_hash)
            boundary = tuple_(stamp, identifier)
            query = query.where(position > boundary if oldest_first else position < boundary)
        ordered = (activity.asc(), cm.conversations.c.id.asc()) if oldest_first else (
            activity.desc(), cm.conversations.c.id.desc())
        query = query.order_by(*ordered).limit(limit + 1)
        # A note may expire during the original cookie/session check. Refill once
        # using fresh SQL time; account SHARE locks retain redaction and catalog
        # state, and the source relation locks are already held by this transaction.
        for attempt in range(2):
            rows = list((await auth.session.execute(query)).mappings())
            decorated = await decorate_page(auth, rows)
            await read_deadlines(auth, request, key, member)
            checked_at = await auth.session.scalar(select(func.clock_timestamp()))
            visible = [(row, item) for row, item in decorated if q is None
                or row["note_matching_until"] is None or row["note_matching_until"] > checked_at]
            if len(visible) == len(rows) or attempt == 1:
                break
        result = {"items": [item for _, item in visible[:limit]],
                  "next_cursor": encode_cursor(visible[limit-1][0], query_hash) if len(visible) > limit else None}
        if teams_available:
            result["teams_available"] = True
        if sla_available:
            result["first_reply_sla_available"] = True
        if escalation_available:
            result["first_reply_escalation_available"] = True
        if rules_available and "inbox:manage" in auth.actions:
            result["routing_rules_available"] = True
        if auth.key_id is None and "inbox:manage" in auth.actions and await auto_reply_installed(auth.session):
            result["auto_reply_available"] = True
        if auth.key_id is None and "inbox:read" in auth.actions and await follows_installed(auth.session):
            result["follows_available"] = True
            if follow_mail_configured(request.app.state.settings) and await follow_mail_installed(auth.session):
                result["follow_mail_available"] = True
        return result

    @routes.get("/v1/conversations/{conversation_id}")
    async def detail(conversation_id: UUID, request: Request, auth=Depends(authenticate)):
        if auth.key_id is None:
            from .inbox_catalog import catalog_read_scope
            auth.require("inbox:read")
            located = await find(auth, conversation_id)
            key, member = await catalog_read_scope(auth, request, located["account_id"])
        else:
            key, member = await revalidate_read(auth, request)
        row = await find(auth, conversation_id, include_inbox_metadata=auth.key_id is None)
        result = await decorate(auth, row)
        contact_id = row["primary_contact_id"]
        if auth.key_id is None and "inbox:read" in auth.actions:
            from .telegram_test import TELEGRAM_BOT, telegram_reply_ready
            readiness = {TELEGRAM_BOT: telegram_reply_ready, EMAIL: email_reply_ready}.get(row["connector_type"])
            if ("reply" in result["allowed_actions"] and readiness
                    and not readiness(row["account_status"], row, request.app.state.settings)):
                result["allowed_actions"].remove("reply")
            if getattr(request.app.state, "media_upload_service", None) is not None:
                result["media_uploads_available"] = True
            if await follows_installed(auth.session):
                result["following"] = await conversation_following(auth, member, row)
            link = await load_contact_link(auth, row)
            if link is not None:
                result["contact_link"] = link
                contact_id = link["contact_id"]
            merge = await merge_summary(auth, row)
            transfer = await transfer_summary(auth, row)
            if transfer is not None:
                result["transfer"] = transfer
            if merge is not None:
                if transfer and transfer["sent"]:
                    merge["can_merge"] = False
                result["merge"] = merge
        if contact_id:
            contact = (await auth.session.execute(select(cm.contacts).where(
                cm.contacts.c.tenant_id == auth.tenant_id, cm.contacts.c.id == contact_id,
                cm.contacts.c.account_id == row["account_id"]
                ))).mappings().one()
            result["contact"] = contact_view(contact)
        await read_deadlines(auth, request, key, member)
        return result

    @routes.get("/v1/conversations/{conversation_id}/messages")
    async def timeline(conversation_id: UUID, request: Request,
            before_sequence: int | None = Query(None, ge=1, le=2**63-1), limit: int = Query(50, ge=1, le=100),
            auth=Depends(authenticate)):
        from .main import message_view
        key, member = await revalidate_read(auth, request)
        await find(auth, conversation_id)
        query = select(m.messages).where(m.messages.c.conversation_id == conversation_id)
        if before_sequence is not None:
            query = query.where(m.messages.c.conversation_sequence < before_sequence)
        rows = (await auth.session.execute(query.order_by(m.messages.c.conversation_sequence.desc())
            .limit(limit + 1))).mappings().all()
        await read_deadlines(auth, request, key, member)
        return {"items": [message_view(row) for row in rows[:limit]],
            "next_before_sequence": rows[limit - 1]["conversation_sequence"] if len(rows) > limit else None}

    @routes.get("/v1/contacts/{contact_id}")
    async def contact(contact_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await revalidate_read(auth, request)
        row = (await auth.session.execute(select(cm.contacts).where(cm.contacts.c.id == contact_id,
            cm.contacts.c.account_id.in_(auth.account_ids)))).mappings().first()
        if row is None:
            raise HTTPException(404, "not_found")
        await read_deadlines(auth, request, key, member)
        return contact_view(row)

    @routes.post("/v1/conversations/{conversation_id}/messages", status_code=202)
    async def reply(conversation_id: UUID, body: ThreadReply, request: Request,
            idempotency_key: str = Header(alias="Idempotency-Key", min_length=1, max_length=128),
            auth=Depends(authenticate)):
        from .main import SendRequest
        auth.require("messages:send")
        if auth.key_id is not None:
            raise HTTPException(403, "user_session_required")
        row = await find(auth, conversation_id)
        command = SendRequest(account_id=row["account_id"],
            destination={"kind": row["destination_kind"], "id": row["destination_id"]},
            content={"type": "text", "text": body.text})
        return await send(command, request, idempotency_key, auth,
            expected_control_version=body.expected_control_version, conversation_id=conversation_id)

    return routes
