"""Setup commands (tasks A6 and #14): connect a clinic's WhatsApp number.

whatsapp.connect_complete creates the clinic's WhatsApp agent and records that the number
belongs to the clinic, with that agent answering first (decision 0005). Connecting again on
the same clinic makes the new agent the entry agent. A number another clinic owns is refused.
"""

import uuid

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.commands import AgentInstanceResult, WhatsAppConnectComplete
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import agent_instance, mcp_connection, whatsapp_number


def register(bus: CommandBus) -> None:
    bus.register("whatsapp.connect_complete", whatsapp_connect_complete)


def whatsapp_connect_complete(
    ctx: CommandContext, inp: WhatsAppConnectComplete
) -> AgentInstanceResult:
    number = inp.whatsapp_phone_number_id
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
            mcp_connection.c.org_id == ctx.org_id, mcp_connection.c.id == inp.mcp_connection_id
        )
    ).first()
    if link is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such MCP connection")

    agent_id = uuid.uuid4()
    ctx.conn.execute(
        insert(agent_instance).values(
            id=agent_id,
            org_id=ctx.org_id,
            mcp_connection_id=inp.mcp_connection_id,
            encrypted_mcp_link=inp.encrypted_mcp_link,
            channel="whatsapp",
            locale=inp.locale,
            status=inp.status,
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
        after={"phone_number_id": number, "status": inp.status, "replaced": owner is not None},
    )
    return AgentInstanceResult(agent_instance_id=agent_id)
