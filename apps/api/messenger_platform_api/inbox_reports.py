"""Workspace reporting over the Inbox and its delivery and control records."""
import csv
from datetime import datetime
from io import StringIO
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_views_schema import FIRST_REPLY_CLOCKS, SNOOZES, TEAM_ASSIGNMENTS, TEAMS, TRANSFERS, WEB_CHAT_RATINGS

_DISPLAY_LIMIT = 50
_RESOURCES = (FIRST_REPLY_CLOCKS, SNOOZES, TEAM_ASSIGNMENTS, TEAMS, TRANSFERS, WEB_CHAT_RATINGS)


class ReportAccount(BaseModel):
    id: UUID
    name: str


class CurrentLoad(BaseModel):
    open: int
    unassigned: int
    assigned: int
    snoozed: int
    needs_reply: int
    overdue: int


class Activity(BaseModel):
    inbound: int
    replies: int
    resolutions: int


class QueueLoad(CurrentLoad):
    account_id: UUID
    team_id: UUID | None
    team_name: str | None


class AgentActivity(BaseModel):
    membership_id: UUID
    role: str
    revoked: bool
    open: int
    replies: int
    resolutions: int


class ChannelActivity(Activity):
    connector: str
    open: int


class FirstReplyOutcomes(BaseModel):
    due: int
    on_time: int


class CustomerSatisfaction(BaseModel):
    responses: int
    positive: int
    average: float | None


class InboxReport(BaseModel):
    as_of: datetime
    since: datetime
    accounts: list[ReportAccount]
    current: CurrentLoad
    activity: Activity
    first_reply: FirstReplyOutcomes
    csat: CustomerSatisfaction
    queues: list[QueueLoad]
    queue_count: int
    agents: list[AgentActivity]
    agent_count: int
    channels: list[ChannelActivity]


_LOAD_COLUMNS = """
    count(*) AS open,
    count(*) FILTER (WHERE NOT snoozed AND assignee_membership_id IS NULL) AS unassigned,
    count(*) FILTER (WHERE NOT snoozed AND assignee_membership_id IS NOT NULL) AS assigned,
    count(*) FILTER (WHERE snoozed) AS snoozed,
    count(*) FILTER (WHERE NOT snoozed AND needs_reply) AS needs_reply,
    count(*) FILTER (WHERE NOT snoozed AND overdue) AS overdue
"""

