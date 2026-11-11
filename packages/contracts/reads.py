"""Read models for the desk web app: the boundary between Track A (apps/api) and Track B (apps/web).

These are staff-only views behind a staff token, so they may carry patient names and phone
numbers. Never log them. The web app's TypeScript types are generated from the API's OpenAPI
schema, which these models define.

Endpoints:
    GET /v1/me                     -> Me
    GET /v1/day?date=YYYY-MM-DD    -> DayView (date is in the clinic time zone)
    GET /v1/items?status=open      -> DeskItemList
Writes go through POST /v1/commands/{name}; see commands.py.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from packages.contracts.commands import BookingStatus, ItemType, Model, StaffRole

CalendarSyncStatus = Literal["not_required", "pending", "synced", "failed"]
ItemStatus = Literal["open", "claimed", "done", "cancelled"]


class Me(Model):
    user_id: UUID
    display_name: str
    role: StaffRole
    org_id: UUID
    org_name: str
    timezone: str


class HostSummary(Model):
    host_id: UUID
    display_name: str


class DayBooking(Model):
    booking_id: UUID
    host_id: UUID
    client_id: UUID
    client_name: str
    phone_e164: str
    service_name: str
    starts_at: datetime
    ends_at: datetime
    status: BookingStatus
    source: str
    calendar_sync_status: CalendarSyncStatus
    version: int


class DeskItem(Model):
    item_id: UUID
    type: ItemType
    priority: Literal["normal", "urgent"]
    reason: str
    status: ItemStatus
    created_at: datetime
    client_name: str | None
    phone_e164: str | None
    booking_id: UUID | None


class DeskItemList(Model):
    items: list[DeskItem]


class DayView(Model):
    date: date
    timezone: str
    hosts: list[HostSummary]
    bookings: list[DayBooking]  # sorted by starts_at, then host
    open_items: list[DeskItem]  # urgent first, then oldest first
