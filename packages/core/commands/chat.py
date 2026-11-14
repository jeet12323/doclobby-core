"""The desk answering a patient itself (task J6), and the 24-hour rule.

WhatsApp only lets a business write freely for 24 hours after the patient's last message
(rule 10). After that only an approved template may go out. So:

- `message.send` is free text, refused with `WINDOW_CLOSED` once the window has closed. The
  desk sees that refusal, never the patient.
- `message.send_template` sends the clinic's approved "we have your message" template, which
  carries no patient details, and so works at any time.
- Both **pause the assistant** on that conversation. Two voices answering one patient is
  worse than a slow answer, so the assistant stays quiet until someone hands it back.
- `conversation.hand_back` lets the assistant answer again.

Only staff run these. The assistant has its own way to speak (`conversation.advance`), and
must never be able to write as if a person at the clinic had.
"""

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import Row, func, insert, select, update

from packages.contracts.errors import ErrorCode
from packages.contracts.events import Destination, EventType, WhatsAppSendPayload
from packages.contracts.messages import TemplateMessage, TextMessage
from packages.contracts.staff import (
    ConversationHandBack,
    ConversationResult,
    MessageResult,
    MessageSend,
    MessageSendTemplate,
)
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import conversation, message_template, utterance

WINDOW = timedelta(hours=24)


def register(bus: CommandBus) -> None:
    bus.register("message.send", message_send)
    bus.register("message.send_template", message_send_template)
    bus.register("conversation.hand_back", conversation_hand_back)


def message_send(ctx: CommandContext, inp: MessageSend) -> MessageResult:
    """Free text from the desk, inside the 24-hour window."""
    chat = _chat(ctx, inp.conversation_id)
    # The database's clock, the same one that stamped `last_inbound_at`: two clocks a few
    # seconds apart must not decide whether a message is allowed out.
    now = ctx.conn.execute(select(func.now())).scalar_one()
    if chat.last_inbound_at is None or now - chat.last_inbound_at > WINDOW:
        raise CommandError(
            ErrorCode.WINDOW_CLOSED,
            "More than 24 hours since the patient wrote; send the approved message instead",
        )
    return _send(ctx, chat, TextMessage(body=inp.text), kind="text", text=inp.text)


def message_send_template(ctx: CommandContext, inp: MessageSendTemplate) -> MessageResult:
    """The approved message, for when the window has closed. Its text is the clinic's own."""
    chat = _chat(ctx, inp.conversation_id)
    approved = ctx.conn.execute(
        select(message_template.c.provider_name, message_template.c.locale).where(
            message_template.c.org_id == ctx.org_id,
            message_template.c.key == inp.template_key,
            message_template.c.status == "approved",
        )
    ).first()
    if approved is None:
        raise CommandError(
            ErrorCode.INVALID_STATE,
            f"The {inp.template_key} template is not approved yet",
        )
    message = TemplateMessage(name=approved.provider_name, language=approved.locale)
    # The row records which template went out, not words we made up for it (rule 10).
    return _send(ctx, chat, message, kind="template", text=None, template_key=inp.template_key)


def conversation_hand_back(ctx: CommandContext, inp: ConversationHandBack) -> ConversationResult:
    """Let the assistant answer again. Handing back a chat nobody holds is not an error."""
    chat = _chat(ctx, inp.conversation_id)
    if chat.handoff_user_id is None:
        return ConversationResult(conversation_id=chat.id, assistant_paused=False)
    ctx.conn.execute(
        update(conversation)
        .where(conversation.c.id == chat.id)
        .values(
            handoff_user_id=None,
            state="agent",
            version=conversation.c.version + 1,
            updated_at=func.now(),
        )
    )
    ctx.emit(
        EventType.CONVERSATION_HANDED_BACK,
        "conversation",
        chat.id,
        before={"paused": True},
        after={"paused": False},
    )
    return ConversationResult(conversation_id=chat.id, assistant_paused=False)


def _send(
    ctx: CommandContext,
    chat: Row[Any],
    message: TextMessage | TemplateMessage,
    *,
    kind: str,
    text: str | None,
    template_key: str | None = None,
) -> MessageResult:
    """Record what the desk said, queue it, and pause the assistant: one transaction."""
    if chat.phone_number_id is None or chat.agent_instance_id is None:
        raise CommandError(ErrorCode.INVALID_STATE, "The conversation has no clinic number")

    message_id = uuid.uuid4()
    ctx.conn.execute(
        insert(utterance).values(
            id=message_id,
            org_id=ctx.org_id,
            conversation_id=chat.id,
            direction="out",
            actor="desk",
            kind=kind,
            text=text,
        )
    )
    ctx.conn.execute(
        update(conversation)
        .where(conversation.c.id == chat.id)
        .values(
            handoff_user_id=ctx.actor.id,
            state="desk",
            version=conversation.c.version + 1,
            updated_at=func.now(),
        )
    )
    event_id = ctx.emit(
        EventType.MESSAGE_SENT,
        "conversation",
        chat.id,
        # The words themselves stay on the utterance row only (rule 13).
        after={"kind": kind, "template": template_key, "paused": True},
    )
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
    return MessageResult(conversation_id=chat.id, message_id=message_id, window_closed=False)


def _chat(ctx: CommandContext, conversation_id: uuid.UUID) -> Row[Any]:
    row = ctx.conn.execute(
        select(conversation)
        .where(conversation.c.org_id == ctx.org_id, conversation.c.id == conversation_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such conversation")
    return row
