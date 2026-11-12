"""Command contracts: names, inputs, outputs, and allowed actors.

This file is the interface between the two pilot tracks. Change it first, in its own
commit, and tell the other track. Handlers live in packages/core and packages/clinic.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from packages.contracts.messages import InboundKind, OutboundMessage

ActorType = Literal["owner", "host", "desk", "agent", "system"]
Channel = Literal["desk", "whatsapp", "google_calendar", "system", "api"]
BookingStatus = Literal[
    "held",
    "booked",
    "confirmed",
    "arrived",
    "in_consult",
    "completed",
    "cancelled",
    "no_show",
    "expired",
    "released",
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
AgentStatus = Literal["draft", "booking_live", "fully_live", "paused"]
TemplateStatus = Literal["draft", "submitted", "approved", "rejected", "disabled"]
StaffRole = Literal["owner", "host", "desk"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Slots and bookings -------------------------------------------------------------------


class SlotHold(Model):
    host_id: UUID
    appointment_type_id: UUID
    client_id: UUID
    starts_at: AwareDatetime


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


# --- Setup (seeded for the pilot; the onboarding builder comes later) ---------------------


class OrgCreate(Model):
    name: str = Field(min_length=2, max_length=120)
    timezone: str = "Asia/Kolkata"
    locale: str = "en"
    settings: dict[str, Any] = Field(default_factory=dict)
    owner_display_name: str = Field(min_length=1, max_length=80)


class OrgCreateResult(Model):
    org_id: UUID
    owner_user_id: UUID
    owner_api_token: str  # shown once; only its hash is stored


class OrgUpdateProfile(Model):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    timezone: str | None = None
    locale: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)  # merged into org.settings


class OrgResult(Model):
    org_id: UUID


class UserCreate(Model):
    display_name: str = Field(min_length=1, max_length=80)
    role: StaffRole


class UserCreateResult(Model):
    user_id: UUID
    api_token: str  # shown once


class HostUpsert(Model):
    host_id: UUID | None = None
    display_name: str = Field(min_length=1, max_length=80)
    user_id: UUID | None = None
    active: bool = True


class HostResult(Model):
    host_id: UUID


class AppointmentTypeUpsert(Model):
    appointment_type_id: UUID | None = None
    name: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=200)
    duration_min: int = Field(ge=5, le=480)
    buffer_min: int = Field(default=0, ge=0, le=120)
    fee_amount: Decimal | None = None
    sort_order: int = 0
    google_color_id: str | None = Field(default=None, pattern=r"^([1-9]|1[01])$")
    active: bool = True


class AppointmentTypeResult(Model):
    appointment_type_id: UUID


class AvailabilityRuleIn(Model):
    weekday: int = Field(ge=0, le=6, description="0 = Monday")
    start_time: time
    end_time: time
    appointment_type_ids: list[UUID] = Field(default_factory=list, description="Empty = all types")
    valid_from: date | None = None
    valid_to: date | None = None


class AvailabilitySave(Model):
    host_id: UUID
    rules: list[AvailabilityRuleIn]


class AvailabilitySaveResult(Model):
    host_id: UUID
    rule_count: int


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


# --- Google Calendar ----------------------------------------------------------------------


class CalendarConnectComplete(Model):
    host_id: UUID
    google_email: str
    encrypted_refresh_token: str
    granted_scopes: list[str]
    doclobby_calendar_id: str
    consent_version: str


class CalendarConnectResult(Model):
    connection_id: UUID


class BusyIntervalIn(Model):
    starts_at: AwareDatetime
    ends_at: AwareDatetime


class CalendarSyncBusy(Model):
    host_id: UUID
    window_from: AwareDatetime
    window_to: AwareDatetime
    intervals: list[BusyIntervalIn]


class CalendarRecordSync(Model):
    booking_id: UUID
    outcome: Literal["synced", "deleted", "failed"]
    google_event_id: str | None = None
    google_etag: str | None = None


class CalendarRecordSyncResult(Model):
    booking_id: UUID
    calendar_sync_status: str


# --- Registry -----------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandContract:
    input: type[Model]
    output: type[Model]
    allowed: frozenset[ActorType]
    summary: str
    # The output holds a secret shown once: never store it in command_log for replay.
    returns_secret: bool = False


def _c(
    i: type[Model],
    o: type[Model],
    allowed: set[ActorType],
    summary: str,
    *,
    returns_secret: bool = False,
) -> CommandContract:
    return CommandContract(i, o, frozenset(allowed), summary, returns_secret)


STAFF: set[ActorType] = {"owner", "desk"}

COMMANDS: dict[str, CommandContract] = {
    # Booking (milestone 1)
    "slot.hold": _c(SlotHold, SlotHoldResult, STAFF | {"agent"}, "Hold a slot for 10 minutes"),
    "slot.release": _c(SlotRelease, BookingResult, STAFF | {"agent", "system"}, "Release a hold"),
    "slot.expire_holds": _c(SlotExpireHolds, CountResult, {"system"}, "Expire stale holds"),
    "booking.create": _c(BookingCreate, BookingResult, STAFF | {"agent"}, "Book a held slot"),
    "booking.confirm": _c(BookingConfirm, BookingResult, STAFF | {"agent"}, "Patient confirms"),
    "booking.cancel": _c(
        BookingCancel, BookingResult, STAFF | {"host", "agent"}, "Cancel a booking"
    ),
    "booking.reschedule": _c(
        BookingReschedule, BookingResult, STAFF | {"agent"}, "Move a booking to a held slot"
    ),
    # Clients
    "client.register": _c(
        ClientRegister, ClientRegisterResult, STAFF | {"agent"}, "Register a patient with consent"
    ),
    "contact.opt_out": _c(ContactOptOut, ContactResult, STAFF | {"agent"}, "Stop automation"),
    "contact.opt_in": _c(ContactOptIn, ContactResult, STAFF | {"agent"}, "Resume automation"),
    # Messaging
    "message.receive": _c(MessageReceive, MessageReceiveResult, {"system"}, "Record inbound"),
    "conversation.advance": _c(
        ConversationAdvance,
        ConversationAdvanceResult,
        {"agent", "system"},
        "Set flow state and queue replies",
    ),
    "handoff.create": _c(HandoffCreate, ItemResult, {"agent", "system"}, "Hand off to the desk"),
    "item.create": _c(ItemCreate, ItemResult, STAFF | {"system"}, "Create a desk item"),
    "item.resolve": _c(ItemResolve, ItemResult, STAFF, "Close a desk item"),
    # Setup
    "org.create": _c(
        OrgCreate,
        OrgCreateResult,
        {"system"},
        "Create an org and its owner",
        returns_secret=True,
    ),
    "org.update_profile": _c(OrgUpdateProfile, OrgResult, {"owner", "system"}, "Edit org"),
    "user.create": _c(
        UserCreate, UserCreateResult, {"owner", "system"}, "Add a staff user", returns_secret=True
    ),
    "api_key.create": _c(
        ApiKeyCreate,
        ApiKeyCreateResult,
        {"owner", "system"},
        "Create the org's API key for third-party platforms, replacing any active one",
        returns_secret=True,
    ),
    "api_key.revoke": _c(ApiKeyRevoke, ApiKeyResult, {"owner", "system"}, "Revoke an API key"),
    "host.upsert": _c(HostUpsert, HostResult, {"owner", "system"}, "Add or edit a doctor"),
    "appointment_type.upsert": _c(
        AppointmentTypeUpsert, AppointmentTypeResult, STAFF | {"system"}, "Add or edit a type"
    ),
    "availability.save": _c(
        AvailabilitySave, AvailabilitySaveResult, STAFF | {"system"}, "Replace weekly hours"
    ),
    "whatsapp.connect_complete": _c(
        WhatsAppConnectComplete, AgentInstanceResult, {"owner", "system"}, "Link a number"
    ),
    "template.set_status": _c(
        TemplateSetStatus, TemplateResult, {"owner", "system"}, "Record Meta template status"
    ),
    # Google Calendar
    "calendar.connect_complete": _c(
        CalendarConnectComplete, CalendarConnectResult, {"system"}, "Store a host's connection"
    ),
    "calendar.sync_busy": _c(CalendarSyncBusy, CountResult, {"system"}, "Replace busy times"),
    "calendar.record_sync": _c(
        CalendarRecordSync, CalendarRecordSyncResult, {"system"}, "Record a Google write"
    ),
}
