"""Visit reminders (task B3): `reminder.send`, which the worker runs for each due
`whatsapp.reminder` row that the booking commands queued.

The decision and its writes are one transaction, under the booking's row lock (rule 3):

1. Skip a booking that is no longer booked or confirmed, or has moved since the reminder was
   queued, and a patient who opted out (opting out already gave the desk a call item).
2. If the clinic's template for this reminder is approved, queue it (rule 15).
3. Otherwise, if the patient wrote in the last 24 hours, queue a session message with the
   same three buttons.
4. Otherwise, put a call on the desk's list: one open reminder call per booking.

Each button carries `bk:<action>:<booking id>`, which the assistant's guard turns into
`booking.confirm` or `booking.cancel` (Reschedule goes to the model). So, unlike the desk's
`message.send`, a reminder never pauses the assistant.

Template variables are the patient's first name, the clinic's name, and the visit time in the
clinic's time zone, nothing else (rule 10). Events carry IDs and codes only (rule 13).
"""

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Row, func, select
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.commands import ReminderOutcome, ReminderResult, ReminderSend
from packages.contracts.errors import ErrorCode
from packages.contracts.events import Destination, EventType, ReminderKey, WhatsAppSendPayload
from packages.contracts.messages import Button, ButtonsMessage, TemplateMessage
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands.chat import WINDOW
from packages.db.schema import (
    booking,
    client,
    contact,
    conversation,
    item,
    message_template,
    org,
    utterance,
    whatsapp_number,
)

CHANNEL = "whatsapp"
REMINDABLE = ("booked", "confirmed")
CALL_REASON = "reminder_call"
# The template's quick-reply buttons, in the order they were submitted (PLAN.md, B0).
ACTIONS = (("confirm", "Confirm"), ("reschedule", "Reschedule"), ("cancel", "Cancel"))
# The session message says what the template says, so the patient reads the same reminder.
SESSION_TEXT: dict[ReminderKey, str] = {
    "appointment_confirmation": (
        "Hello {name}, this is a reminder of your appointment at {clinic} on {when}. "
        "Please confirm, reschedule, or cancel using the buttons below."
    ),
    "appointment_same_day": (
        "Hello {name}, your appointment at {clinic} is today at {when}. "
        "Please confirm, reschedule, or cancel using the buttons below."
    ),
}
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def register(bus: CommandBus) -> None:
    bus.register("reminder.send", reminder_send)


def reminder_send(ctx: CommandContext, inp: ReminderSend) -> ReminderResult:
    visit = ctx.conn.execute(
        select(booking.c.id, booking.c.status, booking.c.starts_at, booking.c.client_id)
        .where(booking.c.org_id == ctx.org_id, booking.c.id == inp.booking_id)
        .with_for_update()
    ).first()
    if visit is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such booking")
    if visit.status not in REMINDABLE:
        return _skipped(inp, "booking_inactive")
    if inp.starts_at is not None and visit.starts_at != inp.starts_at:
        return _skipped(inp, "booking_moved")
    patient = ctx.conn.execute(
        select(client.c.full_name, contact.c.id, contact.c.whatsapp_opt_out_at)
        .join(contact, contact.c.id == client.c.contact_id)
        .where(client.c.org_id == ctx.org_id, client.c.id == visit.client_id)
        .with_for_update(read=True, of=contact)  # an opt-out waits for us, or we see it
    ).one()
    if patient.whatsapp_opt_out_at is not None:
        return _skipped(inp, "opted_out")

    clinic = ctx.conn.execute(
        select(org.c.name, org.c.timezone).where(org.c.id == ctx.org_id)
    ).one()
    params = [
        _first_name(patient.full_name),
        clinic.name,
        _when(inp.template_key, visit.starts_at.astimezone(ZoneInfo(clinic.timezone))),
    ]
    chat = _chat(ctx, patient.id)
    outcome: ReminderOutcome
    approved = _approved_template(ctx, inp.template_key)
    if approved is not None and (chat := chat or _open_chat(ctx, patient.id)) is not None:
        outcome = "template"
        message: TemplateMessage | ButtonsMessage = TemplateMessage(
            name=approved.provider_name,
            language=approved.locale,
            body_params=params,
            quick_reply_payloads=[_reply_id(action, visit.id) for action, _ in ACTIONS],
        )
        _queue(ctx, inp, chat, message, outcome, text=None)
    elif chat is not None and _window_open(ctx, chat):
        outcome = "session"
        name, clinic_name, when = params
        body = SESSION_TEXT[inp.template_key].format(name=name, clinic=clinic_name, when=when)
        message = ButtonsMessage(
            body=body,
            buttons=[Button(id=_reply_id(action, visit.id), title=t) for action, t in ACTIONS],
        )
        _queue(ctx, inp, chat, message, outcome, text=body)
    else:
        outcome = "desk_call"
        _desk_call(ctx, inp, patient.id, chat)
    return ReminderResult(booking_id=inp.booking_id, outcome=outcome)


def _skipped(inp: ReminderSend, reason: str) -> ReminderResult:
    return ReminderResult(booking_id=inp.booking_id, outcome="skipped", skip_reason=reason)


def _chat(ctx: CommandContext, contact_id: uuid.UUID) -> Row[Any] | None:
    """The patient's WhatsApp conversation, if it has a clinic number to send from."""
    row = ctx.conn.execute(
        select(conversation)
        .where(
            conversation.c.org_id == ctx.org_id,
            conversation.c.contact_id == contact_id,
            conversation.c.channel == CHANNEL,
        )
        .with_for_update(read=True)
    ).first()
    if row is None or row.phone_number_id is None or row.agent_instance_id is None:
        return None
    return row


