"""The desk's day (task J5): the visit as it happens, items someone has taken, and callers.

The board's buttons. None of these is an MCP tool: the assistant must never mark a patient
arrived, take a desk item, or add a caller as if it had spoken to them.

**The visit moves one way**: booked or confirmed, then arrived, then with the doctor, then
done. No-show ends it from anywhere before "with the doctor" — once a doctor has started, the
patient plainly came. Tapping the same button twice changes nothing and returns the visit as
it is, because two people at the desk often tap at once; anything else is `INVALID_STATE`,
with the status the screen is now out of step with.

`expected_version` is required (unlike cancel's), so the screen that drew the visit is the
screen that changes it. A stale tap gets `VERSION_CONFLICT` and the current version back.

**A doctor may act on their own column only.** The contract lets a `host` start and complete;
the handler checks the visit is theirs, so one doctor cannot mark another's patient as seen.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Row, func, insert, select, update

from packages.contracts.commands import BookingResult, BookingStatus, ContactResult, ItemResult
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.contracts.staff import BookingStep, ContactUpsert, ItemClaim, ItemUnclaim
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import booking, contact, host, item

# Where each step may start from. A visit that is cancelled, expired, released or still only
# held is not a visit at the desk, so none of these touch it.
CHECK_IN_FROM: tuple[BookingStatus, ...] = ("booked", "confirmed")
START_FROM: tuple[BookingStatus, ...] = ("booked", "confirmed", "arrived")
COMPLETE_FROM: tuple[BookingStatus, ...] = ("arrived", "in_consult")
NO_SHOW_FROM: tuple[BookingStatus, ...] = ("booked", "confirmed", "arrived")


def register(bus: CommandBus) -> None:
    bus.register("booking.check_in", booking_check_in)
    bus.register("booking.start", booking_start)
    bus.register("booking.complete", booking_complete)
    bus.register("booking.mark_no_show", booking_mark_no_show)
    bus.register("item.claim", item_claim)
    bus.register("item.unclaim", item_unclaim)
    bus.register("contact.upsert", contact_upsert)


# --- The visit -------------------------------------------------------------------------------


def booking_check_in(ctx: CommandContext, inp: BookingStep) -> BookingResult:
    """The patient is here."""
    return _step(
        ctx,
        inp,
        to="arrived",
        allowed=CHECK_IN_FROM,
        event=EventType.BOOKING_CHECKED_IN,
        stamp="arrived_at",
    )


def booking_start(ctx: CommandContext, inp: BookingStep) -> BookingResult:
    """The patient is with the doctor. A patient who walks straight in needs no check-in."""
    return _step(
        ctx,
        inp,
        to="in_consult",
        allowed=START_FROM,
        event=EventType.BOOKING_STARTED,
        stamp="started_at",
    )


def booking_complete(ctx: CommandContext, inp: BookingStep) -> BookingResult:
    """The visit is over."""
    return _step(
        ctx,
        inp,
        to="completed",
        allowed=COMPLETE_FROM,
        event=EventType.BOOKING_COMPLETED,
        stamp="ended_at",
    )


def booking_mark_no_show(ctx: CommandContext, inp: BookingStep) -> BookingResult:
    """The patient did not come. The slot stays spent: the doctor waited for them."""
    return _step(
        ctx,
        inp,
        to="no_show",
        allowed=NO_SHOW_FROM,
        event=EventType.BOOKING_NO_SHOW,
        stamp=None,
    )


def _step(
    ctx: CommandContext,
    inp: BookingStep,
    *,
    to: BookingStatus,
    allowed: tuple[BookingStatus, ...],
    event: str,
    stamp: str | None,
) -> BookingResult:
    current = _own_visit(ctx, inp.booking_id, inp.expected_version)
    if current.status == to:
        return _result(current)  # the second tap of two
    if current.status not in allowed:
        raise CommandError(ErrorCode.INVALID_STATE, f"Cannot do that to a {current.status} visit")

    values: dict[str, Any] = {"status": to}
    # Each stamp is written once: a visit that starts, is corrected back and starts again
    # keeps the time the patient first walked in.
    if stamp is not None and getattr(current, stamp) is None:
        values[stamp] = func.now()
    changed: Row[Any] = ctx.conn.execute(
        update(booking)
        .where(booking.c.id == current.id)
        .values(**values, version=booking.c.version + 1, updated_at=func.now())
        .returning(booking)
    ).one()
    ctx.emit(
        event,
        "booking",
        current.id,
        before={"status": current.status},
        after={"status": to},
    )
    return _result(changed)


def _own_visit(ctx: CommandContext, booking_id: uuid.UUID, expected_version: int) -> Row[Any]:
    """Lock the visit. A doctor sees only their own column."""
    row = ctx.conn.execute(
        select(booking)
        .where(booking.c.org_id == ctx.org_id, booking.c.id == booking_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such visit")
    if ctx.actor.type == "host" and not _is_their_column(ctx, row.host_id):
        raise CommandError(ErrorCode.FORBIDDEN, "A doctor may only change their own column")
    if expected_version != row.version:
        raise CommandError(
            ErrorCode.VERSION_CONFLICT, "The visit changed", {"current_version": row.version}
        )
    return row


def _is_their_column(ctx: CommandContext, host_id: uuid.UUID) -> bool:
    found = ctx.conn.execute(
        select(host.c.id).where(
            host.c.org_id == ctx.org_id, host.c.id == host_id, host.c.user_id == ctx.actor.id
        )
    ).first()
    return found is not None


def _result(row: Row[Any]) -> BookingResult:
    return BookingResult(
        booking_id=row.id,
        status=row.status,
        starts_at=row.starts_at,
        ends_at=row.ends_at,
        version=row.version,
    )


# --- Desk items ------------------------------------------------------------------------------


def item_claim(ctx: CommandContext, inp: ItemClaim) -> ItemResult:
    """Take an item, so the rest of the desk sees who is on it."""
    current = _own_item(ctx, inp.item_id)
    if current.status not in ("open", "claimed"):
        raise CommandError(ErrorCode.INVALID_STATE, f"That item is {current.status}")
    if current.assignee_user_id == ctx.actor.id:
        return ItemResult(item_id=current.id, created=False)  # already mine
    if current.assignee_user_id is not None:
        # Whose it is stays on the screen; taking it from them is a deliberate act, and the
        # desk does that by asking them, not by tapping harder.
        raise CommandError(ErrorCode.INVALID_STATE, "Someone else has taken that")
    ctx.conn.execute(
        update(item)
        .where(item.c.id == current.id)
        .values(status="claimed", assignee_user_id=ctx.actor.id)
    )
    ctx.emit(EventType.ITEM_CLAIMED, "item", current.id, after={"status": "claimed"})
    return ItemResult(item_id=current.id, created=False)


def item_unclaim(ctx: CommandContext, inp: ItemUnclaim) -> ItemResult:
    """Put it back on the list. The owner may put anyone's back; everyone else, their own."""
    current = _own_item(ctx, inp.item_id)
    if current.assignee_user_id is None and current.status == "open":
        return ItemResult(item_id=current.id, created=False)
    if current.status not in ("open", "claimed"):
        raise CommandError(ErrorCode.INVALID_STATE, f"That item is {current.status}")
    if current.assignee_user_id != ctx.actor.id and ctx.actor.type not in ("owner", "admin"):
        raise CommandError(ErrorCode.FORBIDDEN, "That is not yours to put back")
    ctx.conn.execute(
        update(item).where(item.c.id == current.id).values(status="open", assignee_user_id=None)
    )
    ctx.emit(EventType.ITEM_UNCLAIMED, "item", current.id, after={"status": "open"})
    return ItemResult(item_id=current.id, created=False)


