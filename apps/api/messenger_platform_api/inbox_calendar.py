"""Account working hours and a side-effect-free working-time calculator."""
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import text
from starlette.concurrency import run_in_threadpool

from .inbox import read_deadlines
from .inbox_catalog import catalog_read_scope
from .inbox_collaboration_core import finish_change, mutation_context, prepare_private_refresh
from .inbox_views_schema import WORKING_CALENDARS
from .management import record

_MAX_VERSION = 9007199254740991
_DAY = timedelta(days=1)


class WorkingInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_minute: StrictInt = Field(ge=0, lt=1440)
    end_minute: StrictInt = Field(gt=0, le=1440)

    @model_validator(mode="after")
    def ordered(self):
        if self.end_minute <= self.start_minute:
            raise ValueError("working_interval_must_end_after_start")
        return self


WorkingDay = Annotated[list[WorkingInterval], Field(max_length=8)]


class CalendarException(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date
    intervals: WorkingDay


class WorkingCalendar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timezone: str = Field(min_length=1, max_length=128)
    week: list[WorkingDay] = Field(min_length=7, max_length=7, description="Monday through Sunday")
    exceptions: list[CalendarException] = Field(max_length=100)

    @field_validator("timezone")
    @classmethod
    def known_timezone(cls, value):
        # Reject special system files ("localtime", "right/*", etc.).
        if value != "UTC" and ("/" not in value or value.split("/", 1)[0] in {"posix", "right", "SystemV"}):
            raise ValueError("iana_timezone_required")
        try:
            ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("iana_timezone_required") from None
        return value

    @model_validator(mode="after")
    def valid_schedule(self):
        if not any(self.week):
            raise ValueError("working_week_requires_an_interval")
        self.exceptions.sort(key=lambda exception: exception.date)
        if len({exception.date for exception in self.exceptions}) != len(self.exceptions):
            raise ValueError("working_calendar_duplicate_exception")
        for intervals in [*self.week, *(exception.intervals for exception in self.exceptions)]:
            intervals.sort(key=lambda part: part.start_minute)
            if any(previous.end_minute > following.start_minute
                   for previous, following in zip(intervals, intervals[1:])):
                raise ValueError("working_intervals_overlap")
        return self


class CalendarState(BaseModel):
    calendar: WorkingCalendar
    version: int
    can_manage: bool


class CalendarUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendar: WorkingCalendar
    expected_version: StrictInt = Field(ge=0, lt=_MAX_VERSION)


class CalendarPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendar: WorkingCalendar
    start_at: AwareDatetime
    working_minutes: StrictInt = Field(ge=1, le=10080)


class WorkingDeadline(BaseModel):
    is_open: bool
    available_at: AwareDatetime
    due_at: AwareDatetime


def default_calendar():
    return WorkingCalendar(timezone="UTC", week=[
        [WorkingInterval(start_minute=0, end_minute=1440)] for _ in range(7)
    ], exceptions=[])


def _utc_boundary(wall: datetime, zone: ZoneInfo) -> datetime:
    first = wall.replace(tzinfo=zone).astimezone(UTC)
    if first.astimezone(zone).replace(tzinfo=None) == wall:
        return first  # When a clock repeats, use the earlier occurrence of the boundary.
    # A missing wall time maps to the clock transition. Clamp each boundary
    # in the gap to the same instant to keep adjacent intervals ordered.
    before = wall.replace(tzinfo=zone, fold=1).astimezone(UTC)
    after = first
    while (width := int((after - before).total_seconds())) > 1:
        middle = before + timedelta(seconds=width // 2)
        if middle.astimezone(zone).replace(tzinfo=None) < wall:
            before = middle
        else:
            after = middle
    return after


def working_deadline(calendar: WorkingCalendar, start_at: datetime, working_minutes: int) -> WorkingDeadline:
    start = start_at.astimezone(UTC)
    zone = ZoneInfo(calendar.timezone)
    exceptions = {exception.date: exception.intervals for exception in calendar.exceptions}
    # Start on the previous local date in case a backward transition at
    # midnight put a UTC instant inside an interval from that date.
    day = start.astimezone(zone).date() - _DAY
    available_at = None
    remaining = timedelta(minutes=working_minutes)
    while True:  # Every recurring week has working time and exceptions are finite.
        for interval in exceptions.get(day, calendar.week[day.weekday()]):
            midnight = datetime.combine(day, time.min)
            opening = _utc_boundary(midnight + timedelta(minutes=interval.start_minute), zone)
            closing = _utc_boundary(midnight + timedelta(minutes=interval.end_minute), zone)
            cursor = max(start, opening)
            if cursor >= closing:
                continue
            if available_at is None:
                available_at = cursor
            if closing - cursor >= remaining:
                return WorkingDeadline(is_open=available_at == start, available_at=available_at, due_at=cursor + remaining)
            remaining -= closing - cursor
        day += _DAY


async def calendar_installed(session):
    return await session.scalar(text(f"SELECT to_regclass('{WORKING_CALENDARS}') IS NOT NULL"))


async def load_calendar(session, tenant_id, account_id):
    row = (await session.execute(text(f"""
        SELECT calendar, version FROM {WORKING_CALENDARS} WHERE tenant_id=:tenant AND account_id=:account
    """), {"tenant": tenant_id, "account": account_id})).mappings().first()
    return (WorkingCalendar.model_validate(row["calendar"]), row["version"]) if row else (default_calendar(), 0)


async def account_is_working_time(session, tenant_id, account_id, received_at):
    calendar, _ = await load_calendar(session, tenant_id, account_id)
    return (await run_in_threadpool(working_deadline, calendar, received_at, 1)).is_open


def router(authenticate):
    routes = APIRouter(prefix="/v1/accounts/{account_id}/inbox-calendar", tags=["Inbox working calendar"])

    @routes.get("", response_model=CalendarState)
    async def get_calendar(account_id: UUID, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        installed = await calendar_installed(auth.session)
        if installed:
            calendar, version = await load_calendar(auth.session, auth.tenant_id, account_id)
        else:
            calendar, version = default_calendar(), 0
        await read_deadlines(auth, request, key, member)
        return CalendarState(calendar=calendar, version=version, can_manage=installed and "inbox:manage" in auth.actions)

    @routes.put("", response_model=CalendarState)
    async def save_calendar(account_id: UUID, body: CalendarUpdate, request: Request, auth=Depends(authenticate)):
        async with mutation_context(auth, request, account_id, action="inbox:manage") as ctx:
            if not await calendar_installed(ctx.session):
                raise HTTPException(503, "inbox_calendar_not_installed")
            await prepare_private_refresh(ctx, ("catalog",))
            params = {"calendar": body.calendar.model_dump_json(), "account": account_id,
                      "tenant": ctx.tenant_id, "version": body.expected_version}
            await ctx.session.execute(text("SELECT set_config('app.inbox_calendar_account', :account, true)"),
                                      {"account": str(account_id)})
            if body.expected_version == 0:
                statement = f"""
                    INSERT INTO {WORKING_CALENDARS} (tenant_id, account_id, calendar, version)
                    VALUES (:tenant, :account, CAST(:calendar AS jsonb), 1)
                    ON CONFLICT DO NOTHING RETURNING version
                """
            else:
                statement = f"""
                    UPDATE {WORKING_CALENDARS} SET calendar=CAST(:calendar AS jsonb), version=version+1
                    WHERE tenant_id=:tenant AND account_id=:account AND version=:version RETURNING version
                """
            version = await ctx.session.scalar(text(statement), params)
            if version is None:
                raise HTTPException(409, "working_calendar_version_conflict")
            await record(auth, "inbox.calendar_saved", account_id)
            await finish_change(ctx)
            return CalendarState(calendar=body.calendar, version=version, can_manage=True)

    @routes.post("/preview", response_model=WorkingDeadline)
    async def preview_calendar(account_id: UUID, body: CalendarPreview, request: Request, auth=Depends(authenticate)):
        key, member = await catalog_read_scope(auth, request, account_id)
        try:
            result = await run_in_threadpool(working_deadline, body.calendar, body.start_at, body.working_minutes)
        except OverflowError:
            raise HTTPException(422, "working_calendar_date_out_of_range") from None
        await read_deadlines(auth, request, key, member)
        return result

    return routes
