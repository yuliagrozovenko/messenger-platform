"""Durable account calendars and deterministic local-time deadlines."""
from datetime import datetime

import pytest
from sqlalchemy import func, select

from messenger_platform_api import models as m
from messenger_platform_api.db import tenant_session
from messenger_platform_api.inbox_calendar import WorkingCalendar, default_calendar, working_deadline
from test_identity import identity_case as _identity_case
from test_inbox_control import control_case as _control_case
from test_postgres import db_case as _db_case

identity_case = _identity_case
control_case = _control_case
db_case = _db_case


def interval(start, end):
    return {"start_minute": start, "end_minute": end}


def test_calendar_keeps_part_of_a_minute_across_lunch_and_holiday():
    calendar = WorkingCalendar(timezone="Europe/Moscow", week=[[interval(540, 720), interval(780, 1080)]] * 5 + [[], []],
        exceptions=[{"date": "2026-12-07", "intervals": []}])
    lunch = working_deadline(calendar, datetime.fromisoformat("2026-12-04T08:59:30Z"), 1)
    assert lunch.is_open and lunch.due_at.isoformat() == "2026-12-04T10:00:30+00:00"
    holiday = working_deadline(calendar, datetime.fromisoformat("2026-12-04T15:00:00Z"), 60)
    assert not holiday.is_open
    assert holiday.available_at.isoformat() == "2026-12-08T06:00:00+00:00"
    assert holiday.due_at.isoformat() == "2026-12-08T07:00:00+00:00"
    around_midnight = working_deadline(default_calendar(), datetime.fromisoformat("2026-12-04T23:59:59Z"), 1)
    assert around_midnight.is_open and around_midnight.due_at.isoformat() == "2026-12-05T00:00:59+00:00"


@pytest.mark.parametrize("start, intervals, minutes, due, is_open", [
    ("2026-03-08T06:58:02Z", [interval(90, 150), interval(155, 210)], 6, "2026-03-08T07:04:02+00:00", True),
    ("2026-03-08T06:58:02Z", [interval(155, 210)], 5, "2026-03-08T07:05:00+00:00", False),
    ("2026-11-01T04:55:00Z", [interval(60, 120)], 90, "2026-11-01T06:30:00+00:00", False),
    ("2026-11-01T05:30:00Z", [interval(60, 90), interval(90, 120)], 90, "2026-11-01T07:00:00+00:00", True),
])
def test_calendar_picks_stable_boundaries_on_clock_changes(start, intervals, minutes, due, is_open):
    calendar = WorkingCalendar(timezone="America/New_York", week=[[]] * 6 + [intervals], exceptions=[])
    result = working_deadline(calendar, datetime.fromisoformat(start), minutes)
    assert result.due_at.isoformat() == due and result.is_open == is_open


async def test_calendar_account_scope_validate_preview_and_persistence(control_case):
    case = control_case
    route = f"/v1/accounts/{case.account_id}/inbox-calendar"
    operator = case.operators[0]
    another_account = await case.account(case.owner)
    other = f"/v1/accounts/{another_account}/inbox-calendar"
    default = {"calendar": default_calendar().model_dump(mode="json"), "version": 0, "can_manage": True}
    assert (await case.owner.get(route)).json() == default
    assert (await operator.get(route)).json() == {**default, "can_manage": False}
    assert (await operator.get(other)).status_code == 404
    schedule = {"timezone": "Europe/Moscow", "week": [[interval(540, 1080)]] * 5 + [[], []],
                "exceptions": [{"date": "2026-12-07", "intervals": []}]}
    payload = {"calendar": schedule, "expected_version": 0}
    test = {"calendar": schedule, "start_at": "2026-12-04T14:30:00Z", "working_minutes": 60}
    assert (await operator.put(route, json=payload)).status_code == 403
    assert (await operator.post(other + "/preview", json=test)).status_code == 404
    preview = await operator.post(route + "/preview", json=test)
    assert preview.status_code == 200 and preview.json() == {
        "is_open": True, "available_at": "2026-12-04T14:30:00Z", "due_at": "2026-12-08T06:30:00Z"}
    assert (await case.owner.get(route)).json() == default
    for invalid in [
        {**schedule, "timezone": "localtime"}, {**schedule, "week": [[]] * 7},
        {**schedule, "week": [[interval(540, 660), interval(600, 720)]] + schedule["week"][1:]},
        {**schedule, "exceptions": schedule["exceptions"] * 2},
    ]:
        assert (await case.owner.put(route, json={**payload, "calendar": invalid})).status_code == 422
    assert (await operator.post(route + "/preview", json={**test, "start_at": "2026-12-04T14:30:00"})).status_code == 422

    saved = await case.owner.put(route, json=payload)
    assert saved.status_code == 200 and saved.json() == {"calendar": schedule, "version": 1, "can_manage": True}
    assert (await operator.get(route)).json() == {**saved.json(), "can_manage": False}
    assert (await case.owner.get(other)).json() == default
    assert (await case.owner.put(route, json=payload)).status_code == 409
    updated = await case.owner.put(route, json={"calendar": default["calendar"], "expected_version": 1})
    assert updated.status_code == 200
    assert (await case.owner.get(route)).json() == {**default, "version": 2}
    async with tenant_session(case.base.engine, case.tenant) as session:
        assert await session.scalar(select(func.count()).select_from(m.audit).where(
            m.audit.c.action == "inbox.calendar_saved", m.audit.c.object_id == case.account_id)) == 2
