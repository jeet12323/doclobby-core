"""The doctor's calendar (task J8): weekly hours, one-off time, Google's busy time, visits.

The screen is laid out like Google Calendar, so the server does the expanding: it returns the
rules as saved *and* the open blocks for each date in the range, with closed time already
taken out. The browser never works out which weeks a repeat falls on.

Endpoints:
    GET /v1/hosts/{host_id}/availability          -> WeeklyHours
    GET /v1/hosts/{host_id}/calendar?from=&to=    -> HostCalendar
    GET /v1/hosts/{host_id}/connection            -> CalendarConnection
"""

from datetime import date, datetime, time
from uuid import UUID

from packages.contracts.calendar import ExceptionKind
from packages.contracts.commands import Model
from packages.contracts.reads import DayBooking


class AvailabilityRule(Model):
    """A weekly rule as `availability.save` takes it. Weekday 0 is Monday."""

    weekday: int
    start_time: time
    end_time: time
    appointment_type_ids: list[UUID] = []
    needs_approval: bool = False  # J9: bookings in these hours wait for an answer


class WeeklyHours(Model):
    host_id: UUID
    rules: list[AvailabilityRule]
    valid_from: date | None = None
    valid_to: date | None = None


class HoursRule(AvailabilityRule):
    """One saved rule. Rules saved together share a `series_id` and change together."""

    rule_id: UUID
    series_id: UUID
    interval_weeks: int = 1  # 2 = every other week, counted from valid_from's week
    valid_from: date
    valid_to: date | None = None


class HoursException(Model):
    exception_id: UUID
    starts_at: datetime
    ends_at: datetime
    kind: ExceptionKind
    appointment_type_ids: list[UUID] = []
    reason: str | None = None
    needs_approval: bool = False  # J9: for open time only


class HoursBlock(Model):
    """Open hours on one date, expanded by the server. Closed time is already removed."""

    starts_at: datetime
    ends_at: datetime
    appointment_type_ids: list[UUID] = []
    rule_id: UUID | None = None
    series_id: UUID | None = None
    exception_id: UUID | None = None  # set when this block comes from extra time
    needs_approval: bool = False  # J9


class BusyInterval(Model):
    """Busy time from the doctor's other Google calendars: times only, never what it is."""

    starts_at: datetime
    ends_at: datetime


class FreeTime(Model):
    """Open hours nobody has taken: not booked, not held, not busy in Google, not past.

    Drawn as green "Open" blocks. A visit's gap after it counts as taken.
    """

    starts_at: datetime
    ends_at: datetime


class HostCalendar(Model):
    host_id: UUID
    from_date: date
    to_date: date
    timezone: str
    rules: list[HoursRule]
    hours: list[HoursBlock]
    exceptions: list[HoursException]
    busy: list[BusyInterval]
    visits: list[DayBooking]
    free: list[FreeTime] = []


class CalendarConnection(Model):
    host_id: UUID
    connected: bool
    google_email: str | None = None
    calendar_name: str = "Doclobby Appointments"


class GoogleConnectLink(Model):
    """A signed link that starts one doctor's Google connect (B4).

    POST /v1/hosts/{host_id}/google-calendar/connect-link. A doctor gets one for themselves; an
    owner or admin gets one for any doctor at the clinic, to open or to send on. It works for
    7 days, for that doctor only. Opening it needs no Doclobby session: the link is the grant.
    """

    url: str
    expires_at: datetime
