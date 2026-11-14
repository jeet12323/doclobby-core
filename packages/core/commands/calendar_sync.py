"""Google Calendar sync commands (task B4): connect, record a sync, replace busy times.

Google is never called here (ACID: durable). The caller talks to Google first, then runs a
command with what it learned: `apps/api/routes/google.py` runs `calendar.connect_complete`,
and the worker's `gcal.sync_booking` job and busy poll run `calendar.record_sync` and
`calendar.sync_busy`.

When a sync fails for good the booking stays valid: `calendar.record_sync` marks it `failed`
for the board and opens one desk item for it, which a later successful sync closes.

Changing only the calendar sync state never bumps a booking's `version`: the version guards
what the desk acts on (time, status), and a sync landing between loading the board and
pressing Cancel must not turn that Cancel into a VERSION_CONFLICT. Rows are still locked or
updated in one statement, so nothing is read and then written blindly.
"""

import uuid
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.calendar import (
    CalendarConnectComplete,
    CalendarConnectResult,
    CalendarDisconnect,
    CalendarDisconnectResult,
    CalendarRecordSync,
    CalendarRecordSyncResult,
    CalendarSyncBusy,
)
from packages.contracts.commands import CountResult
from packages.contracts.errors import ErrorCode
from packages.contracts.events import CalendarEventPayload, Destination, EventType
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands import booking_effects
from packages.db.schema import booking, busy_interval, calendar_connection, client, host, item

# Google's names for the two calendar scopes Doclobby asks for (packages/gcal/port.py, which
# Core may not import; a test keeps the two lists equal). Without both, sync cannot work.
CALENDAR_SCOPES = frozenset(
    {
        "https://www.googleapis.com/auth/calendar.app.created",
        "https://www.googleapis.com/auth/calendar.freebusy",
    }
)
# A visit that may still be ahead and belongs in the doctor's calendar.
UPCOMING = ("booked", "confirmed", "arrived", "in_consult")
# Where a booking's event belongs: in Google while the visit stands, gone once it does not.
# A hold is in neither: holds never go to Google (rule 1).
SHOWN = (*UPCOMING, "completed", "no_show")
GONE = ("cancelled", "expired", "released")
SYNC_FAILED = "calendar_sync_failed"  # the desk item's reason


def register(bus: CommandBus) -> None:
    bus.register("calendar.connect_complete", calendar_connect_complete)
    bus.register("calendar.disconnect", calendar_disconnect)
    bus.register("calendar.record_sync", calendar_record_sync)
    bus.register("calendar.sync_busy", calendar_sync_busy)


def calendar_disconnect(ctx: CommandContext, inp: CalendarDisconnect) -> CalendarDisconnectResult:
    """Stop Google sync for a doctor. The refresh token is dropped, so nothing reaches Google
    again until they connect anew; their visits stay booked in Doclobby."""
    doctor = ctx.conn.execute(
        select(host.c.user_id)
        .where(host.c.org_id == ctx.org_id, host.c.id == inp.host_id)
        .with_for_update()
    ).first()
    if doctor is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such doctor")
    if ctx.actor.type == "host" and doctor.user_id != ctx.actor.id:
        raise CommandError(ErrorCode.FORBIDDEN, "A doctor may only disconnect their own calendar")
    gone = ctx.conn.execute(
        update(calendar_connection)
        .where(
            calendar_connection.c.org_id == ctx.org_id,
            calendar_connection.c.host_id == inp.host_id,
            calendar_connection.c.status != "disconnected",
        )
        .values(status="disconnected", encrypted_refresh_token=None, updated_at=func.now())
        .returning(calendar_connection.c.id)
    ).first()
    if gone is None:
        raise CommandError(ErrorCode.INVALID_STATE, "Google Calendar is not connected")
    ctx.emit(
        EventType.CALENDAR_DISCONNECTED,
        "calendar_connection",
        gone.id,
        after={"host_id": inp.host_id, "status": "disconnected"},
    )
    return CalendarDisconnectResult(host_id=inp.host_id)


