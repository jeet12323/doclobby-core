"""Contact and desk-item commands (task A4): opt out or in, and the desk's needs-action list.

Opting out stops automated messages: the phone's pending reminders are cancelled, and the
desk gets a call item, as the design asks. An agent can opt only its own contact in or out.
"""

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.commands import (
    ContactOptIn,
    ContactOptOut,
    ContactResult,
    ItemCreate,
    ItemResolve,
    ItemResult,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import Destination, EventType
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import booking, client, contact, conversation, item, outbox


def register(bus: CommandBus) -> None:
    bus.register("contact.opt_out", contact_opt_out)
    bus.register("contact.opt_in", contact_opt_in)
    bus.register("item.create", item_create)
    bus.register("item.resolve", item_resolve)


def contact_opt_out(ctx: CommandContext, inp: ContactOptOut) -> ContactResult:
    ctx.actor.require_patient_if_system()
    _own_contact(ctx, inp.contact_id)
    changed = ctx.conn.execute(
        update(contact)
        .where(contact.c.id == inp.contact_id, contact.c.whatsapp_opt_out_at.is_(None))
        .values(whatsapp_opt_out_at=func.now())
        .returning(contact.c.id)
    ).first()
    if changed is not None:  # already opted out: nothing more to do
        bookings = (
            select(booking.c.id)
            .join(client, client.c.id == booking.c.client_id)
            .where(client.c.contact_id == inp.contact_id)
        )
        ctx.conn.execute(
            update(outbox)
            .where(
                outbox.c.org_id == ctx.org_id,
                outbox.c.destination == Destination.WHATSAPP_REMINDER,
                outbox.c.status == "pending",
                outbox.c.entity_id.in_(bookings),
            )
            .values(status="cancelled", updated_at=func.now())
        )
        ctx.conn.execute(
            insert(item).values(
                id=uuid.uuid4(),
                org_id=ctx.org_id,
                type="call",
                reason="opted_out",
                contact_id=inp.contact_id,
            )
        )
        ctx.emit(EventType.CONTACT_OPTED_OUT, "contact", inp.contact_id)
    return ContactResult(contact_id=inp.contact_id, opted_out=True)


def contact_opt_in(ctx: CommandContext, inp: ContactOptIn) -> ContactResult:
    ctx.actor.require_patient_if_system()
    _own_contact(ctx, inp.contact_id)
    changed = ctx.conn.execute(
        update(contact)
        .where(contact.c.id == inp.contact_id, contact.c.whatsapp_opt_out_at.is_not(None))
        .values(whatsapp_opt_out_at=None, whatsapp_opt_in_at=func.now())
        .returning(contact.c.id)
    ).first()
    if changed is not None:
        ctx.emit(EventType.CONTACT_OPTED_IN, "contact", inp.contact_id)
    return ContactResult(contact_id=inp.contact_id, opted_out=False)


def item_create(ctx: CommandContext, inp: ItemCreate) -> ItemResult:
    for table, ref in ((contact, inp.contact_id), (booking, inp.booking_id)):
        _in_org(ctx, table, ref)
    _in_org(ctx, conversation, inp.conversation_id)
    item_id = uuid.uuid4()
    ctx.conn.execute(
        insert(item).values(
            id=item_id,
            org_id=ctx.org_id,
            type=inp.type,
            reason=inp.reason,
            priority=inp.priority,
            contact_id=inp.contact_id,
            booking_id=inp.booking_id,
            conversation_id=inp.conversation_id,
        )
    )
    ctx.emit(EventType.ITEM_CREATED, "item", item_id, after={"type": inp.type})
    return ItemResult(item_id=item_id, created=True)


def item_resolve(ctx: CommandContext, inp: ItemResolve) -> ItemResult:
    status = ctx.conn.execute(
        select(item.c.status)
        .where(item.c.org_id == ctx.org_id, item.c.id == inp.item_id)
        .with_for_update()
    ).scalar_one_or_none()
    if status is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such item")
    if status not in ("open", "claimed"):
        raise CommandError(ErrorCode.INVALID_STATE, f"The item is already {status}")
    ctx.conn.execute(
        update(item)
        .where(item.c.id == inp.item_id)
        .values(status=inp.status, resolved_at=func.now(), resolved_by=ctx.actor.id)
    )
    ctx.emit(
        EventType.ITEM_RESOLVED, "item", inp.item_id, before={"status": status},
        after={"status": inp.status},
    )  # fmt: skip
    return ItemResult(item_id=inp.item_id, created=False)


def _own_contact(ctx: CommandContext, contact_id: uuid.UUID) -> None:
    if ctx.actor.for_one_patient and ctx.actor.contact_id != contact_id:
        raise CommandError(ErrorCode.NOT_FOUND, "No such contact")
    _in_org(ctx, contact, contact_id)


def _in_org(ctx: CommandContext, table: object, row_id: uuid.UUID | None) -> None:
    if row_id is None:
        return
    found = ctx.conn.execute(
        select(table.c.id).where(table.c.org_id == ctx.org_id, table.c.id == row_id)  # type: ignore[attr-defined]
    ).first()
    if found is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such record in this clinic")
