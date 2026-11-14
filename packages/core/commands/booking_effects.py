"""Booking side effects: outbox rows that the worker runs after the command commits.

Google Calendar and WhatsApp are never called inside a transaction (rule 1, ACID durable).
The booking commands add these rows in the same transaction as the state change, so a
booking and its sync and reminders are written together or not at all.
"""

import uuid
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, update

from packages.contracts.events import (
    CalendarEventPayload,
    Destination,
    HoursSyncPayload,
    ReminderKey,
    ReminderPayload,
)
from packages.core.bus import CommandContext
from packages.db.schema import outbox

# Reminder defaults; a clinic overrides them in org.settings["reminders"].
DAY_BEFORE_AT = time(8, 0)
SAME_DAY_HOURS_BEFORE = 3


def sync_calendar(ctx: CommandContext, row: Row[Any], event_id: uuid.UUID) -> None:
    """One outbox row per change; the handler reconciles the booking's current state."""
    ctx.enqueue(
        Destination.GCAL_SYNC_BOOKING,
        CalendarEventPayload(booking_id=row.id),
        event_id=event_id,
        entity_id=row.id,
    )


def sync_hours(ctx: CommandContext, host_id: uuid.UUID, event_id: uuid.UUID) -> None:
    """Rewrite the doctor's open hours in Google; the handler reads the hours as they are then."""
    ctx.enqueue(
        Destination.GCAL_SYNC_HOURS,
        HoursSyncPayload(host_id=host_id),
        event_id=event_id,
        entity_id=host_id,
    )


def schedule_reminders(
    ctx: CommandContext, row: Row[Any], event_id: uuid.UUID, clinic: Row[Any], now: datetime
) -> None:
    """Day-before and same-day reminders. A time already past is skipped, never sent late."""
    tz = ZoneInfo(clinic.timezone)
    reminders = (clinic.settings or {}).get("reminders", {})
    day_before_at = parse_time(reminders.get("day_before_at"), DAY_BEFORE_AT)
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
    for key, send_at in send_times.items():
        if send_at <= now:
            continue
        ctx.enqueue(
            Destination.WHATSAPP_REMINDER,
            ReminderPayload(booking_id=row.id, template_key=key, starts_at=row.starts_at),
            event_id=event_id,
            entity_id=row.id,
            # One reminder per booking, template, and appointment time.
            dedupe_key=f"reminder:{row.id}:{key}:{row.starts_at.isoformat()}",
            available_at=send_at,
        )


def confirm_now(ctx: CommandContext, row: Row[Any], event_id: uuid.UUID) -> None:
    """An approved request: the confirmation goes out now, by template, inside the 24-hour
    window as a session message, or else as a desk call (the reminder handler decides)."""
    ctx.enqueue(
        Destination.WHATSAPP_REMINDER,
        ReminderPayload(
            booking_id=row.id, template_key="appointment_confirmation", starts_at=row.starts_at
        ),
        event_id=event_id,
        entity_id=row.id,
        dedupe_key=f"approved:{row.id}:{row.starts_at.isoformat()}",
    )


def cancel_reminders(ctx: CommandContext, booking_id: uuid.UUID) -> None:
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


def parse_time(value: object, default: time) -> time:
    try:
        return time.fromisoformat(str(value)) if value else default
    except ValueError:
        return default
