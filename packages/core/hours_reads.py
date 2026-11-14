"""The doctor's calendar (J8): open hours per date, one-off time, Google busy time, and visits.

The server does the expanding, so the screen never works out which weeks a rule falls on:

- a weekly rule opens its hours on each date it covers (every week, or every other week
  counted from the week of `valid_from`);
- extra time (`extra` in the database, `open` in the contract) adds a block of its own;
- closed time (`blocked`, `closed` in the contract) is cut out of every block it overlaps.

Busy time from Google is listed apart, times only, never what it is. Visits are the doctor's
live ones in the range. Writes go through the availability commands.
"""

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Row, func, select

from packages.contracts.reads_calendar import (
    BusyInterval,
    FreeTime,
    HostCalendar,
    HoursBlock,
    HoursException,
    HoursRule,
)
from packages.core import desk
from packages.db.schema import availability_exception, availability_rule, booking, busy_interval
from packages.db.schema import host as host_table

KIND = {"extra": "open", "blocked": "closed"}  # database word -> contract word
MAX_DAYS = 62
MIN_FREE = timedelta(minutes=5)  # shorter scraps are not worth a green block
# Bookings that hold their time; an expired hold is "expired", so it frees it.
TAKES_TIME = ("held", "booked", "confirmed", "arrived", "in_consult", "completed", "no_show")


def host_calendar(
    conn: Connection,
    org_id: uuid.UUID,
    host_id: uuid.UUID,
    first: date,
    last: date,
    timezone: ZoneInfo,
    now: datetime | None = None,
) -> HostCalendar | None:
    """`first` to `last`, both included, in the clinic's time zone; None for no such doctor."""
    found = conn.execute(
        select(host_table.c.id).where(host_table.c.org_id == org_id, host_table.c.id == host_id)
    ).first()
    if found is None:
        return None
    start = datetime.combine(first, time(), timezone)
    end = datetime.combine(last + timedelta(days=1), time(), timezone)

    rules = _rules(conn, org_id, host_id)
    exceptions = conn.execute(
        select(availability_exception)
        .where(
            availability_exception.c.org_id == org_id,
            availability_exception.c.host_id == host_id,
            availability_exception.c.starts_at < end,
            availability_exception.c.ends_at > start,
        )
        .order_by(availability_exception.c.starts_at)
    ).all()
    closed = [(e.starts_at, e.ends_at) for e in exceptions if e.kind == "blocked"]

    hours: list[HoursBlock] = []
    day = first
    while day <= last:
        for rule in rules:
            if _covers(rule, day):
                block = HoursBlock(
                    starts_at=datetime.combine(day, rule.start_time, timezone),
                    ends_at=datetime.combine(day, rule.end_time, timezone),
                    appointment_type_ids=rule.appointment_type_ids,
                    rule_id=rule.rule_id,
                    series_id=rule.series_id,
                    needs_approval=rule.needs_approval,
                )
                hours.extend(_cut(block, closed))
        day += timedelta(days=1)
    for e in exceptions:
        if e.kind == "extra":
            block = HoursBlock(
                starts_at=e.starts_at,
                ends_at=e.ends_at,
                exception_id=e.id,
                needs_approval=e.needs_approval,
            )
            hours.extend(_cut(block, closed))
    hours.sort(key=lambda b: b.starts_at)

    busy = conn.execute(
        select(busy_interval.c.starts_at, busy_interval.c.ends_at)
        .where(
            busy_interval.c.org_id == org_id,
            busy_interval.c.host_id == host_id,
            busy_interval.c.starts_at < end,
            busy_interval.c.ends_at > start,
        )
        .order_by(busy_interval.c.starts_at)
    ).all()
    visits = conn.execute(
        desk.booking_query(org_id)
        .where(
            booking.c.host_id == host_id,
            booking.c.starts_at >= start,
            booking.c.starts_at < end,
            booking.c.status.in_(desk.ON_THE_BOARD),
        )
        .order_by(booking.c.starts_at)
    ).all()

    taken = conn.execute(
        select(booking.c.starts_at, booking.c.occupied_until, booking.c.ends_at).where(
            booking.c.org_id == org_id,
            booking.c.host_id == host_id,
            booking.c.status.in_(TAKES_TIME),
            booking.c.starts_at < end,
            func.coalesce(booking.c.occupied_until, booking.c.ends_at) > start,
        )
    ).all()
    gone = [(start, now)] if now is not None and now > start else []
    blocking = (
        gone
        + [(t.starts_at, t.occupied_until or t.ends_at) for t in taken]
        + [(b.starts_at, b.ends_at) for b in busy]
    )
    free = [
        FreeTime(starts_at=p.starts_at, ends_at=p.ends_at)
        for block in hours
        for p in _cut(block, blocking)
        if p.ends_at - p.starts_at >= MIN_FREE
    ]

    return HostCalendar(
        host_id=host_id,
        from_date=first,
        to_date=last,
        timezone=str(timezone),
        rules=rules,
        hours=hours,
        exceptions=[
            HoursException(
                exception_id=e.id,
                starts_at=e.starts_at,
                ends_at=e.ends_at,
                kind=KIND[e.kind],
                reason=e.reason,
                needs_approval=e.needs_approval,
            )
            for e in exceptions
        ],
        busy=[BusyInterval(starts_at=b.starts_at, ends_at=b.ends_at) for b in busy],
        visits=[desk.day_booking(v) for v in visits],
        free=free,
    )


def _rules(conn: Connection, org_id: uuid.UUID, host_id: uuid.UUID) -> list[HoursRule]:
    t = availability_rule
    rows = conn.execute(
        select(t)
        .where(t.c.org_id == org_id, t.c.host_id == host_id)
        .order_by(t.c.weekday, t.c.start_time)
    )
    return [_rule(r) for r in rows]


def _rule(row: Row[Any]) -> HoursRule:
    return HoursRule(
        rule_id=row.id,
        series_id=row.series_id,
        interval_weeks=row.interval_weeks,
        weekday=row.weekday,
        start_time=row.start_time,
        end_time=row.end_time,
        appointment_type_ids=list(row.appointment_type_ids or []),
        # A rule saved without a start date counts from the day it was saved.
        valid_from=row.valid_from or row.created_at.date(),
        valid_to=row.valid_to,
        needs_approval=row.needs_approval,
    )


def _covers(rule: HoursRule, day: date) -> bool:
    if day.weekday() != rule.weekday or day < rule.valid_from:
        return False
    if rule.valid_to is not None and day > rule.valid_to:
        return False
    first_monday = rule.valid_from - timedelta(days=rule.valid_from.weekday())
    weeks = (day - first_monday).days // 7
    return weeks % max(rule.interval_weeks, 1) == 0


def _cut(block: HoursBlock, closed: list[tuple[datetime, datetime]]) -> list[HoursBlock]:
    """The block with every closed stretch taken out: none, one or several pieces."""
    pieces = [(block.starts_at, block.ends_at)]
    for c_start, c_end in closed:
        nxt: list[tuple[datetime, datetime]] = []
        for p_start, p_end in pieces:
            if c_end <= p_start or p_end <= c_start:
                nxt.append((p_start, p_end))
                continue
            if p_start < c_start:
                nxt.append((p_start, c_start))
            if c_end < p_end:
                nxt.append((c_end, p_end))
        pieces = nxt
    return [block.model_copy(update={"starts_at": s, "ends_at": e}) for s, e in pieces]
