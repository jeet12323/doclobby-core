"""A clinic's WhatsApp through WATI (decision 0012): record its setup steps, then go live.

Both are MedCareCrew's (`admin`) and run in the clinic they name (`org_from_input`), never
in MedCareCrew's own org.

`partner_setup.go_live`, in one transaction under the setup row's lock:
1. The number and WhatsApp account steps must be done, and the clinic's assistant copy
   written (`clinic_copy.missing`).
2. The clinic's MCP link is rotated (one active link per clinic), and the agent's copy of it
   stored encrypted.
3. A new WhatsApp agent answers the number first (decision 0005); a number another clinic
   owns is refused.
4. The WATI endpoint and token are stored, the token encrypted, for the worker to send with.
5. A new webhook secret replaces any the clinic had; only its hash is stored, and the path
   is returned once.

The API checks the token with WATI before this runs, never inside it (rule 17). Encryption
is the composition root's (`encrypt`), so core holds no key. Events carry IDs, the step and
its state only: never a token, a secret or a phone number of a patient.
"""

import re
import secrets
from collections.abc import Callable
from typing import Any

from sqlalchemy import Row, func, select, update
from sqlalchemy.dialects.postgresql import insert

from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.contracts.partner import (
    GO_LIVE_NEEDS,
    PartnerGoLive,
    PartnerGoLiveResult,
    PartnerSetupRecord,
    PartnerSetupResult,
)
from packages.core import clinic_copy
from packages.core.api_keys import hash_key
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands.api_keys import issue_key
from packages.core.commands.setup import connect_number
from packages.db.schema import org, partner_setup, whatsapp_account, whatsapp_number

Encrypt = Callable[[str], str]
WEBHOOK_PREFIX = "/webhooks/wati/"
_NOT_DIGITS = re.compile(r"\D")


def register(bus: CommandBus, *, encrypt: Encrypt) -> None:
    bus.register("partner_setup.record", partner_setup_record, org_from_input=True)
    bus.register(
        "partner_setup.go_live",
        lambda ctx, inp: partner_setup_go_live(ctx, inp, encrypt),
        org_from_input=True,
    )


def partner_setup_record(ctx: CommandContext, inp: PartnerSetupRecord) -> PartnerSetupResult:
    if inp.step == "connect":
        raise CommandError(ErrorCode.INVALID_STATE, "Going live sets the connect step")
    setup = _locked_setup(ctx)
    steps = dict(setup.steps or {})
    before = steps.get(inp.step, "todo")
    steps[inp.step] = inp.state
    values: dict[str, Any] = {
        "steps": steps,
        "updated_at": func.now(),
        "version": setup.version + 1,
    }
    if inp.number_display is not None:
        values["number_display"] = inp.number_display
    if inp.waba_id is not None:
        values["waba_id"] = inp.waba_id
    if inp.chatbot_off is not None:
        values["chatbot_off"] = inp.chatbot_off
    ctx.conn.execute(
        update(partner_setup).where(partner_setup.c.org_id == ctx.org_id).values(**values)
    )
    ctx.emit(
        EventType.PARTNER_STEP_RECORDED,
        "org",
        ctx.org_id,
        before={"step": inp.step, "state": before},
        after={"step": inp.step, "state": inp.state},
    )
    return PartnerSetupResult(org_id=ctx.org_id)


def partner_setup_go_live(
    ctx: CommandContext, inp: PartnerGoLive, encrypt: Encrypt
) -> PartnerGoLiveResult:
    setup = _locked_setup(ctx)
    steps = setup.steps or {}
    missing = [step for step in GO_LIVE_NEEDS if steps.get(step) != "done"]
    if missing:
        raise CommandError(
            ErrorCode.INVALID_STATE, f"Finish these steps first: {', '.join(missing)}"
        )
    settings = ctx.conn.execute(select(org.c.settings).where(org.c.id == ctx.org_id)).scalar_one()
    unwritten = clinic_copy.missing(settings)
    if unwritten:
        # Without these the assistant has no consent to show, and no patient can register.
        raise CommandError(
            ErrorCode.INVALID_STATE,
            "The clinic has not written its assistant's copy yet: " + ", ".join(unwritten),
        )
    number = _NOT_DIGITS.sub("", inp.channel_phone_e164)  # how WATI names the number

    key, link_id, _ = issue_key(ctx, [])
    agent_id = connect_number(
        ctx,
        number=number,
        mcp_connection_id=link_id,
        encrypted_mcp_link=encrypt(key),
        locale=inp.locale,
        status="booking_live",
    )
    secret = secrets.token_urlsafe(32)
    # One live webhook per clinic: an old number's URL stops working.
    ctx.conn.execute(
        update(whatsapp_number)
        .where(whatsapp_number.c.org_id == ctx.org_id, whatsapp_number.c.phone_number_id != number)
        .values(webhook_secret_hash=None)
    )
    ctx.conn.execute(
        update(whatsapp_number)
        .where(whatsapp_number.c.phone_number_id == number)
        .values(webhook_secret_hash=hash_key(secret))
    )
    token = encrypt(inp.api_token.get_secret_value())
    ctx.conn.execute(
        insert(whatsapp_account)
        .values(
            phone_number_id=number,
            org_id=ctx.org_id,
            provider="wati",
            api_base_url=inp.api_base_url,
            encrypted_api_token=token,
        )
        .on_conflict_do_update(
            index_elements=[whatsapp_account.c.phone_number_id],
            set_={"api_base_url": inp.api_base_url, "encrypted_api_token": token,
                  "updated_at": func.now()},
        )
    )  # fmt: skip
    ctx.conn.execute(
        update(partner_setup)
        .where(partner_setup.c.org_id == ctx.org_id)
        .values(
            steps={**steps, "connect": "done"},
            number_display=setup.number_display or inp.channel_phone_e164,
            live_at=func.now(),
            updated_at=func.now(),
            version=setup.version + 1,
        )
    )
    ctx.emit(
        EventType.PARTNER_WENT_LIVE,
        "org",
        ctx.org_id,
        before={"live": setup.live_at is not None},
        after={"agent_instance_id": str(agent_id), "phone_number_id": number},
    )
    return PartnerGoLiveResult(
        org_id=ctx.org_id, agent_instance_id=agent_id, webhook_path=f"{WEBHOOK_PREFIX}{secret}"
    )


def _locked_setup(ctx: CommandContext) -> Row[Any]:
    """The clinic's setup row, locked for this transaction; made the first time."""
    if ctx.org_id == ctx.actor.org_id:
        raise CommandError(ErrorCode.INVALID_STATE, "MedCareCrew's own org has no clinic number")
    if ctx.conn.execute(select(org.c.id).where(org.c.id == ctx.org_id)).first() is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such clinic")
    ctx.conn.execute(
        insert(partner_setup)
        .values(org_id=ctx.org_id, partner="WATI", steps={}, chatbot_off=False, version=1)
        .on_conflict_do_nothing(index_elements=[partner_setup.c.org_id])
    )
    return ctx.conn.execute(
        select(partner_setup).where(partner_setup.c.org_id == ctx.org_id).with_for_update()
    ).one()
