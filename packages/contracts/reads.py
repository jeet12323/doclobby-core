"""What the desk sees: today's board, the needs-action list, and the lookups behind booking.

These are staff-only views behind a staff session, so they carry patient names and phone
numbers. Never log them (rule 13), in the server or in the browser's console. The web app in
`medcarecrew/doclobby-ui` generates its TypeScript from the OpenAPI schema these models
define; the calendar, team and chat views live in `reads_calendar.py`, `reads_team.py` and
`reads_chat.py`.

Endpoints:
    GET /v1/me                                        -> Me
    GET /v1/day?date=YYYY-MM-DD                       -> DayView (date in the clinic's zone)
    GET /v1/items?status=open,claimed                 -> DeskItemList
    GET /v1/clients?phone=%2B91...                    -> PhoneLookup
    GET /v1/appointment-types                         -> AppointmentTypeList
    GET /v1/slots?date=&appointment_type_id=&host_id= -> SlotList
Writes go through POST /v1/commands/{name}; see registry.py.
"""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Literal
from uuid import UUID

from packages.contracts.commands import (
    AccountRole,
    BookingStatus,
    Channel,
    ItemReason,
    ItemType,
    Model,
    ReplyVia,
)

CalendarSyncStatus = Literal["not_required", "pending", "synced", "failed"]
ItemStatus = Literal["open", "claimed", "done", "cancelled"]


class SetupState(Model):
    """How far this person's setup has got, so the app sends them where they left off (J4)."""

    calendar_connected: bool = False
    types_chosen: bool = False
    hours_set: bool = False
    doctor_done: bool = False
    desk_welcomed: bool = False


class Me(Model):
    user_id: UUID
    display_name: str
    role: AccountRole
    org_id: UUID
    org_name: str
    timezone: str
    email: str | None = None
    host_id: UUID | None = None  # set when this person sees patients
    platform_admin: bool = False  # MedCareCrew staff, who set clinics up
    setup: SetupState = SetupState()


class Session(Model):
    """One stretch of a doctor's working day, in the clinic's time zone."""

    start_time: time
    end_time: time


class HostSummary(Model):
    host_id: UUID
    display_name: str
    sessions: list[Session] = []  # empty = off today


class DayBooking(Model):
    booking_id: UUID
    host_id: UUID
    client_id: UUID
    client_name: str
    phone_e164: str
    service_name: str  # the visit type's name
    appointment_type_id: UUID  # to offer the same service when shifting the visit
    service_id: UUID | None = None  # decision 0011
    service_label: str | None = None  # the service's own name, shown as "Procedure · Dressing"
    starts_at: datetime
    ends_at: datetime
    status: BookingStatus
    source: Channel
    calendar_sync_status: CalendarSyncStatus
    version: int
    arrived_at: datetime | None = None
    started_at: datetime | None = None
    hold_expires_at: datetime | None = None  # set while the slot is only held
    request_expires_at: datetime | None = None  # J9: set while a request waits for an answer
    cancelled_at: datetime | None = None


class DeskItem(Model):
    item_id: UUID
    type: ItemType
    priority: Literal["normal", "urgent"]
    reason: ItemReason | str
    status: ItemStatus
    created_at: datetime
    client_name: str | None
    phone_e164: str | None
    booking_id: UUID | None
    assignee_user_id: UUID | None = None
    assignee_name: str | None = None
    contact_id: UUID | None = None
    conversation_id: UUID | None = None
    reply_via: ReplyVia = "phone"
    # The patient's last words, so the desk knows what this is about without opening the chat.
    # Staff-only, and never logged.
    last_message: str | None = None


class DeskItemList(Model):
    items: list[DeskItem]


class DayView(Model):
    date: date
    timezone: str
    hosts: list[HostSummary]
    bookings: list[DayBooking]  # sorted by starts_at, then host
    open_items: list[DeskItem]  # urgent first, then oldest first
    generated_at: datetime  # server time, for "updated 6 seconds ago"


# --- Lookups behind a booking taken on the telephone ----------------------------------------


class PhoneClient(Model):
    client_id: UUID
    full_name: str
    relationship_to_contact: str | None = None


class PhoneLookup(Model):
    """Who this number belongs to. `contact_id` is null when nobody has used it yet."""

    phone_e164: str
    contact_id: UUID | None
    opted_out: bool
    clients: list[PhoneClient]


class AppointmentService(Model):
    """A service under a visit type (decision 0011): same length, its own fee."""

    service_id: UUID
    name: str
    fee_amount: Decimal | None  # a decimal, sent as a string, like the type's fee
    sort_order: int
    active: bool = True


class AppointmentType(Model):
    appointment_type_id: UUID
    name: str
    description: str | None = None
    duration_min: int
    buffer_min: int
    # Rupees. A decimal, sent as a string ("500.00"), never a float: money must not round.
    fee_amount: Decimal | None
    sort_order: int
    google_color_id: str | None  # Google Calendar's own colour ids, "1" to "11"
    active: bool
    host_ids: list[UUID] = []  # the doctors who offer it
    # Active services. When there are any, a booking of this type names one (decision 0011).
    services: list[AppointmentService] = []


class AppointmentTypeList(Model):
    appointment_types: list[AppointmentType]


class Slot(Model):
    host_id: UUID
    host_name: str
    starts_at: datetime
    ends_at: datetime


class SlotList(Model):
    slots: list[Slot]
