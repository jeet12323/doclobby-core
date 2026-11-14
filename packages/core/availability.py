"""Is a time bookable for a host? Weekly hours, one-off exceptions, and Google busy time.

The check is a pure function over loaded rows, so slot search (task A3) reuses it. Active
bookings are not checked here: the exclusion constraint settles those, race-free (rule 4).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, and_, select

from packages.db.schema import availability_exception, availability_rule, busy_interval


@dataclass(frozen=True)
class Rule:
    weekday: int  # 0 = Monday, as in the contract
    start: time
    end: time
    appointment_type_ids: frozenset[uuid.UUID]  # empty = every type
    valid_from: date | None
    valid_to: date | None
    needs_approval: bool = False  # J9

    def allows(self, day: date, appointment_type_id: uuid.UUID) -> bool:
        return (
            day.weekday() == self.weekday
            and (not self.appointment_type_ids or appointment_type_id in self.appointment_type_ids)
            and (self.valid_from is None or day >= self.valid_from)
            and (self.valid_to is None or day <= self.valid_to)
        )


@dataclass(frozen=True)
class Interval:
    starts_at: datetime
    ends_at: datetime
    needs_approval: bool = False  # J9: extra time only

    def overlaps(self, starts_at: datetime, ends_at: datetime) -> bool:
        return self.starts_at < ends_at and starts_at < self.ends_at

    def covers(self, starts_at: datetime, ends_at: datetime) -> bool:
        return self.starts_at <= starts_at and ends_at <= self.ends_at


@dataclass(frozen=True)
class HostAvailability:
    rules: Sequence[Rule]
    extra: Sequence[Interval]
    blocked: Sequence[Interval]
    busy: Sequence[Interval]


def is_bookable(
    availability: HostAvailability,
    appointment_type_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
    timezone: ZoneInfo,
) -> bool:
    """True if [starts_at, ends_at) sits inside working hours and nothing blocks it."""
    if any(i.overlaps(starts_at, ends_at) for i in (*availability.blocked, *availability.busy)):
        return False
    if any(i.covers(starts_at, ends_at) for i in availability.extra):
        return True
    local_start, local_end = starts_at.astimezone(timezone), ends_at.astimezone(timezone)
    day = local_start.date()
    if local_end.date() != day and local_end.time() != time(0):
        return False  # a visit never crosses midnight
    for rule in availability.rules:
        if not rule.allows(day, appointment_type_id):
            continue
        window_start = datetime.combine(day, rule.start, timezone)
        window_end = datetime.combine(day, rule.end, timezone)
        if window_start <= local_start and local_end <= window_end:
            return True
    return False


def needs_approval(
    availability: HostAvailability,
    appointment_type_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
    timezone: ZoneInfo,
) -> bool:
    """True if the hours this bookable time sits in wait for the doctor or the desk (J9).

    Extra time decides when it covers the time; otherwise the weekly session does.
    """
    for extra in availability.extra:
        if extra.covers(starts_at, ends_at):
            return extra.needs_approval
    local_start, local_end = starts_at.astimezone(timezone), ends_at.astimezone(timezone)
    day = local_start.date()
    for rule in availability.rules:
        if not rule.allows(day, appointment_type_id):
            continue
        window_start = datetime.combine(day, rule.start, timezone)
        window_end = datetime.combine(day, rule.end, timezone)
        if window_start <= local_start and local_end <= window_end:
            return rule.needs_approval
    return False


def load_availability(
    conn: Connection,
    org_id: uuid.UUID,
    host_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
) -> HostAvailability:
    """Load one host's rules, and the exceptions and busy times near [starts_at, ends_at)."""
    # A day of margin either side covers any clinic time zone.
    near_start, near_end = starts_at - timedelta(days=1), ends_at + timedelta(days=1)
    rules = [
        Rule(
            r.weekday,
            r.start_time,
            r.end_time,
            frozenset(r.appointment_type_ids or ()),
            r.valid_from,
            r.valid_to,
            r.needs_approval,
        )
        for r in conn.execute(
            select(availability_rule).where(
                availability_rule.c.org_id == org_id, availability_rule.c.host_id == host_id
            )
        )
    ]
    exceptions = conn.execute(
        select(availability_exception).where(
            availability_exception.c.org_id == org_id,
            availability_exception.c.host_id == host_id,
            and_(
                availability_exception.c.starts_at < near_end,
                availability_exception.c.ends_at > near_start,
            ),
        )
    ).all()
    busy = conn.execute(
        select(busy_interval.c.starts_at, busy_interval.c.ends_at).where(
            busy_interval.c.org_id == org_id,
            busy_interval.c.host_id == host_id,
            busy_interval.c.starts_at < near_end,
            busy_interval.c.ends_at > near_start,
        )
    ).all()
    return HostAvailability(
        rules=rules,
        extra=[
            Interval(e.starts_at, e.ends_at, e.needs_approval)
            for e in exceptions
            if e.kind == "extra"
        ],
        blocked=[Interval(e.starts_at, e.ends_at) for e in exceptions if e.kind == "blocked"],
        busy=[Interval(b.starts_at, b.ends_at) for b in busy],
    )