def calendar_connect_complete(
    ctx: CommandContext, inp: CalendarConnectComplete
) -> CalendarConnectResult:
    """Store the doctor's connection, then queue their upcoming visits for Google.

    Connecting again (a new grant, another account, a recreated calendar) replaces the row:
    one connection per doctor. Visits booked before the doctor connected wait as `pending`;
    connecting queues each of them, so they reach the calendar too.
    """
    doctor = ctx.conn.execute(
        select(host.c.id, host.c.active)
        .where(host.c.org_id == ctx.org_id, host.c.id == inp.host_id)
        .with_for_update()
    ).first()
    if doctor is None or not doctor.active:
        raise CommandError(ErrorCode.NOT_FOUND, "No such doctor")
    if not set(inp.granted_scopes) >= CALENDAR_SCOPES:
        raise CommandError(ErrorCode.INVALID_STATE, "Google calendar access was not granted")

    values = {
        "google_email": inp.google_email,
        "encrypted_refresh_token": inp.encrypted_refresh_token,
        "granted_scopes": sorted(set(inp.granted_scopes)),
        "doclobby_calendar_id": inp.doclobby_calendar_id,
        "consent_version": inp.consent_version,
        "consented_at": func.now(),
        "status": "healthy",
    }
    connection_id: uuid.UUID = ctx.conn.execute(
        insert(calendar_connection)
        .values(id=uuid.uuid4(), org_id=ctx.org_id, host_id=inp.host_id, **values)
        .on_conflict_do_update(
            index_elements=[calendar_connection.c.host_id],
            set_={**values, "updated_at": func.now()},
        )
        .returning(calendar_connection.c.id)
    ).scalar_one()

    upcoming = ctx.conn.execute(
        update(booking)
        .where(
            booking.c.org_id == ctx.org_id,
            booking.c.host_id == inp.host_id,
            booking.c.status.in_(UPCOMING),
            booking.c.ends_at > func.now(),
        )
        .values(calendar_sync_status="pending", updated_at=func.now())
        .returning(booking.c.id)
    ).all()
    event_id = ctx.emit(
        EventType.CALENDAR_CONNECTED,
        "calendar_connection",
        connection_id,
        after={"host_id": inp.host_id, "status": "healthy", "visits_to_sync": len(upcoming)},
    )
    for row in upcoming:
        ctx.enqueue(
            Destination.GCAL_SYNC_BOOKING,
            CalendarEventPayload(booking_id=row.id),
            event_id=event_id,
            entity_id=row.id,
        )
    booking_effects.sync_hours(ctx, inp.host_id, event_id)  # and the green open hours
    return CalendarConnectResult(connection_id=connection_id)


