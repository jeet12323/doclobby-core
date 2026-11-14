"""Command inputs and outputs for booking, clients, messaging, and access.

This file is the interface between the two pilot tracks, and between this repository and the
web app in `medcarecrew/doclobby-ui`, which generates its client from the OpenAPI schema these
models define. Change it first, in its own commit, and tell the other track.

The rest of the contracts sit beside it: `setup.py` (the clinic, its people, doctors, visit
types and weekly hours), `calendar.py` (Google sync and the doctor's hours), `auth.py`
(signing in and invites), `staff.py` (the desk's day and its chat), and `registry.py`, which
lists every command with who may run it. Handlers live in packages/core and packages/clinic.
"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from packages.contracts.events import ReminderKey
from packages.contracts.messages import InboundKind, OutboundMessage

# `admin` is MedCareCrew staff (migration 0009). An admin acts only in the MedCareCrew org,
# like everyone else in their own; what they do for a clinic is `clinic.onboard`.
ActorType = Literal["owner", "host", "desk", "admin", "agent", "system"]
Channel = Literal["desk", "whatsapp", "google_calendar", "system", "api"]
BookingStatus = Literal[
    "held",
    "requested",  # J9: asked for in hours that need approval; does not hold the slot
    "booked",
    "confirmed",
    "arrived",
    "in_consult",
    "completed",
    "cancelled",
    "no_show",
    "expired",
    "released",
    "declined",  # J9: the doctor or the desk said no to a request
]
ACTIVE_BOOKING_STATUSES: tuple[BookingStatus, ...] = (
    "held",
    "booked",
    "confirmed",
    "arrived",
    "in_consult",
)
CancelReason = Literal["patient_request", "clinic_request", "duplicate", "other"]
HandoffReason = Literal["talk_to_clinic", "unmatched_text", "no_slots", "emergency", "error"]
ItemType = Literal["handoff", "call", "task", "note"]
# Why an item is on the desk's list. Anything else is still allowed and shown as written: the
# web app types these so it can give each one its own wording (J1, screen 07).
ItemReason = Literal[
    "emergency",
    "talk_to_clinic",
    "unmatched_text",
    "no_slots",
    "error",
    "opted_out",
    "reminder_call",  # B3: a reminder that could not go out on WhatsApp; the desk calls
    "approval_request",  # J9: a booking request waits for the doctor or the desk
    "request_declined",  # J9: tell the patient, and offer other times
    "request_lapsed",  # J9: nobody answered in time; tell the patient
    "visit_in_closed_time",  # J8: closed time covers a booked visit; the desk decides
]
# Where the desk answers. A patient who sent STOP, or who only ever telephoned, gets "phone".
ReplyVia = Literal["whatsapp", "phone"]
AgentStatus = Literal["draft", "booking_live", "fully_live", "paused"]
TemplateStatus = Literal["draft", "submitted", "approved", "rejected", "disabled"]
# A role someone can be invited or added as. Never `admin`: admins are made only by migration
# or scripts/sql/add_platform_admin.sql, so no clinic owner can create one.
StaffRole = Literal["owner", "host", "desk"]
# A role a signed-in person can have: a clinic role, or MedCareCrew's `admin`.
AccountRole = Literal["owner", "host", "desk", "admin"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Slots and bookings -------------------------------------------------------------------


class SlotHold(Model):
    host_id: UUID
    appointment_type_id: UUID
    client_id: UUID
    starts_at: AwareDatetime
    # Required when the visit type has active services, and refused when it has none
    # (decision 0011). The booking and a later reschedule keep it.
    service_id: UUID | None = None


class SlotHoldResult(Model):
    hold_id: UUID
    host_id: UUID
    starts_at: datetime
    ends_at: datetime
    expires_at: datetime


class SlotRelease(Model):
    hold_id: UUID


class SlotExpireHolds(Model):
    pass


class CountResult(Model):
    count: int


class BookingCreate(Model):
    hold_id: UUID


class BookingConfirm(Model):
    booking_id: UUID
    expected_version: int | None = None


class BookingCancel(Model):
    booking_id: UUID
    reason_code: CancelReason = "patient_request"
    expected_version: int | None = None


class BookingApprove(Model):
    """The doctor or the desk says yes to a request (J9). It becomes `booked` and takes the
    slot; if another booking took it first, the answer is SLOT_TAKEN."""

    booking_id: UUID
    expected_version: int | None = None


class BookingDecline(Model):
    booking_id: UUID
    expected_version: int | None = None
    reason: str | None = Field(default=None, max_length=200)  # for staff; never sent as is


class BookingReschedule(Model):
    booking_id: UUID
    hold_id: UUID
    expected_version: int | None = None


class BookingResult(Model):
    booking_id: UUID
    status: BookingStatus
    starts_at: datetime
    ends_at: datetime
    version: int


# --- Clients and contacts -----------------------------------------------------------------


class ClientRegister(Model):
    contact_id: UUID
    full_name: str = Field(min_length=2, max_length=80)
    consent_version: str = Field(min_length=1, max_length=40)
    relationship_to_contact: str | None = Field(default=None, max_length=40)


class ClientRegisterResult(Model):
    client_id: UUID


class ContactOptOut(Model):
    contact_id: UUID


class ContactOptIn(Model):
    contact_id: UUID


class ContactResult(Model):
    contact_id: UUID
    opted_out: bool


# --- Messaging and conversations ----------------------------------------------------------


class MessageReceive(Model):
    agent_instance_id: UUID  # the number's entry agent, from WhatsAppRoute (decision 0005)
    phone_number_id: str = Field(min_length=1, max_length=40)  # the clinic number it came to
    phone_e164: str = Field(pattern=r"^\+[1-9]\d{6,14}$")
    provider_message_id: str
    kind: InboundKind
    text: str | None = Field(default=None, max_length=4096)
    reply_id: str | None = Field(default=None, max_length=256)


class MessageReceiveResult(Model):
    contact_id: UUID
    conversation_id: UUID
    state: str
    state_data: dict[str, Any]
    opted_out: bool


class ConversationAdvance(Model):
    conversation_id: UUID
    state: str = Field(min_length=1, max_length=40)
    state_data: dict[str, Any] = Field(default_factory=dict)
    messages: list[OutboundMessage] = Field(default_factory=list, max_length=5)


class ConversationAdvanceResult(Model):
    conversation_id: UUID
    queued: int


class HandoffCreate(Model):
    conversation_id: UUID
    reason: HandoffReason
    urgent: bool = False


# How a due reminder went out (B3): the approved template, a session message with buttons
# inside the 24-hour window, a desk call item, or not at all.
ReminderOutcome = Literal["template", "session", "desk_call", "skipped"]


class ReminderSend(Model):
    """One due reminder; the worker runs it for each `whatsapp.reminder` row. System only.

    `starts_at` is the visit time the reminder was queued for. A booking that has moved since,
    or is no longer booked or confirmed, is skipped, and so is a patient who opted out. The
    assistant is never paused by a reminder, so the patient's button tap reaches it.
    """

    booking_id: UUID
    template_key: ReminderKey
    starts_at: AwareDatetime | None = None  # None only for rows queued before B3


class ReminderResult(Model):
    booking_id: UUID
    outcome: ReminderOutcome
    # A short code when skipped: booking_inactive, booking_moved, or opted_out.
    skip_reason: str | None = None


class ItemCreate(Model):
    type: ItemType
    reason: str = Field(min_length=1, max_length=60)
    priority: Literal["normal", "urgent"] = "normal"
    contact_id: UUID | None = None
    booking_id: UUID | None = None
    conversation_id: UUID | None = None


class ItemResolve(Model):
    item_id: UUID
    status: Literal["done", "cancelled"] = "done"


class ItemResult(Model):
    item_id: UUID
    created: bool


# --- Access: API keys, the WhatsApp agent, and templates ---------------------------------


McpScope = Literal["patient"]


def _patient_scope() -> list[McpScope]:
    return ["patient"]


# An org's API key, for third-party platforms calling the MCP server (rule 14). Our own agent
# needs none: it sends a signed runtime context. One active key per org.


class ApiKeyCreate(Model):
    scopes: list[McpScope] = Field(default_factory=_patient_scope, min_length=1)


class ApiKeyCreateResult(Model):
    key_id: UUID
    key: str  # shown once; only its SHA-256 hash is stored
    replaced_key_id: UUID | None  # the org's previous active key, revoked by this command


class ApiKeyRevoke(Model):
    key_id: UUID


class ApiKeyResult(Model):
    key_id: UUID
    status: Literal["active", "revoked"]


class WhatsAppConnectComplete(Model):
    whatsapp_phone_number_id: str = Field(min_length=1, max_length=40)
    mcp_connection_id: UUID
    encrypted_mcp_link: str  # the runtime's copy of the link, encrypted like OAuth tokens
    locale: str = "en"
    status: AgentStatus = "booking_live"


class AgentInstanceResult(Model):
    agent_instance_id: UUID


class TemplateSetStatus(Model):
    key: str = Field(min_length=1, max_length=60)
    locale: str
    provider_name: str
    category: Literal["utility", "marketing", "authentication"] = "utility"
    status: TemplateStatus


class TemplateResult(Model):
    template_id: UUID
