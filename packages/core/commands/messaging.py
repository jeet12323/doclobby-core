"""Messaging commands (task A4): record WhatsApp messages, advance a conversation, hand off.

- message.receive (the webhook, after Meta's signature check): finds or creates the contact
  and the conversation on the clinic number, stores the message, and queues the
  conversation's `agent.turn` outbox row, all in one transaction. The turn runs in the worker.
- conversation.advance (the agent's turn): saves the conversation's state and queues each
  reply as a `whatsapp.send` row, sent from the clinic number the chat is on (decision 0005).
- handoff.create: puts the conversation on the desk's needs-action list.

Events carry IDs only. Message text is stored on the utterance row and nowhere else, and is
never logged (rule 13).
"""

import uuid
from typing import Any

from sqlalchemy import Row, func, select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.commands import (
    ConversationAdvance,
    ConversationAdvanceResult,
    HandoffCreate,
    ItemResult,
    MessageReceive,
    MessageReceiveResult,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import AgentTurnPayload, Destination, EventType, WhatsAppSendPayload
from packages.core import replies
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import (
    agent_instance,
    contact,
    conversation,
    item,
    utterance,
    whatsapp_number,
)

CHANNEL = "whatsapp"


def register(bus: CommandBus) -> None:
    bus.register("message.receive", message_receive)
    bus.register("conversation.advance", conversation_advance)
    bus.register("handoff.create", handoff_create)


def message_receive(ctx: CommandContext, inp: MessageReceive) -> MessageReceiveResult:
    number = ctx.conn.execute(
        select(whatsapp_number.c.org_id).where(
            whatsapp_number.c.phone_number_id == inp.phone_number_id
        )
    ).first()
    entry = ctx.conn.execute(
        select(agent_instance.c.id).where(
            agent_instance.c.org_id == ctx.org_id, agent_instance.c.id == inp.agent_instance_id
        )
    ).first()
    if number is None or number.org_id != ctx.org_id or entry is None:
        raise CommandError(ErrorCode.NOT_FOUND, "Not this clinic's number or agent")

    person = ctx.conn.execute(
        insert(contact)
        .values(id=uuid.uuid4(), org_id=ctx.org_id, phone_e164=inp.phone_e164)
        .on_conflict_do_update(  # touch the row so RETURNING gives the existing contact
            index_elements=[contact.c.org_id, contact.c.phone_e164],
            set_={"phone_e164": inp.phone_e164},
        )
        .returning(contact.c.id, contact.c.whatsapp_opt_out_at)
    ).one()
    chat = ctx.conn.execute(
        insert(conversation)
        .values(
            id=uuid.uuid4(),
            org_id=ctx.org_id,
            contact_id=person.id,
            channel=CHANNEL,
            agent_instance_id=inp.agent_instance_id,  # the number's entry agent answers first
            phone_number_id=inp.phone_number_id,
            last_inbound_at=func.now(),
        )
        .on_conflict_do_update(
            index_elements=[
                conversation.c.org_id,
                conversation.c.contact_id,
                conversation.c.channel,
            ],
            set_={
                "phone_number_id": inp.phone_number_id,  # reply from the number they wrote to
                "last_inbound_at": func.now(),
                "updated_at": func.now(),
            },
        )
        .returning(conversation)
    ).one()

    reply_id = inp.reply_id
    if reply_id is None and inp.kind in ("button", "list") and inp.text:
        # A partner that cannot carry our IDs (WATI) sends the tap's text: find its option.
        reply_id = replies.option_id(ctx.conn, ctx.org_id, chat.id, inp.text)
    stored = ctx.conn.execute(
        insert(utterance)
        .values(
            id=uuid.uuid4(),
            org_id=ctx.org_id,
            conversation_id=chat.id,
            direction="in",
            actor="patient",
            kind=inp.kind,
            text=inp.text,
            reply_id=reply_id,
            provider_message_id=inp.provider_message_id,
        )
        .on_conflict_do_nothing(
            index_elements=[utterance.c.org_id, utterance.c.provider_message_id]
        )
        .returning(utterance.c.id)
    ).first()
    if stored is not None:  # a message seen before (Meta redelivery) queues no second turn
        event_id = ctx.emit(
            EventType.MESSAGE_RECEIVED,
            "conversation",
            chat.id,
            after={"utterance_id": stored.id, "kind": inp.kind},
        )
        ctx.enqueue(
            Destination.AGENT_TURN,
            AgentTurnPayload(
                agent_instance_id=chat.agent_instance_id,
                contact_id=person.id,
                conversation_id=chat.id,
                provider_message_id=inp.provider_message_id,
            ),
            event_id=event_id,
            entity_id=chat.id,  # the worker runs one turn per conversation at a time
        )
    return MessageReceiveResult(
        contact_id=person.id,
        conversation_id=chat.id,
        state=chat.state,
        state_data=chat.state_data,
        opted_out=person.whatsapp_opt_out_at is not None,
    )


def conversation_advance(
    ctx: CommandContext, inp: ConversationAdvance
) -> ConversationAdvanceResult:
    chat = _conversation(ctx, inp.conversation_id)
    if inp.messages and chat.phone_number_id is None:
        raise CommandError(ErrorCode.INVALID_STATE, "The conversation has no clinic number")
    ctx.conn.execute(
        update(conversation)
        .where(conversation.c.id == chat.id)
        .values(
            state=inp.state,
            state_data=inp.state_data,
            version=conversation.c.version + 1,
            updated_at=func.now(),
        )
    )
    event_id = ctx.emit(
        EventType.CONVERSATION_ADVANCED,
        "conversation",
        chat.id,
        before={"state": chat.state},
        after={"state": inp.state, "queued": len(inp.messages)},
    )
    for message in inp.messages:
        ctx.conn.execute(
            insert(utterance).values(
                id=uuid.uuid4(),
                org_id=ctx.org_id,
                conversation_id=chat.id,
                direction="out",
                actor="agent",
                kind=message.kind,
                text=getattr(message, "body", None),
            )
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
            entity_id=chat.id,  # replies to one chat go out in order
        )
    return ConversationAdvanceResult(conversation_id=chat.id, queued=len(inp.messages))


def handoff_create(ctx: CommandContext, inp: HandoffCreate) -> ItemResult:
    """One open handoff item per conversation; asking again returns it, urgency only rises."""
    chat = _conversation(ctx, inp.conversation_id)
    priority = "urgent" if inp.urgent else "normal"
    open_item = ctx.conn.execute(
        select(item.c.id, item.c.priority)
        .where(
            item.c.org_id == ctx.org_id,
            item.c.conversation_id == chat.id,
            item.c.type == "handoff",
            item.c.status.in_(("open", "claimed")),
        )
        .with_for_update()
    ).first()
    if open_item is not None:
        if priority == "urgent" and open_item.priority != "urgent":
            ctx.conn.execute(
                update(item).where(item.c.id == open_item.id).values(priority=priority)
            )
        return ItemResult(item_id=open_item.id, created=False)

    item_id = uuid.uuid4()
    ctx.conn.execute(
        insert(item).values(
            id=item_id,
            org_id=ctx.org_id,
            type="handoff",
            priority=priority,
            reason=inp.reason,
            contact_id=chat.contact_id,
            conversation_id=chat.id,
        )
    )
    ctx.emit(
        EventType.HANDOFF_CREATED,
        "item",
        item_id,
        after={"conversation_id": chat.id, "reason": inp.reason, "priority": priority},
    )
    return ItemResult(item_id=item_id, created=True)


def _conversation(ctx: CommandContext, conversation_id: uuid.UUID) -> Row[Any]:
    """Lock a conversation in this org; an agent reaches only its own contact's."""
    query = (
        select(conversation)
        .where(conversation.c.org_id == ctx.org_id, conversation.c.id == conversation_id)
        .with_for_update()
    )
    if ctx.actor.type == "agent":
        query = query.where(conversation.c.contact_id == ctx.actor.contact_id)
    row = ctx.conn.execute(query).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such conversation")
    return row
