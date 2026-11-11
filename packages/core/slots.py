"""Slot search (task A3): open times for an appointment type, in the clinic's time zone.

A slot is open when it sits inside a doctor's weekly hours (or extra hours), is not blocked or
busy in Google, and does not overlap an active booking or live hold, buffer included. The grid
steps by duration plus buffer from the start of each window, so neighbouring slots never
collide in the double-booking constraint.

Search results are a suggestion: a slot can still be taken before it is held, and slot.hold
settles that race (SLOT_TAKEN).
"""

import uuid
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, and_, func, or_, select

from packages.contracts.commands import ACTIVE_BOOKING_STATUSES
from packages.core.availability import HostAvailability, Interval, is_bookable, load_availability
from packages.db.schema import appointment_type, booking, host, org

AGENT_LEAD = timedelta(minutes=30)
HORIZON = timedelta(days=14)
MAX_SLOTS = 9


@dataclass(frozen=True)
class OpenSlot:
    host_id: uuid.UUID
    host_name: str
    starts_at: datetime
    ends_at: datetime


def candidate_starts(
    availability: HostAvailability,
    appointment_type_id: uuid.UUID,
    first_day: date,
    last_day: date,
    duration: timedelta,
    step: timedelta,
    timezone: ZoneInfo,
) -> Iterator[datetime]:
    """Grid starts from each working window (weekly rules and extra hours), in time order."""
    starts: set[datetime] = set()
    day = first_day
    while day <= last_day:
        for rule in availability.rules:
            if rule.allows(day, appointment_type_id):
                window_start = datetime.combine(day, rule.start, timezone)
                window_end = datetime.combine(day, rule.end, timezone)
                starts.update(_grid(window_start, window_end, duration, step))
        day += timedelta(days=1)
    for extra in availability.extra:
        starts.update(_grid(extra.starts_at, extra.ends_at, duration, step))
    yield from sorted(starts)


def find_slots(
    conn: Connection,
    org_id: uuid.UUID,
    appointment_type_id: uuid.UUID,
    *,
    now: datetime,
    after: datetime | None = None,
    host_id: uuid.UUID | None = None,
    limit: int = MAX_SLOTS,
    lead: timedelta = AGENT_LEAD,
) -> list[OpenSlot]:
    """The next open slots across active doctors, earliest first, at most `limit`."""
    kind = conn.execute(
        select(appointment_type).where(
            appointment_type.c.org_id == org_id,
            appointment_type.c.id == appointment_type_id,
            appointment_type.c.active,
        )
    ).first()
    if kind is None:
        return []
    timezone = ZoneInfo(conn.execute(select(org.c.timezone).where(org.c.id == org_id)).scalar_one())
    duration = timedelta(minutes=kind.duration_min)
    step = duration + timedelta(minutes=kind.buffer_min)
    earliest = max(after or now, now + lead)
    until = earliest + HORIZON

    hosts = select(host.c.id, host.c.display_name).where(host.c.org_id == org_id, host.c.active)
    if host_id is not None:
        hosts = hosts.where(host.c.id == host_id)

    found: list[OpenSlot] = []
    for doctor in conn.execute(hosts.order_by(host.c.display_name)):
        availability = load_availability(conn, org_id, doctor.id, earliest, until)
        taken = _taken(conn, org_id, doctor.id, earliest, until, now)
        starts = candidate_starts(
            availability,
            appointment_type_id,
            earliest.astimezone(timezone).date(),
            until.astimezone(timezone).date(),
            duration,
            step,
            timezone,
        )
        mine = 0  # each doctor's first `limit` slots are enough for the overall first `limit`
        for start in starts:
            if mine >= limit:
                break
            if start < earliest or start >= until:
                continue
            end = start + duration
            if any(t.overlaps(start, start + step) for t in taken):
                continue
            if is_bookable(availability, appointment_type_id, start, end, timezone):
                found.append(OpenSlot(doctor.id, doctor.display_name, start, end))
                mine += 1
    found.sort(key=lambda s: (s.starts_at, s.host_name))
    return found[:limit]


def _grid(
    window_start: datetime, window_end: datetime, duration: timedelta, step: timedelta
) -> Iterator[datetime]:
    start = window_start
    while start + duration <= window_end:
        yield start
        start += step


def _taken(
    conn: Connection,
    org_id: uuid.UUID,
    host_id: uuid.UUID,
    starts_at: datetime,
    ends_at: datetime,
    now: datetime,
) -> Sequence[Interval]:
    """Active bookings and live holds for one doctor, each with its buffer."""
    occupied_until = func.coalesce(booking.c.occupied_until, booking.c.ends_at)
    rows = conn.execute(
        select(booking.c.starts_at, occupied_until.label("until")).where(
            booking.c.org_id == org_id,
            booking.c.host_id == host_id,
            booking.c.status.in_(ACTIVE_BOOKING_STATUSES),
            booking.c.is_overbook.is_(False),
            or_(booking.c.status != "held", booking.c.hold_expires_at > now),
            and_(booking.c.starts_at < ends_at, occupied_until > starts_at),
        )
    ).all()
    return [Interval(r.starts_at, r.until) for r in rows]
