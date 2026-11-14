"""The doctor's calendar: Google Calendar sync, and the hours commands behind screen "Calendar".

Google sync (`calendar.*`) moved here from `commands.py`. Task J8 adds repeating hours as a
series and one-off open or closed time, so a doctor edits their week the way they would in
Google Calendar.

Two notes for the handlers, which this file cannot enforce:
- `series_id` and `interval_weeks` on `availability_rule` need a migration, which goes in its
  own pull request (AGENTS.md rule 6).
- A doctor may run these for their own column only. The contract allows the `host` actor; the
  handler must still check that the host row belongs to that user, or any doctor could edit
  any other doctor's hours.
"""

from datetime import date, time
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from packages.contracts.commands import Model

ExceptionKind = Literal["open", "closed"]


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


class CalendarDisconnect(Model):
    """The doctor stops Google sync. Visits stay booked; new ones are not sent to Google."""

    host_id: UUID


class CalendarDisconnectResult(Model):
    host_id: UUID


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


# --- Repeating hours (J8) ------------------------------------------------------------------


class AvailabilitySeriesSave(Model):
    """One repeating block of hours, like one repeating event.

    Saving Mon-Fri 09:30-13:30 writes five weekly rules that share a `series_id` and change
    together. `series_id` null starts a new series; otherwise every rule in it is replaced.
    """

    host_id: UUID
    series_id: UUID | None = None
    weekdays: list[int] = Field(min_length=1, max_length=7, description="0 = Monday")
    start_time: time
    end_time: time
    appointment_type_ids: list[UUID] = Field(default_factory=list, description="Empty = all")
    interval_weeks: int = Field(default=1, ge=1, le=8, description="2 = every other week")
    valid_from: date
    valid_to: date | None = None
    needs_approval: bool = False  # J9: bookings in these hours wait for an answer


class AvailabilitySeriesResult(Model):
    host_id: UUID
    series_id: UUID
    rule_count: int


class AvailabilitySeriesDelete(Model):
    host_id: UUID
    series_id: UUID


# --- One-off open or closed time (J8) -------------------------------------------------------


class AvailabilityExceptionAdd(Model):
    """Extra hours, or closed time such as leave.

    Closing time leaves the visits inside it booked and raises one desk item for each, so a
    person decides what happens to each patient. `visits_inside` says how many that is.
    """

    host_id: UUID
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    kind: ExceptionKind
    appointment_type_ids: list[UUID] = Field(default_factory=list, description="Empty = all")
    reason: str | None = Field(default=None, max_length=120)
    needs_approval: bool = False  # J9: open time only; bookings in it wait for an answer


class AvailabilityExceptionResult(Model):
    exception_id: UUID
    visits_inside: int = 0


class AvailabilityExceptionRemove(Model):
    host_id: UUID
    exception_id: UUID