_REPORT = text(f"""
    WITH report_period AS (
        SELECT statement_timestamp() AS as_of,
            statement_timestamp() - CAST(:days AS integer) * interval '24 hours' AS since
    ), accounts AS MATERIALIZED (
        SELECT id, name, connector_type FROM public.messenger_accounts
        WHERE tenant_id=:tenant AND id=ANY(CAST(:allowed_accounts AS uuid[]))
            AND status NOT IN ('deleting', 'deleted')
    ), scope AS MATERIALIZED (
        SELECT * FROM accounts WHERE CAST(:account AS uuid) IS NULL OR id=:account
    ), live_queues AS MATERIALIZED (
        SELECT c.account_id, t.id AS team_id, t.name AS team_name, c.assignee_membership_id,
            COALESCE(s.wake_at>w.as_of AND s.inbound_sequence=c.last_inbound_live_sequence, false) AS snoozed,
            c.last_inbound_live_sequence>c.last_answered_inbound_sequence AS needs_reply,
            f.answered_at IS NULL AND f.due_at<w.as_of AS overdue
        FROM report_period w CROSS JOIN scope a JOIN public.conversations c ON c.account_id=a.id
        LEFT JOIN {SNOOZES} s ON (s.tenant_id, s.account_id, s.conversation_id)=(c.tenant_id, c.account_id, c.id)
        LEFT JOIN {TEAM_ASSIGNMENTS} ta ON (ta.tenant_id, ta.account_id, ta.conversation_id)=(c.tenant_id, c.account_id, c.id)
        LEFT JOIN {TEAMS} t ON (t.tenant_id, t.account_id, t.id)=(ta.tenant_id, ta.account_id, ta.team_id)
        LEFT JOIN {FIRST_REPLY_CLOCKS} f ON (f.tenant_id, f.account_id, f.conversation_id)=(c.tenant_id, c.account_id, c.id)
        WHERE c.tenant_id=:tenant AND c.status='open' AND c.synthetic=:synthetic
            AND (c.last_live_sequence>0 OR EXISTS (
                SELECT 1 FROM {TRANSFERS} x
                WHERE x.tenant_id=c.tenant_id AND x.target_account_id=c.account_id
                    AND x.target_id=c.id AND x.released_at IS NULL
            ))
    ), queue_load AS MATERIALIZED (
        SELECT account_id, team_id, team_name, {_LOAD_COLUMNS}
        FROM live_queues GROUP BY account_id, team_id, team_name
    ), inbound AS (
        SELECT m.account_id, count(*) AS inbound
        FROM report_period w CROSS JOIN scope a JOIN public.messages m ON m.account_id=a.id
        WHERE m.tenant_id=:tenant AND m.synthetic=:synthetic AND m.direction='inbound' AND m.source='live'
            AND m.created_at>=w.since AND m.created_at<w.as_of
        GROUP BY m.account_id
    ), replies AS MATERIALIZED (
        SELECT m.account_id, m.actor_membership_id AS membership_id, count(*) AS replies
        FROM report_period w CROSS JOIN scope a JOIN public.messages m ON m.account_id=a.id
        WHERE m.tenant_id=:tenant AND m.synthetic=:synthetic AND m.actor_origin='operator'
            AND m.reply_confirmed_at>=w.since AND m.reply_confirmed_at<w.as_of
        GROUP BY m.account_id, m.actor_membership_id
    ), resolutions AS MATERIALIZED (
        SELECT r.account_id, r.actor_membership_id AS membership_id, count(*) AS resolutions
        FROM report_period w CROSS JOIN scope a JOIN public.conversation_changes r ON r.account_id=a.id
        WHERE r.tenant_id=:tenant AND r.synthetic=:synthetic AND r.old_status='open' AND r.new_status='resolved'
            AND r.occurred_at>=w.since AND r.occurred_at<w.as_of
        GROUP BY r.account_id, r.actor_membership_id
    ), channel_facts AS (
        SELECT account_id, sum(open) AS open, 0 AS inbound, 0 AS replies, 0 AS resolutions
            FROM queue_load GROUP BY account_id
        UNION ALL SELECT account_id, 0, inbound, 0, 0 FROM inbound
        UNION ALL SELECT account_id, 0, 0, replies, 0 FROM replies
        UNION ALL SELECT account_id, 0, 0, 0, resolutions FROM resolutions
    ), channels AS (
        SELECT a.connector_type AS connector, sum(f.open)::bigint AS open, sum(f.inbound)::bigint AS inbound,
            sum(f.replies)::bigint AS replies, sum(f.resolutions)::bigint AS resolutions
        FROM channel_facts f JOIN scope a ON a.id=f.account_id GROUP BY a.connector_type
    ), agent_facts AS (
        SELECT assignee_membership_id AS membership_id, count(*) AS open, 0 AS replies, 0 AS resolutions
            FROM live_queues WHERE NOT snoozed GROUP BY assignee_membership_id
        UNION ALL SELECT membership_id, 0, replies, 0 FROM replies
        UNION ALL SELECT membership_id, 0, 0, resolutions FROM resolutions
    ), agents AS MATERIALIZED (
        SELECT m.id AS membership_id, m.role, m.revoked_at IS NOT NULL AS revoked,
            sum(f.open)::bigint AS open, sum(f.replies)::bigint AS replies, sum(f.resolutions)::bigint AS resolutions
        FROM agent_facts f JOIN public.memberships m ON m.tenant_id=:tenant AND m.id=f.membership_id
        GROUP BY m.id, m.role, m.revoked_at
    ), first_reply AS (
        SELECT count(*) AS due, count(*) FILTER (WHERE f.answered_at<=f.due_at) AS on_time
        FROM report_period w CROSS JOIN scope a JOIN {FIRST_REPLY_CLOCKS} f ON f.account_id=a.id
        JOIN public.conversations c ON (c.tenant_id, c.account_id, c.id)=(f.tenant_id, f.account_id, f.conversation_id)
        WHERE f.tenant_id=:tenant AND c.synthetic=:synthetic AND f.due_at>=w.since AND f.due_at<w.as_of
    ), csat AS (
        SELECT count(*) AS responses, count(*) FILTER (WHERE r.score>=4) AS positive,
            round(avg(r.score), 2)::double precision AS average
        FROM report_period w CROSS JOIN scope a JOIN {WEB_CHAT_RATINGS} r ON r.account_id=a.id
        WHERE r.tenant_id=:tenant AND r.synthetic=:synthetic AND r.submitted_at>=w.since AND r.submitted_at<w.as_of
    ), current_load AS (SELECT {_LOAD_COLUMNS} FROM live_queues),
    activity AS (
        SELECT COALESCE(sum(inbound), 0)::bigint AS inbound,
            COALESCE(sum(replies), 0)::bigint AS replies, COALESCE(sum(resolutions), 0)::bigint AS resolutions
        FROM channels
    )
    SELECT w.as_of, w.since, EXISTS (SELECT 1 FROM scope) AS has_scope,
        ARRAY(SELECT to_jsonb(a) FROM (SELECT id, name FROM accounts ORDER BY lower(name), id) a) AS accounts,
        to_jsonb(l) AS current, to_jsonb(ac) AS activity, to_jsonb(fr) AS first_reply, to_jsonb(csat) AS csat,
        ARRAY(SELECT to_jsonb(q) FROM queue_load q ORDER BY q.open DESC, q.account_id, q.team_id LIMIT {_DISPLAY_LIMIT}) AS queues,
        (SELECT count(*) FROM queue_load) AS queue_count,
        ARRAY(SELECT to_jsonb(ag) FROM agents ag ORDER BY ag.replies DESC, ag.resolutions DESC, ag.open DESC, ag.membership_id
            LIMIT {_DISPLAY_LIMIT}) AS agents,
        (SELECT count(*) FROM agents) AS agent_count,
        ARRAY(SELECT to_jsonb(ch) FROM channels ch ORDER BY ch.inbound DESC, ch.open DESC, ch.connector) AS channels
    FROM report_period w CROSS JOIN current_load l CROSS JOIN activity ac CROSS JOIN first_reply fr CROSS JOIN csat
""")


