"""Booking commands (task A2): hold, release, expire, create, confirm, cancel, reschedule.

Every command runs inside the command bus's one transaction. Slots are claimed in Postgres
first, and the exclusion constraint settles races (rule 4); a lost race is SLOT_TAKEN. The
claim covers the appointment type's buffer through `occupied_until` (migration 0002). Google
and reminders are side effects: they go to the outbox and run after commit (rule 1).

Holds live in the booking table with status `held` until `hold_expires_at`. Stale holds for
the same host and time are expired in the same transaction before a new claim, and the worker
also runs `slot.expire_holds`.
"""

import uuid
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, select, update

from packages.contracts.commands import (
    BookingCancel,
    BookingConfirm,
    BookingCreate,
    BookingReschedule,
    BookingResult,
    BookingStatus,
    CountResult,
    SlotExpireHolds,
    SlotHold,
    SlotHoldResult,
    SlotRelease,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import (
    CalendarEventPayload,
    Destination,
    EventType,
    ReminderKey,
    ReminderPayload,
)
from packages.core.availability import is_bookable, load_availability
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import appointment_type, booking, client, host, org, outbox

HOLD_MINUTES = 10
AGENT_LEAD = timedelta(minutes=30)
# Reminder defaults; a clinic overrides them in org.settings["reminders"].
DAY_BEFORE_AT = time(8, 0)
SAME_DAY_HOURS_BEFORE = 3

_LIVE: tuple[BookingStatus, ...] = ("booked", "confirmed")


def register(bus: CommandBus) -> None:
    bus.register("slot.hold", slot_hold)
    bus.register("slot.release", slot_release)
    bus.register("slot.expire_holds", slot_expire_holds)
    bus.register("booking.create", booking_create)
    bus.register("booking.confirm", booking_confirm)
    bus.register("booking.cancel", booking_cancel)
    bus.register("booking.reschedule", booking_reschedule)


# --- Holds ---------------------------------------------------------------------------------


def slot_hold(ctx: CommandContext, inp: SlotHold) -> SlotHoldResult:
    now = _now(ctx)
    clinic = _org(ctx)
    _own_client(ctx, inp.client_id)
    if _active_row(ctx, host, inp.host_id) is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such doctor")
    kind = _active_row(ctx, appointment_type, inp.appointment_type_id)
    if kind is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such appointment type")

    starts_at = inp.starts_at
    ends_at = starts_at + timedelta(minutes=kind.duration_min)
    occupied_until = ends_at + timedelta(minutes=kind.buffer_min)
    earliest = now + (AGENT_LEAD if ctx.actor.type == "agent" else timedelta(0))
    availability = load_availability(ctx.conn, ctx.org_id, inp.host_id, starts_at, ends_at)
    tz = ZoneInfo(clinic.timezone)
    if starts_at < earliest or not is_bookable(
        availability, inp.appointment_type_id, starts_at, ends_at, tz
    ):
        raise CommandError(ErrorCode.SLOT_UNAVAILABLE, "That time is not open")

    _expire_overlapping_holds(ctx, inp.host_id, starts_at, occupied_until, now)
    expires_at = now + timedelta(minutes=_setting(clinic, "hold_minutes", HOLD_MINUTES))
    hold_id = uuid.uuid4()
    ctx.conn.execute(
        booking.insert().values(
            id=hold_id,
            org_id=ctx.org_id,
            host_id=inp.host_id,
            client_id=inp.client_id,
            appointment_type_id=inp.appointment_type_id,
            starts_at=starts_at,
            ends_at=ends_at,
            occupied_until=occupied_until,
            status="held",
            source=ctx.actor.channel,
            hold_expires_at=expires_at,
        )
    )  # the exclusion constraint raises here if the time is taken: SLOT_TAKEN
    ctx.emit(
        EventType.SLOT_HELD,
        "booking",
        hold_id,
        after={"status": "held", "host_id": inp.host_id, "starts_at": starts_at},
    )
    return SlotHoldResult(
        hold_id=hold_id,
        host_id=inp.host_id,
        starts_at=starts_at,
        ends_at=ends_at,
        expires_at=expires_at,
    )


def slot_release(ctx: CommandContext, inp: SlotRelease) -> BookingResult:
    hold = _own_booking(ctx, inp.hold_id)
    if hold.status != "held":
        raise CommandError(ErrorCode.INVALID_STATE, f"Not a hold: {hold.status}")
    changed = _set(ctx, hold, status="released")
    ctx.emit(EventType.SLOT_RELEASED, "booking", hold.id, before={"status": "held"})
    return _result(changed)


def slot_expire_holds(ctx: CommandContext, inp: SlotExpireHolds) -> CountResult:
    expired = ctx.conn.execute(
        update(booking)
        .where(
            booking.c.org_id == ctx.org_id,
            booking.c.status == "held",
            booking.c.hold_expires_at <= _now(ctx),
        )
        .values(status="expired", version=booking.c.version + 1, updated_at=func.now())
        .returning(booking.c.id)
    ).all()
    for row in expired:
        ctx.emit(EventType.SLOT_EXPIRED, "booking", row.id, before={"status": "held"})
    return CountResult(count=len(expired))


# --- Bookings ------------------------------------------------------------------------------


def booking_create(ctx: CommandContext, inp: BookingCreate) -> BookingResult:
    hold = _own_booking(ctx, inp.hold_id)
    if hold.status != "held":
        raise CommandError(ErrorCode.INVALID_STATE, f"Not a hold: {hold.status}")
    if hold.hold_expires_at <= _now(ctx):
        raise CommandError(ErrorCode.HOLD_EXPIRED, "The hold has expired")
    created = _set(ctx, hold, status="booked", hold_expires_at=None, calendar_sync_status="pending")
    event_id = ctx.emit(
        EventType.BOOKING_CREATED,
        "booking",
        hold.id,
        before={"status": "held"},
        after={"status": "booked", "starts_at": hold.starts_at},
    )
    _sync_calendar(ctx, created, event_id)
    _schedule_reminders(ctx, created, event_id)
    return _result(created)


def booking_confirm(ctx: CommandContext, inp: BookingConfirm) -> BookingResult:
    current = _own_booking(ctx, inp.booking_id, expected_version=inp.expected_version)
    if current.status == "confirmed":
        return _result(current)  # a second tap on Confirm changes nothing
    if current.status != "booked":
        raise CommandError(ErrorCode.INVALID_STATE, f"Cannot confirm a {current.status} booking")
    confirmed = _set(ctx, current, status="confirmed")
    ctx.emit(
        EventType.BOOKING_CONFIRMED,
        "booking",
        current.id,
        before={"status": "booked"},
        after={"status": "confirmed"},
    )
    return _result(confirmed)


def booking_cancel(ctx: CommandContext, inp: BookingCancel) -> BookingResult:
    current = _own_booking(ctx, inp.booking_id, expected_version=inp.expected_version)
    if current.status not in _LIVE:
        raise CommandError(ErrorCode.INVALID_STATE, f"Cannot cancel a {current.status} booking")
    cancelled = _set(
        ctx,
        current,
        status="cancelled",
        cancelled_at=func.now(),
        cancel_reason=inp.reason_code,
        calendar_sync_status="pending",
    )
    event_id = ctx.emit(
        EventType.BOOKING_CANCELLED,
        "booking",
        current.id,
        before={"status": current.status},
        after={"status": "cancelled", "reason": inp.reason_code},
    )
    _cancel_reminders(ctx, current.id)
    _sync_calendar(ctx, cancelled, event_id)
    return _result(cancelled)


def booking_reschedule(ctx: CommandContext, inp: BookingReschedule) -> BookingResult:
    current = _own_booking(ctx, inp.booking_id, expected_version=inp.expected_version)
    if current.status not in _LIVE:
        raise CommandError(ErrorCode.INVALID_STATE, f"Cannot move a {current.status} booking")
    hold = _own_booking(ctx, inp.hold_id)
    if hold.status != "held" or hold.client_id != current.client_id:
        raise CommandError(ErrorCode.INVALID_STATE, "The hold is not for this patient")
    if hold.hold_expires_at <= _now(ctx):
        raise CommandError(ErrorCode.HOLD_EXPIRED, "The hold has expired")

    # Free the hold first; the booking then takes its time without a constraint clash.
    _set(ctx, hold, status="released")
    # The patient chose the new time, so it counts as confirmed; staff moves ask again.
    status: BookingStatus = "confirmed" if ctx.actor.type == "agent" else "booked"
    moved = _set(
        ctx,
        current,
        host_id=hold.host_id,
        appointment_type_id=hold.appointment_type_id,
        starts_at=hold.starts_at,
        ends_at=hold.ends_at,
        occupied_until=hold.occupied_until,
        status=status,
        calendar_sync_status="pending",
    )
    event_id = ctx.emit(
        EventType.BOOKING_RESCHEDULED,
        "booking",
        current.id,
        before={"status": current.status, "starts_at": current.starts_at},
        after={"status": status, "starts_at": hold.starts_at, "hold_id": hold.id},
    )
    _cancel_reminders(ctx, current.id)
    _sync_calendar(ctx, moved, event_id)
    _schedule_reminders(ctx, moved, event_id)
    return _result(moved)


# --- Helpers -------------------------------------------------------------------------------


def _now(ctx: CommandContext) -> datetime:
    """The transaction's own clock, so every check in one command agrees."""
    now: datetime = ctx.conn.execute(select(func.now())).scalar_one()
    return now


def _org(ctx: CommandContext) -> Row[Any]:
    return ctx.conn.execute(select(org).where(org.c.id == ctx.org_id)).one()


def _setting(clinic: Row[Any], key: str, default: int) -> int:
    value = (clinic.settings or {}).get(key, default)
    return value if isinstance(value, int) and value > 0 else default


def _active_row(ctx: CommandContext, table: Any, row_id: uuid.UUID) -> Row[Any] | None:
    return ctx.conn.execute(
        select(table).where(table.c.org_id == ctx.org_id, table.c.id == row_id, table.c.active)
    ).first()


def _own_client(ctx: CommandContext, client_id: uuid.UUID) -> None:
    """The client must be in this org and, for an agent, on the contact it acts for."""
    query = select(client.c.id).where(client.c.org_id == ctx.org_id, client.c.id == client_id)
    if ctx.actor.type == "agent":
        query = query.where(client.c.contact_id == _agent_contact(ctx))
    if ctx.conn.execute(query).first() is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such patient")


def _own_booking(
    ctx: CommandContext, booking_id: uuid.UUID, *, expected_version: int | None = None
) -> Row[Any]:
    """Lock a booking in this org; an agent sees only its contact's bookings."""
    query = (
        select(booking)
        .where(booking.c.org_id == ctx.org_id, booking.c.id == booking_id)
        .with_for_update()
    )
    if ctx.actor.type == "agent":
        mine = select(client.c.id).where(client.c.contact_id == _agent_contact(ctx))
        query = query.where(booking.c.client_id.in_(mine))
    row = ctx.conn.execute(query).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such booking")
    if expected_version is not None and expected_version != row.version:
        raise CommandError(
            ErrorCode.VERSION_CONFLICT, "The booking changed", {"current_version": row.version}
        )
    return row


def _agent_contact(ctx: CommandContext) -> uuid.UUID:
    if ctx.actor.contact_id is None:
        raise CommandError(ErrorCode.FORBIDDEN, "Agent has no verified contact")
    return ctx.actor.contact_id


def _expire_overlapping_holds(
    ctx: CommandContext,
    host_id: uuid.UUID,
    starts_at: datetime,
    occupied_until: datetime,
    now: datetime,
) -> None:
    stale = ctx.conn.execute(
        update(booking)
        .where(
            booking.c.org_id == ctx.org_id,
            booking.c.host_id == host_id,
            booking.c.status == "held",
            booking.c.hold_expires_at <= now,
            booking.c.starts_at < occupied_until,
            func.coalesce(booking.c.occupied_until, booking.c.ends_at) > starts_at,
        )
        .values(status="expired", version=booking.c.version + 1, updated_at=func.now())
        .returning(booking.c.id)
    ).all()
    for row in stale:
        ctx.emit(EventType.SLOT_EXPIRED, "booking", row.id, before={"status": "held"})


def _set(ctx: CommandContext, row: Row[Any], **values: Any) -> Row[Any]:
    changed: Row[Any] = ctx.conn.execute(
        update(booking)
        .where(booking.c.id == row.id)
        .values(**values, version=booking.c.version + 1, updated_at=func.now())
        .returning(booking)
    ).one()
    return changed


def _sync_calendar(ctx: CommandContext, row: Row[Any], event_id: uuid.UUID) -> None:
    """One outbox row per change; the handler reconciles the booking's current state."""
    ctx.enqueue(
        Destination.GCAL_SYNC_BOOKING,
        CalendarEventPayload(booking_id=row.id),
        event_id=event_id,
        entity_id=row.id,
    )


def _schedule_reminders(ctx: CommandContext, row: Row[Any], event_id: uuid.UUID) -> None:
    """Day-before and same-day reminders. A time already past is skipped, never sent late."""
    clinic = _org(ctx)
    tz = ZoneInfo(clinic.timezone)
    reminders = (clinic.settings or {}).get("reminders", {})
    day_before_at = _parse_time(reminders.get("day_before_at"), DAY_BEFORE_AT)
    hours_before = reminders.get("same_day_hours_before", SAME_DAY_HOURS_BEFORE)
    if not isinstance(hours_before, int) or hours_before <= 0:
        hours_before = SAME_DAY_HOURS_BEFORE

    local_day = row.starts_at.astimezone(tz).date()
    send_times: dict[ReminderKey, datetime] = {
        "appointment_confirmation": datetime.combine(
            local_day - timedelta(days=1), day_before_at, tz
        ),
        "appointment_same_day": row.starts_at - timedelta(hours=hours_before),
    }
    now = _now(ctx)
    for key, send_at in send_times.items():
        if send_at <= now:
            continue
        ctx.enqueue(
            Destination.WHATSAPP_REMINDER,
            ReminderPayload(booking_id=row.id, template_key=key),
            event_id=event_id,
            entity_id=row.id,
            # One reminder per booking, template, and appointment time.
            dedupe_key=f"reminder:{row.id}:{key}:{row.starts_at.isoformat()}",
            available_at=send_at,
        )


def _cancel_reminders(ctx: CommandContext, booking_id: uuid.UUID) -> None:
    ctx.conn.execute(
        update(outbox)
        .where(
            outbox.c.org_id == ctx.org_id,
            outbox.c.entity_id == booking_id,
            outbox.c.destination == Destination.WHATSAPP_REMINDER,
            outbox.c.status == "pending",
        )
        .values(status="cancelled", updated_at=func.now())
    )


def _parse_time(value: object, default: time) -> time:
    try:
        return time.fromisoformat(str(value)) if value else default
    except ValueError:
        return default


def _result(row: Row[Any]) -> BookingResult:
    return BookingResult(
        booking_id=row.id,
        status=row.status,
        starts_at=row.starts_at,
        ends_at=row.ends_at,
        version=row.version,
    )
