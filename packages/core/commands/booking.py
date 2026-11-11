"""Booking commands (task A2): hold, release, expire, create, confirm, cancel, reschedule.

Every command runs inside the command bus's one transaction. Slots are claimed in Postgres
first, and the exclusion constraint settles races (rule 4); a lost race is SLOT_TAKEN. The
claim covers the appointment type's buffer through `occupied_until` (migration 0002).

Holds live in the booking table with status `held` until `hold_expires_at`. Stale holds for
the same host and time are expired in the same transaction before a new claim, and the worker
also runs `slot.expire_holds`.
"""

import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, select, update

from packages.contracts.commands import SlotHold, SlotHoldResult
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.availability import is_bookable, load_availability
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import appointment_type, booking, client, host, org

HOLD_MINUTES = 10
AGENT_LEAD = timedelta(minutes=30)


def register(bus: CommandBus) -> None:
    bus.register("slot.hold", slot_hold)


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