def _own_item(ctx: CommandContext, item_id: uuid.UUID) -> Row[Any]:
    row = ctx.conn.execute(
        select(item).where(item.c.org_id == ctx.org_id, item.c.id == item_id).with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such item")
    return row


# --- Callers who never wrote on WhatsApp -----------------------------------------------------


def contact_upsert(ctx: CommandContext, inp: ContactUpsert) -> ContactResult:
    """Find or add the contact for a telephone number, for a booking taken on the telephone.

    Idempotent by the number itself, not only by the command's key: two people at the desk
    typing the same number get the same contact, and the first one wins the insert.
    """
    found = ctx.conn.execute(
        select(contact.c.id, contact.c.whatsapp_opt_out_at).where(
            contact.c.org_id == ctx.org_id, contact.c.phone_e164 == inp.phone_e164
        )
    ).first()
    if found is not None:
        return ContactResult(contact_id=found.id, opted_out=found.whatsapp_opt_out_at is not None)

    contact_id = uuid.uuid4()
    ctx.conn.execute(
        insert(contact).values(
            id=contact_id,
            org_id=ctx.org_id,
            phone_e164=inp.phone_e164,
            created_at=datetime.now().astimezone(),
        )
    )
    # The number itself is never in the event (rule 13): the id is enough to follow it.
    ctx.emit(EventType.CONTACT_UPSERTED, "contact", contact_id, after={"created": True})
    return ContactResult(contact_id=contact_id, opted_out=False)
