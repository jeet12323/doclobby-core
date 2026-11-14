"""What the desk does during the day (tasks J5 and J6): visit status, desk items, and chat.

Every one of these is a staff action, so none of them is an MCP tool: the assistant must
never mark a patient arrived or write free text as the clinic.

The chat commands carry the 24-hour rule (rule 10): once 24 hours have passed since the
patient's last message, free text is refused with `WINDOW_CLOSED` and the desk may only send
an approved template. `message.send` pauses the assistant on that conversation until someone
hands it back, so the two never answer at once.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field

from packages.contracts.commands import Model

TemplateKey = Literal["reply_waiting"]


# --- Visit status (J5) ----------------------------------------------------------------------


class BookingStep(Model):
    """Arrived, with the doctor, done, or did not come.

    `expected_version` is required, unlike cancel's: two people at the desk tapping the same
    visit must not race, and the screen always has the version it drew.
    """

    booking_id: UUID
    expected_version: int = Field(ge=1)


# --- Desk items (J5) ------------------------------------------------------------------------


class ItemClaim(Model):
    """Take an item, so the rest of the desk sees who is on it."""

    item_id: UUID


class ItemUnclaim(Model):
    item_id: UUID


# --- Callers who never wrote on WhatsApp (J5) ------------------------------------------------


class ContactUpsert(Model):
    """Find or create the contact for a phone number, for a booking taken on the telephone."""

    phone_e164: str = Field(pattern=r"^\+[1-9]\d{6,14}$")


# --- Desk chat (J6) ---------------------------------------------------------------------------


class MessageSend(Model):
    """Free text from the desk. Refused with WINDOW_CLOSED after the 24-hour window."""

    conversation_id: UUID
    text: str = Field(min_length=1, max_length=4096)


class MessageSendTemplate(Model):
    """The approved message, for when the window has closed. Carries no patient details."""

    conversation_id: UUID
    template_key: TemplateKey = "reply_waiting"


class MessageResult(Model):
    conversation_id: UUID
    message_id: UUID
    window_closed: bool = False


class ConversationHandBack(Model):
    """Give the conversation back to the assistant."""

    conversation_id: UUID


class ConversationResult(Model):
    conversation_id: UUID
    assistant_paused: bool
