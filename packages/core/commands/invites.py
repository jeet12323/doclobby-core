"""Invites (task J2): how a person at the clinic is given a way in.

The owner invites an address. Doclobby emails a link holding a token, and the clinic stores
only its hash, so an invite cannot be read back out of the database. The invite is bound to
the address it was sent to: forwarding the link to a colleague does not let the colleague in,
because `invite.accept` checks the signed-in email against the invited one.

`invite.create` on an address that already has an open invite returns the same invite with a
fresh token rather than refusing, because "invite her again" is what a person means when the
first email went astray. `invite.resend` does the same thing by id.

Rule 13: the token and the address stay out of events. The event says a role was invited.
"""

import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, insert, select, update

from packages.contracts.auth import (
    InviteAccept,
    InviteAcceptResult,
    InviteCreate,
    InviteResend,
    InviteResult,
)
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.api_keys import hash_key
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import host, invite, user_account

VALID_FOR = timedelta(days=7)
# The token the person receives. Long enough that guessing is hopeless, short enough to sit
# in a URL: the same shape as an API key, without the `dlb_` prefix a scanner looks for.
TOKEN_BYTES = 32


def register(bus: CommandBus) -> None:
    bus.register("invite.create", invite_create)
    bus.register("invite.resend", invite_resend)
    bus.register("invite.accept", invite_accept)


def invite_create(ctx: CommandContext, inp: InviteCreate) -> InviteResult:
    """Invite an address, or refresh the invite it already has."""
    email = inp.email.strip()
    if _signed_in_already(ctx, email):
        raise CommandError(ErrorCode.INVALID_STATE, "That address already works here")

    token = _new_token()
    expires_at = _expiry(ctx)
    open_invite = ctx.conn.execute(
        select(invite.c.id)
        .where(
            invite.c.org_id == ctx.org_id,
            func.lower(invite.c.email) == email.lower(),
            invite.c.accepted_at.is_(None),
        )
        .with_for_update()
    ).first()
    if open_invite is not None:
        ctx.conn.execute(
            update(invite)
            .where(invite.c.id == open_invite.id)
            .values(
                display_name=inp.display_name,
                role=inp.role,
                sees_patients=inp.sees_patients,
                token_hash=hash_key(token),
                expires_at=expires_at,
            )
        )
        invite_id = open_invite.id
    else:
        invite_id = uuid.uuid4()
        ctx.conn.execute(
            insert(invite).values(
                id=invite_id,
                org_id=ctx.org_id,
                email=email,
                display_name=inp.display_name,
                role=inp.role,
                sees_patients=inp.sees_patients,
                token_hash=hash_key(token),
                invited_by=ctx.actor.id,
                expires_at=expires_at,
                created_at=func.now(),
            )
        )
    ctx.emit(EventType.INVITE_SENT, "invite", invite_id, after={"role": inp.role})
    return InviteResult(invite_id=invite_id, expires_at=expires_at, token=token)


def invite_resend(ctx: CommandContext, inp: InviteResend) -> InviteResult:
    """A fresh token for an invite that has not been accepted."""
    row = ctx.conn.execute(
        select(invite.c.id, invite.c.accepted_at)
        .where(invite.c.org_id == ctx.org_id, invite.c.id == inp.invite_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such invite")
    if row.accepted_at is not None:
        raise CommandError(ErrorCode.INVALID_STATE, "That invite has been used")

    token, expires_at = _new_token(), _expiry(ctx)
    ctx.conn.execute(
        update(invite)
        .where(invite.c.id == row.id)
        .values(token_hash=hash_key(token), expires_at=expires_at)
    )
    ctx.emit(EventType.INVITE_SENT, "invite", row.id, after={"resent": True})
    return InviteResult(invite_id=row.id, expires_at=expires_at, token=token)


def invite_accept(ctx: CommandContext, inp: InviteAccept) -> InviteAcceptResult:
    """Turn an accepted invite into a person who can sign in.

    The signed-in address must match the invited one, so a forwarded link is worthless. The
    sign-in route runs this after the email or Google check passes; nobody else may.
    """
    row = ctx.conn.execute(
        select(invite)
        .where(invite.c.org_id == ctx.org_id, invite.c.token_hash == hash_key(inp.token.strip()))
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "That invite is not valid")
    if row.accepted_at is not None:
        raise CommandError(ErrorCode.INVALID_STATE, "That invite has been used")
    now = ctx.conn.execute(select(func.now())).scalar_one()
    if row.expires_at <= now:
        raise CommandError(ErrorCode.INVALID_STATE, "That invite has expired")
    if row.email.lower() != inp.email.strip().lower():
        # Says nothing about whose invite it is: a forwarded link tells the holder nothing.
        raise CommandError(ErrorCode.FORBIDDEN, "That invite is for a different address")

    user_id = uuid.uuid4()
    ctx.conn.execute(
        insert(user_account).values(
            id=user_id,
            org_id=ctx.org_id,
            display_name=row.display_name,
            role=row.role,
            email=row.email,
            active=True,
            created_at=func.now(),
        )
    )
    if row.sees_patients:
        ctx.conn.execute(
            insert(host).values(
                id=uuid.uuid4(),
                org_id=ctx.org_id,
                user_id=user_id,
                display_name=row.display_name,
                active=True,
                created_at=func.now(),
            )
        )
    ctx.conn.execute(
        update(invite)
        .where(invite.c.id == row.id)
        .values(accepted_at=func.now(), accepted_user_id=user_id)
    )
    ctx.emit(
        EventType.INVITE_ACCEPTED,
        "invite",
        row.id,
        after={"role": row.role, "user_id": str(user_id), "sees_patients": row.sees_patients},
    )
    return InviteAcceptResult(user_id=user_id, org_id=ctx.org_id, role=row.role)


def _signed_in_already(ctx: CommandContext, email: str) -> bool:
    found = ctx.conn.execute(
        select(user_account.c.id).where(
            user_account.c.org_id == ctx.org_id,
            func.lower(user_account.c.email) == email.lower(),
        )
    ).first()
    return found is not None


def _new_token() -> str:
    return secrets.token_urlsafe(TOKEN_BYTES)


def _expiry(ctx: CommandContext) -> datetime:
    """Seven days from the database's clock, the one every other expiry is measured on."""
    now: datetime = ctx.conn.execute(select(func.now())).scalar_one()
    return now + VALID_FOR