async def _read_report(auth, request, account_id, days, sample):
    key, member = await catalog_read_scope(auth, request, action="inbox:manage")
    if account_id is not None and account_id not in auth.account_ids:
        raise HTTPException(404, "not_found")
    installed = await auth.session.scalar(text(
        "SELECT bool_and(to_regclass(resource) IS NOT NULL) FROM unnest(CAST(:resources AS text[])) resource"
    ), {"resources": list(_RESOURCES)})
    if not installed:
        raise HTTPException(503, "inbox_reports_not_installed")
    await auth.session.execute(text("SET LOCAL statement_timeout = '8s'"))
    try:
        row = (await auth.session.execute(_REPORT, {"tenant": auth.tenant_id,
            "allowed_accounts": auth.account_ids, "account": account_id, "days": int(days),
            "synthetic": sample == "synthetic"})).mappings().one()
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) == "57014":
            raise HTTPException(503, "inbox_report_timed_out") from None
        raise
    await read_deadlines(auth, request, key, member)
    if account_id is not None and not row["has_scope"]:
        raise HTTPException(404, "not_found")
    return InboxReport.model_validate(row)


_CSV_FIELDS = ["section", "sample", "since", "as_of", "filter_account_id", "account_id", "account_name",
    "team_id", "team_name", "membership_id", "role", "revoked", "connector", "open", "unassigned",
    "assigned", "snoozed", "needs_reply", "overdue", "inbound", "replies", "resolutions", "due",
    "on_time", "queue_count", "agent_count", "csat_responses", "csat_positive", "csat_average"]


def _spreadsheet_text(value):
    if value is not None and (value.startswith(("\r", "\n", "\t"))
            or value.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))):
        return "'" + value
    return value


def _export(report, account_id, sample):
    output = StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=_CSV_FIELDS)
    writer.writeheader()
    period = {"sample": sample, "since": report.since.isoformat(), "as_of": report.as_of.isoformat(),
              "filter_account_id": account_id}
    writer.writerow({"section": "total", **period, **report.current.model_dump(), **report.activity.model_dump(),
                     **report.first_reply.model_dump(), "queue_count": report.queue_count, "agent_count": report.agent_count,
                     "csat_responses": report.csat.responses, "csat_positive": report.csat.positive,
                     "csat_average": report.csat.average})
    names = {account.id: _spreadsheet_text(account.name) for account in report.accounts}
    for row in report.queues:
        writer.writerow({"section": "queue", **period, **row.model_dump(), "account_name": names[row.account_id],
                         "team_name": _spreadsheet_text(row.team_name)})
    for row in report.agents:
        writer.writerow({"section": "agent", **period, **row.model_dump()})
    for row in report.channels:
        writer.writerow({"section": "channel", **period, **row.model_dump()})
    return output.getvalue().encode("utf-8-sig")


def router(authenticate):
    routes = APIRouter(tags=["Inbox reports"])

    @routes.get("/v1/inbox-report", response_model=InboxReport)
    async def report(request: Request, account_id: UUID | None = None, days: Literal["7", "30"] = "7",
                     sample: Literal["live", "synthetic"] = "live", auth=Depends(authenticate)):
        return await _read_report(auth, request, account_id, days, sample)

    @routes.get("/v1/inbox-report.csv", response_class=Response,
                responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}})
    async def export(request: Request, account_id: UUID | None = None, days: Literal["7", "30"] = "7",
                     sample: Literal["live", "synthetic"] = "live", auth=Depends(authenticate)):
        report = await _read_report(auth, request, account_id, days, sample)
        return Response(_export(report, account_id, sample), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="inbox-report.csv"'})

    return routes
