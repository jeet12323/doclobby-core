"""Setup commands (tasks A6, #14 and B3): connect a clinic's WhatsApp number, and record
what Meta says about its templates.

whatsapp.connect_complete creates the clinic's WhatsApp agent and records that the number
belongs to the clinic, with that agent answering first (decision 0005). Connecting again on
the same clinic makes the new agent the entry agent. A number another clinic owns is refused.

template.set_status records a template's status as Meta (or the WhatsApp partner) reports it.
Only an `approved` template is ever sent (rule 15); until then reminders fall back to a
session message or a desk call.
"""

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.commands import (
    AgentInstanceResult,
    TemplateResult,
    TemplateSetStatus,
    WhatsAppConnectComplete,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import agent_instance, mcp_connection, message_template, whatsapp_number


def register(bus: CommandBus) -> None:
    bus.register("whatsapp.connect_complete", whatsapp_connect_complete)
    bus.register("template.set_status", template_set_status)


def whatsapp_connect_complete(
    ctx: CommandContext, inp: WhatsAppConnectComplete
) -> AgentInstanceResult:
    agent_id = connect_number(
        ctx,
        number=inp.whatsapp_phone_number_id,
        mcp_connection_id=inp.mcp_connection_id,
        encrypted_mcp_link=inp.encrypted_mcp_link,
        locale=inp.locale,
        status=inp.status,
    )
    return AgentInstanceResult(agent_instance_id=agent_id)


def connect_number(
    ctx: CommandContext,
    *,
    number: str,
    mcp_connection_id: uuid.UUID,
    encrypted_mcp_link: str,
    locale: str,
    status: str,
) -> uuid.UUID:
    """A new WhatsApp agent for the clinic, answering `number` first (decision 0005).

    A number another clinic owns is refused. Shared with `partner_setup.go_live`.
    """
    owner = ctx.conn.execute(
        select(whatsapp_number.c.org_id)
        .where(whatsapp_number.c.phone_number_id == number)
        .with_for_update()
    ).first()
    if owner is not None and owner.org_id != ctx.org_id:
        # INVALID_STATE until the contract gains a CONFLICT code; never says whose it is.
        raise CommandError(ErrorCode.INVALID_STATE, "This number belongs to another clinic")
    link = ctx.conn.execute(
        select(mcp_connection.c.id).where(
            mcp_connection.c.org_id == ctx.org_id, mcp_connection.c.id == mcp_connection_id
        )
    ).first()
    if link is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such MCP connection")

    agent_id = uuid.uuid4()
    ctx.conn.execute(
        insert(agent_instance).values(
            id=agent_id,
            org_id=ctx.org_id,
            mcp_connection_id=mcp_connection_id,
            encrypted_mcp_link=encrypted_mcp_link,
            channel="whatsapp",
            locale=locale,
            status=status,
        )
    )
    if owner is None:
        ctx.conn.execute(
            insert(whatsapp_number).values(
                phone_number_id=number, org_id=ctx.org_id, entry_agent_instance_id=agent_id
            )
        )
    else:
        ctx.conn.execute(
            update(whatsapp_number)
            .where(whatsapp_number.c.phone_number_id == number)
            .values(entry_agent_instance_id=agent_id)
        )
    ctx.emit(
        EventType.WHATSAPP_CONNECTED,
        "agent_instance",
        agent_id,
        after={"phone_number_id": number, "status": status, "replaced": owner is not None},
    )
    return agent_id


def template_set_status(ctx: CommandContext, inp: TemplateSetStatus) -> TemplateResult:
    """One row per template key and language: the first status creates it, later ones update
    it. Repeating the status it already has writes nothing, so a redelivered status update
    from Meta is harmless."""
    values = {
        "provider_name": inp.provider_name,
        "category": inp.category,
        "status": inp.status,
    }
    created = ctx.conn.execute(
        insert(message_template)
        .values(id=uuid.uuid4(), org_id=ctx.org_id, key=inp.key, locale=inp.locale, **values)
        .on_conflict_do_nothing(
            index_elements=[
                message_template.c.org_id,
                message_template.c.key,
                message_template.c.locale,
            ]
        )
        .returning(message_template.c.id)
    ).first()
    if created is not None:
        _template_changed(ctx, created.id, inp, before=None)
        return TemplateResult(template_id=created.id)

    # It exists (perhaps since a moment ago): lock it, so two status updates apply in turn.
    current = ctx.conn.execute(
        select(message_template)
        .where(
            message_template.c.org_id == ctx.org_id,
            message_template.c.key == inp.key,
            message_template.c.locale == inp.locale,
        )
        .with_for_update()
    ).one()
    if all(current._mapping[name] == value for name, value in values.items()):
        return TemplateResult(template_id=current.id)
    ctx.conn.execute(
        update(message_template)
        .where(message_template.c.id == current.id)
        .values(**values, updated_at=func.now())
    )
    _template_changed(ctx, current.id, inp, before=current.status)
    return TemplateResult(template_id=current.id)


def _template_changed(
    ctx: CommandContext, template_id: uuid.UUID, inp: TemplateSetStatus, *, before: str | None
) -> None:
    ctx.emit(
        EventType.TEMPLATE_STATUS_CHANGED,
        "message_template",
        template_id,
        before=None if before is None else {"status": before},
        after={"key": inp.key, "locale": inp.locale, "status": inp.status},
    )
