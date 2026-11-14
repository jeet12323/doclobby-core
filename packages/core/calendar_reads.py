"""Reads behind connecting a doctor's Google Calendar (task B4). Writes go through commands."""

import uuid
from dataclasses import dataclass

from sqlalchemy import Connection, select

from packages.contracts.reads_calendar import CalendarConnection
from packages.db.schema import calendar_connection, host, org


@dataclass(frozen=True)
class CalendarTarget:
    """What the OAuth callback needs to find or create the doctor's Doclobby calendar."""

    timezone: str
    google_email: str | None  # the account connected last time, if any
    calendar_id: str | None


def calendar_target(
    conn: Connection, org_id: uuid.UUID, host_id: uuid.UUID
) -> CalendarTarget | None:
    """None when the doctor is not at this clinic or no longer active."""
    row = conn.execute(
        select(
            org.c.timezone,
            calendar_connection.c.google_email,
            calendar_connection.c.doclobby_calendar_id,
        )
        .select_from(host)
        .join(org, org.c.id == host.c.org_id)
        .outerjoin(calendar_connection, calendar_connection.c.host_id == host.c.id)
        .where(host.c.org_id == org_id, host.c.id == host_id, host.c.active)
    ).first()
    if row is None:
        return None
    return CalendarTarget(row.timezone, row.google_email, row.doclobby_calendar_id)


def connection_view(
    conn: Connection, org_id: uuid.UUID, host_id: uuid.UUID
) -> CalendarConnection | None:
    """Is this doctor's Google Calendar connected? None when there is no such doctor."""
    row = conn.execute(
        select(host.c.id, calendar_connection.c.status, calendar_connection.c.google_email)
        .outerjoin(calendar_connection, calendar_connection.c.host_id == host.c.id)
        .where(host.c.org_id == org_id, host.c.id == host_id)
    ).first()
    if row is None:
        return None
    connected = row.status == "healthy"
    return CalendarConnection(
        host_id=host_id,
        connected=connected,
        google_email=row.google_email if connected else None,
    )
