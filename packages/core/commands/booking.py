"""Booking commands (task A2): hold, release, expire, create, confirm, cancel, reschedule.

Every command runs inside the command bus's one transaction. Slots are claimed in Postgres
first, and the exclusion constraint settles races (rule 4); a lost race is SLOT_TAKEN. The
claim covers the appointment type's buffer through `occupied_until` (migration 0002). Google
and reminders are side effects (booking_effects.py): outbox rows that run after commit.

Holds live in the booking table with status `held` until `hold_expires_at`. Stale holds for
the same host and time are expired in the same transaction before a new claim, and the worker
also runs `slot.expire_holds`.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, select, update

from packages.contracts.commands import (
    BookingApprove,
    BookingCancel,
    BookingConfirm,
    BookingCreate,
    BookingDecline,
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
from packages.contracts.events import EventType
from packages.core.availability import is_bookable, load_availability, needs_approval
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands import booking_effects as effects
from packages.db.schema import (
    appointment_service,
    appointment_type,
    booking,
    client,
    host,
    item,
    org,
)

HOLD_MINUTES = 10
REQUEST_MINUTES = 120  # J9: an unanswered request lapses after this, never past the visit
AGENT_LEAD = timedelta(minutes=30)

_LIVE: tuple[BookingStatus, ...] = ("booked", "confirmed")


def register(bus: CommandBus) -> None:
    bus.register("slot.hold", slot_hold)
    bus.register("slot.release", slot_release)
    bus.register("slot.expire_holds", slot_expire_holds)
    bus.register("booking.create", booking_create)
    bus.register("booking.confirm", booking_confirm)
    bus.register("booking.cancel", booking_cancel)
    bus.register("booking.reschedule", booking_reschedule)
    bus.register("booking.approve", booking_approve)
    bus.register("booking.decline", booking_decline)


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
    _check_service(ctx, inp.appointment_type_id, inp.service_id)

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
            service_id=inp.service_id,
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
    lapsed = ctx.conn.execute(
        update(booking)
        .where(
            booking.c.org_id == ctx.org_id,
            booking.c.status == "requested",
            booking.c.request_expires_at <= _now(ctx),
        )
        .values(status="expired", version=booking.c.version + 1, updated_at=func.now())
        .returning(booking.c.id, booking.c.client_id)
    ).all()
    for row in lapsed:
        ctx.emit(
            EventType.BOOKING_REQUEST_LAPSED, "booking", row.id, before={"status": "requested"}
        )
        _answer_request_items(ctx, row.id, follow_up="request_lapsed", client_id=row.client_id)
    return CountResult(count=len(expired) + len(lapsed))


# --- Bookings ------------------------------------------------------------------------------


def booking_create(ctx: CommandContext, inp: BookingCreate) -> BookingResult:
    hold = _own_booking(ctx, inp.hold_id)
    if hold.status != "held":
        raise CommandError(ErrorCode.INVALID_STATE, f"Not a hold: {hold.status}")
    if hold.hold_expires_at <= _now(ctx):
        raise CommandError(ErrorCode.HOLD_EXPIRED, "The hold has expired")
    if _needs_approval(ctx, hold):
        return _request(ctx, hold)
    created = _set(ctx, hold, status="booked", hold_expires_at=None, calendar_sync_status="pending")
    event_id = ctx.emit(
        EventType.BOOKING_CREATED,
        "booking",
        hold.id,
        before={"status": "held"},
        after={"status": "booked", "starts_at": hold.starts_at},
    )
    effects.sync_calendar(ctx, created, event_id)
    effects.schedule_reminders(ctx, created, event_id, _org(ctx), _now(ctx))
    return _result(created)


def booking_confirm(ctx: CommandContext, inp: BookingConfirm) -> BookingResult:
    ctx.actor.require_patient_if_system()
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
    ctx.actor.require_patient_if_system()
    current = _own_booking(ctx, inp.booking_id, expected_version=inp.expected_version)
    if current.status not in (*_LIVE, "requested"):
        raise CommandError(ErrorCode.INVALID_STATE, f"Cannot cancel a {current.status} booking")
    if current.status == "requested":
        _answer_request_items(ctx, current.id)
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
    effects.cancel_reminders(ctx, current.id)
    effects.sync_calendar(ctx, cancelled, event_id)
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
        service_id=hold.service_id,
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
        # host_id lets Google sync remove the event from the doctor it moved away from.
        before={
            "status": current.status,
            "starts_at": current.starts_at,
            "host_id": current.host_id,
        },
        after={"status": status, "starts_at": hold.starts_at, "hold_id": hold.id},
    )
    effects.cancel_reminders(ctx, current.id)
    effects.sync_calendar(ctx, moved, event_id)
    effects.schedule_reminders(ctx, moved, event_id, _org(ctx), _now(ctx))
    return _result(moved)


# --- Requests (J9) --------------------------------------------------------------------------


def booking_approve(ctx: CommandContext, inp: BookingApprove) -> BookingResult:
    """Yes to a request: it becomes `booked`, takes its slot, goes to Google, and the patient
    gets the confirmation. If another booking took the slot first, the exclusion constraint
    refuses this one (SLOT_TAKEN) and the request stays as it was."""
    current = _own_request(ctx, inp.booking_id, inp.expected_version)
    if current.request_expires_at <= _now(ctx):
        raise CommandError(ErrorCode.INVALID_STATE, "This request has lapsed")
    approved = _set(
        ctx, current, status="booked", request_expires_at=None, calendar_sync_status="pending"
    )  # the exclusion constraint raises here if the time is taken: SLOT_TAKEN
    event_id = ctx.emit(
        EventType.BOOKING_APPROVED,
        "booking",
        current.id,
        before={"status": "requested"},
        after={"status": "booked", "starts_at": current.starts_at},
    )
    _answer_request_items(ctx, current.id)
    effects.sync_calendar(ctx, approved, event_id)
    effects.schedule_reminders(ctx, approved, event_id, _org(ctx), _now(ctx))
    effects.confirm_now(ctx, approved, event_id)
    return _result(approved)


def booking_decline(ctx: CommandContext, inp: BookingDecline) -> BookingResult:
    """No to a request. The desk gets a task to tell the patient and offer other times."""
    current = _own_request(ctx, inp.booking_id, inp.expected_version)
    declined = _set(ctx, current, status="declined", request_expires_at=None)
    ctx.emit(
        EventType.BOOKING_DECLINED,
        "booking",
        current.id,
        before={"status": "requested"},
        after={"status": "declined", "has_reason": bool(inp.reason)},
    )
    _answer_request_items(
        ctx, current.id, follow_up="request_declined", client_id=current.client_id
    )
    return _result(declined)


def _needs_approval(ctx: CommandContext, hold: Row[Any]) -> bool:
    availability = load_availability(
        ctx.conn, ctx.org_id, hold.host_id, hold.starts_at, hold.ends_at
    )
    tz = ZoneInfo(_org(ctx).timezone)
    return needs_approval(availability, hold.appointment_type_id, hold.starts_at, hold.ends_at, tz)


def _request(ctx: CommandContext, hold: Row[Any]) -> BookingResult:
    """The hold becomes a request. It stops holding the slot, so others may ask too."""
    now = _now(ctx)
    wait = timedelta(minutes=_setting(_org(ctx), "request_minutes", REQUEST_MINUTES))
    expires_at = min(now + wait, hold.starts_at - timedelta(hours=1))
    if expires_at <= now:  # a visit within the hour: the request may wait until it starts
        expires_at = hold.starts_at
    requested = _set(
        ctx,
        hold,
        status="requested",
        hold_expires_at=None,
        request_expires_at=expires_at,
        calendar_sync_status="not_required",
    )
    ctx.emit(
        EventType.BOOKING_REQUESTED,
        "booking",
        hold.id,
        before={"status": "held"},
        after={"status": "requested", "starts_at": hold.starts_at, "expires_at": expires_at},
    )
    _open_item(ctx, hold.id, hold.client_id, "approval", "approval_request")
    return _result(requested)


def _own_request(
    ctx: CommandContext, booking_id: uuid.UUID, expected_version: int | None
) -> Row[Any]:
    """A request in this org; a doctor may answer only their own."""
    current = _own_booking(ctx, booking_id, expected_version=expected_version)
    if current.status != "requested":
        raise CommandError(ErrorCode.INVALID_STATE, f"Not a request: {current.status}")
    if ctx.actor.type == "host":
        doctor = ctx.conn.execute(
            select(host.c.user_id).where(host.c.org_id == ctx.org_id, host.c.id == current.host_id)
        ).scalar_one_or_none()
        if doctor != ctx.actor.id:
            raise CommandError(ErrorCode.FORBIDDEN, "A doctor answers only their own requests")
    return current


def _open_item(
    ctx: CommandContext, booking_id: uuid.UUID, client_id: uuid.UUID, kind: str, reason: str
) -> None:
    contact_id = ctx.conn.execute(
        select(client.c.contact_id).where(client.c.id == client_id)
    ).scalar_one()
    item_id = uuid.uuid4()
    ctx.conn.execute(
        item.insert().values(
            id=item_id,
            org_id=ctx.org_id,
            type=kind,
            priority="normal",
            reason=reason,
            contact_id=contact_id,
            booking_id=booking_id,
        )
    )
    ctx.emit(
        EventType.ITEM_CREATED,
        "item",
        item_id,
        after={"type": kind, "reason": reason, "booking_id": booking_id},
    )


def _answer_request_items(
    ctx: CommandContext,
    booking_id: uuid.UUID,
    *,
    follow_up: str | None = None,
    client_id: uuid.UUID | None = None,
) -> None:
    """The request is answered: its desk item is done. A no or a lapse opens a task to tell
    the patient, since the desk chooses what to offer them next."""
    ctx.conn.execute(
        update(item)
        .where(
            item.c.org_id == ctx.org_id,
            item.c.booking_id == booking_id,
            item.c.reason == "approval_request",
            item.c.status.in_(("open", "claimed")),
        )
        .values(status="done")
    )
    if follow_up is not None and client_id is not None:
        _open_item(ctx, booking_id, client_id, "task", follow_up)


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


def _check_service(ctx: CommandContext, type_id: uuid.UUID, service_id: uuid.UUID | None) -> None:
    """A type with active services is booked as one of them; one without, as itself (0011).

    The database also refuses a service from another visit type (booking_service_of_type).
    """
    offered = set(
        ctx.conn.execute(
            select(appointment_service.c.id).where(
                appointment_service.c.org_id == ctx.org_id,
                appointment_service.c.appointment_type_id == type_id,
                appointment_service.c.active,
            )
        ).scalars()
    )
    if service_id is None and offered:
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Pick a service for this visit type")
    if service_id is not None and service_id not in offered:
        raise CommandError(ErrorCode.NOT_FOUND, "No such service")


def _own_client(ctx: CommandContext, client_id: uuid.UUID) -> None:
    """The client must be in this org and, for an agent, on the contact it acts for."""
    query = select(client.c.id).where(client.c.org_id == ctx.org_id, client.c.id == client_id)
    if ctx.actor.for_one_patient:
        query = query.where(client.c.contact_id == _agent_contact(ctx))
    if ctx.conn.execute(query).first() is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such patient")


def _own_booking(
    ctx: CommandContext, booking_id: uuid.UUID, *, expected_version: int | None = None
) -> Row[Any]:
    """Lock a booking in this org; an agent, or a guard acting for a patient, sees only that
    contact's bookings."""
    query = (
        select(booking)
        .where(booking.c.org_id == ctx.org_id, booking.c.id == booking_id)
        .with_for_update()
    )
    if ctx.actor.for_one_patient:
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


def _result(row: Row[Any]) -> BookingResult:
    return BookingResult(
        booking_id=row.id,
        status=row.status,
        starts_at=row.starts_at,
        ends_at=row.ends_at,
        version=row.version,
    )
