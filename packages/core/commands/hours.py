"""Editing a doctor's calendar (J8): repeating hours as a series, and one-off open or closed time.

- `availability.series_save` writes one weekly rule per weekday, sharing a `series_id`, like
  one repeating event in Google Calendar. With a `series_id` it replaces that series.
- `availability.series_delete` drops a series.
- `availability.exception_add` adds extra hours (`open`) or closed time such as leave
  (`closed`). Closing time leaves the visits inside it booked and opens one desk item for
  each, so a person decides what happens to each patient.
- `availability.exception_remove` undoes one-off time.

Each locks the doctor's row first, so two edits of one calendar queue instead of mixing, and
each queues the green open hours for Google. A doctor edits only their own column.
The web app turns "this day / this and following / all days" into these four commands.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, insert, select

from packages.contracts.calendar import (
    AvailabilityExceptionAdd,
    AvailabilityExceptionRemove,
    AvailabilityExceptionResult,
    AvailabilitySeriesDelete,
    AvailabilitySeriesResult,
    AvailabilitySeriesSave,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands import booking_effects
from packages.db.schema import (
    appointment_type,
    availability_exception,
    availability_rule,
    booking,
    client,
    host,
    item,
)

KIND = {"open": "extra", "closed": "blocked"}  # contract word -> database word
LIVE = ("booked", "confirmed")


def register(bus: CommandBus) -> None:
    bus.register("availability.series_save", series_save)
    bus.register("availability.series_delete", series_delete)
    bus.register("availability.exception_add", exception_add)
    bus.register("availability.exception_remove", exception_remove)


def series_save(ctx: CommandContext, inp: AvailabilitySeriesSave) -> AvailabilitySeriesResult:
    _lock_doctor(ctx, inp.host_id)
    if inp.start_time >= inp.end_time:
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Hours must start before they end")
    if inp.valid_to is not None and inp.valid_to < inp.valid_from:
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Dates must start before they end")
    if any(not 0 <= d <= 6 for d in inp.weekdays):
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Weekdays run from 0 (Monday) to 6")
    _own_types(ctx, inp.appointment_type_ids)

    series_id = inp.series_id or uuid.uuid4()
    if inp.series_id is not None:
        gone = ctx.conn.execute(
            delete(availability_rule)
            .where(*_series(ctx, inp.host_id, inp.series_id))
            .returning(availability_rule.c.id)
        ).all()
        if not gone:
            raise CommandError(ErrorCode.NOT_FOUND, "No such hours")
    weekdays = sorted(set(inp.weekdays))
    now = datetime.now(UTC)  # one value for every row: a bulk insert cannot take now()
    ctx.conn.execute(
        insert(availability_rule),
        [
            {
                "id": uuid.uuid4(),
                "org_id": ctx.org_id,
                "host_id": inp.host_id,
                "series_id": series_id,
                "interval_weeks": inp.interval_weeks,
                "weekday": weekday,
                "start_time": inp.start_time,
                "end_time": inp.end_time,
                "appointment_type_ids": list(inp.appointment_type_ids),
                "needs_approval": inp.needs_approval,
                "valid_from": inp.valid_from,
                "valid_to": inp.valid_to,
                "created_at": now,
            }
            for weekday in weekdays
        ],
    )
    _saved(ctx, inp.host_id, {"series_id": series_id, "rule_count": len(weekdays)})
    return AvailabilitySeriesResult(
        host_id=inp.host_id, series_id=series_id, rule_count=len(weekdays)
    )


def series_delete(ctx: CommandContext, inp: AvailabilitySeriesDelete) -> AvailabilitySeriesResult:
    _lock_doctor(ctx, inp.host_id)
    gone = ctx.conn.execute(
        delete(availability_rule)
        .where(*_series(ctx, inp.host_id, inp.series_id))
        .returning(availability_rule.c.id)
    ).all()
    if not gone:
        raise CommandError(ErrorCode.NOT_FOUND, "No such hours")
    _saved(ctx, inp.host_id, {"series_id": inp.series_id, "rule_count": 0})
    return AvailabilitySeriesResult(host_id=inp.host_id, series_id=inp.series_id, rule_count=0)


def exception_add(
    ctx: CommandContext, inp: AvailabilityExceptionAdd
) -> AvailabilityExceptionResult:
    _lock_doctor(ctx, inp.host_id)
    if inp.starts_at >= inp.ends_at:
        raise CommandError(ErrorCode.VALIDATION_ERROR, "Time must start before it ends")
    exception_id = uuid.uuid4()
    ctx.conn.execute(
        insert(availability_exception).values(
            id=exception_id,
            org_id=ctx.org_id,
            host_id=inp.host_id,
            starts_at=inp.starts_at,
            ends_at=inp.ends_at,
            kind=KIND[inp.kind],
            reason=inp.reason,
            needs_approval=inp.needs_approval and inp.kind == "open",
            created_at=func.now(),
        )
    )
    inside: list[Any] = []
    if inp.kind == "closed":
        inside = list(
            ctx.conn.execute(
                select(booking.c.id, client.c.contact_id)
                .join(client, client.c.id == booking.c.client_id)
                .where(
                    booking.c.org_id == ctx.org_id,
                    booking.c.host_id == inp.host_id,
                    booking.c.status.in_(LIVE),
                    booking.c.starts_at < inp.ends_at,
                    booking.c.ends_at > inp.starts_at,
                )
            ).all()
        )
    event_id = ctx.emit(
        EventType.AVAILABILITY_SAVED,
        "host",
        inp.host_id,
        after={"exception_id": exception_id, "kind": inp.kind, "visits_inside": len(inside)},
    )
    for visit in inside:  # the visit stays booked; a person decides what happens to it
        item_id = uuid.uuid4()
        ctx.conn.execute(
            item.insert().values(
                id=item_id,
                org_id=ctx.org_id,
                type="task",
                priority="normal",
                reason="visit_in_closed_time",
                contact_id=visit.contact_id,
                booking_id=visit.id,
            )
        )
        ctx.emit(EventType.ITEM_CREATED, "item", item_id, after={"booking_id": visit.id})
    booking_effects.sync_hours(ctx, inp.host_id, event_id)
    return AvailabilityExceptionResult(exception_id=exception_id, visits_inside=len(inside))


def exception_remove(
    ctx: CommandContext, inp: AvailabilityExceptionRemove
) -> AvailabilityExceptionResult:
    _lock_doctor(ctx, inp.host_id)
    gone = ctx.conn.execute(
        delete(availability_exception)
        .where(
            availability_exception.c.org_id == ctx.org_id,
            availability_exception.c.host_id == inp.host_id,
            availability_exception.c.id == inp.exception_id,
        )
        .returning(availability_exception.c.id)
    ).first()
    if gone is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such time")
    _saved(ctx, inp.host_id, {"exception_id": inp.exception_id, "removed": True})
    return AvailabilityExceptionResult(exception_id=inp.exception_id)


def _lock_doctor(ctx: CommandContext, host_id: uuid.UUID) -> None:
    """The doctor exists here and is locked; a doctor caller may edit only their own."""
    row = ctx.conn.execute(
        select(host.c.user_id)
        .where(host.c.org_id == ctx.org_id, host.c.id == host_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such doctor")
    if ctx.actor.type == "host" and row.user_id != ctx.actor.id:
        raise CommandError(ErrorCode.FORBIDDEN, "A doctor may only change their own calendar")


def _own_types(ctx: CommandContext, type_ids: list[uuid.UUID]) -> None:
    if not type_ids:
        return
    found = set(
        ctx.conn.execute(
            select(appointment_type.c.id).where(
                appointment_type.c.org_id == ctx.org_id, appointment_type.c.id.in_(type_ids)
            )
        ).scalars()
    )
    if found != set(type_ids):
        raise CommandError(ErrorCode.NOT_FOUND, "No such visit type")


def _series(ctx: CommandContext, host_id: uuid.UUID, series_id: uuid.UUID) -> list[Any]:
    return [
        availability_rule.c.org_id == ctx.org_id,
        availability_rule.c.host_id == host_id,
        availability_rule.c.series_id == series_id,
    ]


def _saved(ctx: CommandContext, host_id: uuid.UUID, after: dict[str, Any]) -> None:
    event_id = ctx.emit(EventType.AVAILABILITY_SAVED, "host", host_id, after=after)
    booking_effects.sync_hours(ctx, host_id, event_id)
