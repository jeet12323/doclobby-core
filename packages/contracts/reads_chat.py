"""The desk's inbox and one chat (task J6): what the patient wrote, and what may be sent now.

    GET /v1/conversations/{conversation_id}/messages?limit=50 -> Conversation

The desk reads this to answer a patient. It carries message text, so it is staff-only and
never logged (rule 13). `window_closes_at` is 24 hours after the patient's last message:
after it, free text is refused and only the approved template goes out (rule 10). The screen
uses it to grey out the box before the send is even tried.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from packages.contracts.commands import Model

MessageAuthor = Literal["patient", "assistant", "desk"]
DeliveryStatus = Literal["queued", "sent", "delivered", "read", "failed"]


class ChatMessage(Model):
    message_id: UUID
    direction: Literal["in", "out"]
    author: MessageAuthor
    author_name: str  # the patient's name, the clinic's name, or the staff member's
    text: str
    created_at: datetime
    delivery_status: DeliveryStatus | None = None
    # Text the clinic wrote and approved, sent word for word (a template, the emergency
    # message, directions). The screen marks these so staff know the model did not write them.
    fixed_text: bool = False


class Conversation(Model):
    conversation_id: UUID
    contact_id: UUID
    client_name: str | None
    phone_e164: str | None
    window_closes_at: datetime | None
    assistant_paused: bool
    paused_by_name: str | None = None
    opted_out: bool = False
    upcoming_visit: str | None = None  # already in the clinic's words, e.g. "Tue 18 Nov, 11:30"
    messages: list[ChatMessage]  # oldest first
