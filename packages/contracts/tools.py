"""MCP tool contracts: the boundary between Track A (apps/mcp) and Track B (the WhatsApp flow).

Tools never accept org_id or patient identity. The MCP server takes the org from the link
token and the contact from the signed runtime context, which the channel mints after webhook
verification and sends in the CONTEXT_HEADER. Slot times, fees, and booking status in replies
come only from these results.
"""

import base64
import hashlib
import hmac
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import AwareDatetime, Field, ValidationError

from packages.contracts.commands import (
    BookingResult,
    BookingStatus,
    ClientRegisterResult,
    ContactResult,
    HandoffReason,
    ItemResult,
    Model,
    SlotHoldResult,
)

CONTEXT_HEADER = "X-Doclobby-Context"
CONTEXT_TTL_SECONDS = 300


# --- Signed runtime context ---------------------------------------------------------------


class RuntimeContext(Model):
    """Who the agent is acting for. Signed by the channel; never built from model output."""

    agent_instance_id: UUID
    contact_id: UUID
    conversation_id: UUID
    request_id: str = Field(description="Provider message ID; tools derive idempotency keys")
    expires_at: AwareDatetime


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def sign_context(context: RuntimeContext, key: bytes) -> str:
    body = _b64(context.model_dump_json().encode())
    signature = _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def verify_context(token: str, key: bytes, now: datetime) -> RuntimeContext | None:
    body, _, signature = token.partition(".")
    expected = _b64(hmac.new(key, body.encode(), hashlib.sha256).digest())
    if not signature or not hmac.compare_digest(signature, expected):
        return None
    try:
        context = RuntimeContext.model_validate_json(_unb64(body))
    except (ValueError, ValidationError):
        return None
    return context if context.expires_at > now else None


# --- Tool inputs and outputs --------------------------------------------------------------


class NoInput(Model):
    pass


class ClinicInfo(Model):
    name: str
    timezone: str
    consent_version: str
    consent_notice: str
    directions: str | None
    emergency_message: str


class Service(Model):
    appointment_type_id: UUID
    name: str
    duration_min: int
    fee_amount: Decimal | None


class ServiceList(Model):
    services: list[Service]


class FindSlotsIn(Model):
    appointment_type_id: UUID
    after: AwareDatetime | None = None
    host_id: UUID | None = None
    limit: int = Field(default=9, ge=1, le=9)


class Slot(Model):
    host_id: UUID
    host_name: str
    starts_at: datetime
    ends_at: datetime


class SlotList(Model):
    slots: list[Slot]


class Client(Model):
    client_id: UUID
    full_name: str


class ClientList(Model):
    clients: list[Client]


class RegisterClientIn(Model):
    full_name: str = Field(min_length=2, max_length=80)
    consent_version: str = Field(min_length=1, max_length=40)


class HoldSlotIn(Model):
    client_id: UUID
    host_id: UUID
    appointment_type_id: UUID
    starts_at: AwareDatetime


class HoldRef(Model):
    hold_id: UUID


class BookingRef(Model):
    booking_id: UUID
    expected_version: int | None = None


class RescheduleIn(Model):
    booking_id: UUID
    hold_id: UUID


class Booking(Model):
    booking_id: UUID
    client_id: UUID
    client_name: str
    service_name: str
    host_name: str
    starts_at: datetime
    ends_at: datetime
    status: BookingStatus
    version: int


class BookingList(Model):
    bookings: list[Booking]


class HandoffIn(Model):
    reason: HandoffReason
    urgent: bool = False


# --- Registry -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolContract:
    input: type[Model]
    output: type[Model]
    command: str | None  # None = read query
    summary: str


TOOLS: dict[str, ToolContract] = {
    "get_clinic_info": ToolContract(
        NoInput, ClinicInfo, None, "Clinic name, consent notice, directions, emergency text"
    ),
    "list_services": ToolContract(NoInput, ServiceList, None, "Bookable services"),
    "find_slots": ToolContract(FindSlotsIn, SlotList, None, "Open slots for a service"),
    "get_my_clients": ToolContract(
        NoInput, ClientList, None, "Patients linked to this WhatsApp number"
    ),
    "get_my_bookings": ToolContract(
        NoInput, BookingList, None, "Upcoming bookings for this number's patients"
    ),
    "register_client": ToolContract(
        RegisterClientIn, ClientRegisterResult, "client.register", "Register with consent"
    ),
    "hold_slot": ToolContract(HoldSlotIn, SlotHoldResult, "slot.hold", "Hold for 10 minutes"),
    "release_hold": ToolContract(HoldRef, BookingResult, "slot.release", "Release a hold"),
    "create_booking": ToolContract(HoldRef, BookingResult, "booking.create", "Book a hold"),
    "confirm_booking": ToolContract(BookingRef, BookingResult, "booking.confirm", "Confirm"),
    "cancel_booking": ToolContract(BookingRef, BookingResult, "booking.cancel", "Cancel"),
    "reschedule_booking": ToolContract(
        RescheduleIn, BookingResult, "booking.reschedule", "Move to a held slot"
    ),
    "handoff_to_desk": ToolContract(HandoffIn, ItemResult, "handoff.create", "Ask the desk"),
    "opt_out": ToolContract(NoInput, ContactResult, "contact.opt_out", "Stop automated messages"),
    "opt_in": ToolContract(NoInput, ContactResult, "contact.opt_in", "Resume automated messages"),
}
