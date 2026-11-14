"""Signing in and invites (task J2): how a person at the clinic gets into the desk web app.

Staff sign in with an emailed one-time code, and the API replies with an HttpOnly session
cookie. The web app never sees a token, so there is nothing for it to leak. There is no Google
sign-in: it was dropped on 14 Nov 2026, because the email code already does the job.

Routes (bodies and replies are the models here):
    GET  /v1/invites/{token}   -> InviteInfo
    POST /v1/auth/code         <- AuthCodeRequest
    POST /v1/auth/verify       <- AuthVerify          -> Me
    POST /v1/auth/sign-out

Rule 13: a code, an invite token and an email address never reach the logs. A wrong code
answers `VALIDATION_ERROR` without saying whether the email is known.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from packages.contracts.commands import Model, StaffRole

InviteStatus = Literal["valid", "expired", "accepted"]
EMAIL = Field(min_length=3, max_length=254)


class AuthCodeRequest(Model):
    """Ask for a six-digit code. It is good for 10 minutes and for one sign-in."""

    email: str = EMAIL


class AuthVerify(Model):
    email: str = EMAIL
    code: str = Field(pattern=r"^\d{6}$")
    invite_token: str | None = Field(default=None, max_length=120)


class InviteInfo(Model):
    """What the invite screen shows before anyone signs in: no patient data, no clinic data."""

    token: str
    org_name: str
    role: StaffRole
    email: str
    status: InviteStatus


# --- Commands -------------------------------------------------------------------------------


class InviteCreate(Model):
    email: str = EMAIL
    display_name: str = Field(min_length=1, max_length=80)
    role: StaffRole
    sees_patients: bool = False  # an owner who also sees patients gets a host row


class InviteResult(Model):
    invite_id: UUID
    expires_at: datetime
    # The link's token, returned once so the route can send the email after the transaction
    # commits (no network call inside one). Only its hash is stored.
    token: str


class InviteResend(Model):
    invite_id: UUID


class InviteAccept(Model):
    """Runs after the email code check passes, inside the sign-in route.

    The token alone is never enough: the signed-in email must match the invited one, so a
    forwarded invite link cannot be used by someone else.
    """

    token: str = Field(max_length=120)
    email: str = EMAIL


class InviteAcceptResult(Model):
    user_id: UUID
    org_id: UUID
    role: StaffRole