def calendar_record_sync(ctx: CommandContext, inp: CalendarRecordSync) -> CalendarRecordSyncResult:
    """Record what the worker did in Google for one booking.

    The outcome must still fit the booking: `synced` (the event is in place) only while the
    visit stands, `deleted` only once it does not. Otherwise the booking changed while the
    worker was talking to Google; that change queued its own sync, which runs next and
    reconciles again, so this outcome is refused as INVALID_STATE.
    """
    row = ctx.conn.execute(
        select(booking.c.id, booking.c.status, booking.c.host_id, booking.c.client_id)
        .where(booking.c.org_id == ctx.org_id, booking.c.id == inp.booking_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such booking")
    if row.status == "held":
        raise CommandError(ErrorCode.INVALID_STATE, "A hold never goes to Google")

    values: dict[str, Any]
    if inp.outcome == "synced":
        if row.status not in SHOWN:
            raise CommandError(ErrorCode.INVALID_STATE, f"The booking is {row.status} now")
        if not inp.google_event_id:
            raise CommandError(ErrorCode.VALIDATION_ERROR, "A synced booking needs its event ID")
        values = {
            "google_event_id": inp.google_event_id,
            "google_etag": inp.google_etag,
            "calendar_sync_status": "synced",
        }
    elif inp.outcome == "deleted":
        if row.status not in GONE:
            raise CommandError(ErrorCode.INVALID_STATE, f"The booking is {row.status} now")
        values = {"google_event_id": None, "google_etag": None, "calendar_sync_status": "synced"}
    else:
        values = {"calendar_sync_status": "failed"}

    ctx.conn.execute(
        update(booking).where(booking.c.id == row.id).values(**values, updated_at=func.now())
    )
    status: str = values["calendar_sync_status"]
    ctx.emit(
        EventType.CALENDAR_BOOKING_SYNCED,
        "booking",
        row.id,
        after={"outcome": inp.outcome, "calendar_sync_status": status, "host_id": row.host_id},
    )
    if inp.outcome == "failed":
        _open_sync_item(ctx, row.id, row.client_id)
    else:
        _close_sync_items(ctx, row.id)
    return CalendarRecordSyncResult(booking_id=row.id, calendar_sync_status=status)


def calendar_sync_busy(ctx: CommandContext, inp: CalendarSyncBusy) -> CountResult:
    """Replace one doctor's Google busy times inside the polled window with what Google said."""
    if inp.window_to <= inp.window_from or any(i.ends_at <= i.starts_at for i in inp.intervals):
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Busy times must end after they start")
    link = ctx.conn.execute(
        select(calendar_connection.c.id, calendar_connection.c.status)
        .where(
            calendar_connection.c.org_id == ctx.org_id,
            calendar_connection.c.host_id == inp.host_id,
        )
        .with_for_update()
    ).first()
    if link is None or link.status != "healthy":
        raise CommandError(ErrorCode.INVALID_STATE, "This doctor's calendar is not connected")

    ctx.conn.execute(
        delete(busy_interval).where(
            busy_interval.c.org_id == ctx.org_id,
            busy_interval.c.host_id == inp.host_id,
            busy_interval.c.starts_at < inp.window_to,
            busy_interval.c.ends_at > inp.window_from,
        )
    )
    inside = [
        {
            "org_id": ctx.org_id,
            "host_id": inp.host_id,
            "starts_at": b.starts_at,
            "ends_at": b.ends_at,
        }
        for b in inp.intervals
        if b.starts_at < inp.window_to and b.ends_at > inp.window_from
    ]
    if inside:
        ctx.conn.execute(busy_interval.insert(), inside)
    ctx.conn.execute(
        update(calendar_connection)
        .where(calendar_connection.c.id == link.id)
        .values(busy_synced_at=func.now(), updated_at=func.now())
    )
    ctx.emit(
        EventType.CALENDAR_BUSY_SYNCED,
        "calendar_connection",
        link.id,
        after={
            "host_id": inp.host_id,
            "count": len(inside),
            "window_from": inp.window_from,
            "window_to": inp.window_to,
        },
    )
    return CountResult(count=len(inside))


def _open_sync_item(ctx: CommandContext, booking_id: uuid.UUID, client_id: uuid.UUID) -> None:
    """One open desk item per booking whose sync failed. The booking's row lock serialises."""
    already = ctx.conn.execute(
        select(item.c.id).where(
            item.c.org_id == ctx.org_id,
            item.c.booking_id == booking_id,
            item.c.reason == SYNC_FAILED,
            item.c.status.in_(("open", "claimed")),
        )
    ).first()
    if already is not None:
        return
    contact_id = ctx.conn.execute(
        select(client.c.contact_id).where(client.c.id == client_id)
    ).scalar_one()
    item_id = uuid.uuid4()
    ctx.conn.execute(
        item.insert().values(
            id=item_id,
            org_id=ctx.org_id,
            type="task",
            priority="normal",
            reason=SYNC_FAILED,
            contact_id=contact_id,
            booking_id=booking_id,
        )
    )
    ctx.emit(
        EventType.ITEM_CREATED,
        "item",
        item_id,
        after={"type": "task", "reason": SYNC_FAILED, "booking_id": booking_id},
    )


def _close_sync_items(ctx: CommandContext, booking_id: uuid.UUID) -> None:
    """A sync that worked closes the booking's failed-sync item: nothing is left to do."""
    closed = ctx.conn.execute(
        update(item)
        .where(
            item.c.org_id == ctx.org_id,
            item.c.booking_id == booking_id,
            item.c.reason == SYNC_FAILED,
            item.c.status.in_(("open", "claimed")),
        )
        .values(status="done", resolved_at=func.now())
        .returning(item.c.id)
    ).all()
    for done in closed:
        ctx.emit(EventType.ITEM_RESOLVED, "item", done.id, after={"status": "done"})