def _open_chat(ctx: CommandContext, contact_id: uuid.UUID) -> Row[Any] | None:
    """A conversation on the clinic's number for a patient who never wrote on WhatsApp (booked
    by phone), so an approved template can reach them. None when the clinic has no number."""
    number = ctx.conn.execute(
        select(whatsapp_number.c.phone_number_id, whatsapp_number.c.entry_agent_instance_id)
        .where(whatsapp_number.c.org_id == ctx.org_id)
        .order_by(whatsapp_number.c.created_at)
        .limit(1)
    ).first()
    if number is None:
        return None
    ctx.conn.execute(
        insert(conversation)
        .values(
            id=uuid.uuid4(),
            org_id=ctx.org_id,
            contact_id=contact_id,
            channel=CHANNEL,
            agent_instance_id=number.entry_agent_instance_id,
            phone_number_id=number.phone_number_id,
        )
        .on_conflict_do_nothing(
            index_elements=[
                conversation.c.org_id,
                conversation.c.contact_id,
                conversation.c.channel,
            ]
        )
    )
    return _chat(ctx, contact_id)


def _approved_template(ctx: CommandContext, key: ReminderKey) -> Row[Any, Any] | None:
    return ctx.conn.execute(
        select(message_template.c.provider_name, message_template.c.locale)
        .where(
            message_template.c.org_id == ctx.org_id,
            message_template.c.key == key,
            message_template.c.status == "approved",
        )
        .order_by(message_template.c.locale)
        .limit(1)
        .with_for_update(read=True)
    ).first()


def _window_open(ctx: CommandContext, chat: Row[Any]) -> bool:
    # The database's clock, the same one that stamped `last_inbound_at`, as `message.send` does.
    now = ctx.conn.execute(select(func.now())).scalar_one()
    return chat.last_inbound_at is not None and now - chat.last_inbound_at <= WINDOW


def _queue(
    ctx: CommandContext,
    inp: ReminderSend,
    chat: Row[Any],
    message: TemplateMessage | ButtonsMessage,
    outcome: ReminderOutcome,
    *,
    text: str | None,
) -> None:
    """Record the reminder in the chat and queue it for `whatsapp.send`. The assistant keeps
    the conversation: the patient's tap is the assistant's to answer."""
    ctx.conn.execute(
        insert(utterance).values(
            id=uuid.uuid4(),
            org_id=ctx.org_id,
            conversation_id=chat.id,
            direction="out",
            actor="system",
            kind=message.kind,
            text=text,  # a template's words are Meta's copy, not ours to record (rule 10)
        )
    )
    event_id = _sent(ctx, inp, outcome, conversation_id=chat.id)
    ctx.enqueue(
        Destination.WHATSAPP_SEND,
        WhatsAppSendPayload(
            agent_instance_id=chat.agent_instance_id,
            phone_number_id=chat.phone_number_id,
            contact_id=chat.contact_id,
            message=message,
        ),
        event_id=event_id,
        entity_id=chat.id,  # one chat's messages go out in the order they were written
    )


def _desk_call(
    ctx: CommandContext, inp: ReminderSend, contact_id: uuid.UUID, chat: Row[Any] | None
) -> None:
    """One open reminder call per booking: a second reminder that also cannot go out joins it."""
    open_call = ctx.conn.execute(
        select(item.c.id).where(
            item.c.org_id == ctx.org_id,
            item.c.booking_id == inp.booking_id,
            item.c.type == "call",
            item.c.reason == CALL_REASON,
            item.c.status.in_(("open", "claimed")),
        )
    ).first()  # the booking's row lock already orders reminders for one booking
    item_id = open_call.id if open_call is not None else uuid.uuid4()
    if open_call is None:
        ctx.conn.execute(
            insert(item).values(
                id=item_id,
                org_id=ctx.org_id,
                type="call",
                reason=CALL_REASON,
                priority="normal",
                contact_id=contact_id,
                booking_id=inp.booking_id,
                conversation_id=chat.id if chat is not None else None,
            )
        )
        ctx.emit(EventType.ITEM_CREATED, "item", item_id, after={"type": "call"})
    _sent(ctx, inp, "desk_call", item_id=item_id)


def _sent(
    ctx: CommandContext, inp: ReminderSend, outcome: ReminderOutcome, **ids: Any
) -> uuid.UUID:
    return ctx.emit(
        EventType.REMINDER_SENT,
        "booking",
        inp.booking_id,
        after={"key": inp.template_key, "outcome": outcome, **ids},
    )


def _reply_id(action: str, booking_id: uuid.UUID) -> str:
    """The guard's format, `packages.agent.guards.reminder_reply_id` (core cannot import it;
    a test checks the guard reads these)."""
    return f"bk:{action}:{booking_id}"


def _first_name(full_name: str) -> str:
    return (full_name.split() or ["there"])[0]


def _when(key: ReminderKey, at: datetime) -> str:
    """ "Thu 12 Nov, 10:30 AM" the day before; "10:30 AM" on the day ("is today at ...")."""
    clock = f"{at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"
    if key == "appointment_same_day":
        return clock
    return f"{_DAYS[at.weekday()]} {at.day} {_MONTHS[at.month - 1]}, {clock}"
