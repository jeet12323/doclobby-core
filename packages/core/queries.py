"""Patient-scoped read queries (task A3): what the agent API (A11) serves to MCP tools.

Every query is limited to one org, and the patient ones to one contact: the caller passes the
contact from the verified runtime context, never from model arguments (rule 14). Results are
plain Core values; apps/api maps them to the MCP contract, which Core does not import.

Reads run in their own short transaction with `app.org_id` set, like commands, so row-level
security applies once the app stops connecting as the table owner.
"""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Connection, Engine, select, text

from packages.db.schema import appointment_type, booking, client, host, org

LIVE = ("booked", "confirmed")


@dataclass(frozen=True)
class ClinicView:
    name: str
    timezone: str
    consent_version: str
    consent_notice: str
    directions: str | None
    emergency_message: str
    agent_playbook: str  # decision 0002: org.settings["agent"]["playbook"]


@dataclass(frozen=True)
class ServiceView:
    appointment_type_id: uuid.UUID
    name: str
    duration_min: int
    fee_amount: Decimal | None


@dataclass(frozen=True)
class ClientView:
    client_id: uuid.UUID
    full_name: str


@dataclass(frozen=True)
class BookingView:
    booking_id: uuid.UUID
    client_id: uuid.UUID
    client_name: str
    appointment_type_id: uuid.UUID
    service_name: str
    host_id: uuid.UUID
    host_name: str
    starts_at: datetime
    ends_at: datetime
    status: str
    version: int


@contextmanager
def read(engine: Engine, org_id: uuid.UUID) -> Iterator[Connection]:
    """A read-only transaction scoped to one org."""
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
        conn.execute(text("SELECT set_config('app.org_id', :o, true)"), {"o": str(org_id)})
        yield conn


def clinic_info(conn: Connection, org_id: uuid.UUID) -> ClinicView:
    row = conn.execute(select(org).where(org.c.id == org_id)).one()
    settings = row.settings or {}
    agent = settings.get("agent") or {}
    return ClinicView(
        name=row.name,
        timezone=row.timezone,
        consent_version=str(settings.get("consent_version", "")),
        consent_notice=str(settings.get("consent_notice", "")),
        directions=settings.get("directions"),
        emergency_message=str(settings.get("emergency_message", "")),
        agent_playbook=str(agent.get("playbook", "")),
    )


def services(conn: Connection, org_id: uuid.UUID) -> list[ServiceView]:
    rows = conn.execute(
        select(appointment_type)
        .where(appointment_type.c.org_id == org_id, appointment_type.c.active)
        .order_by(appointment_type.c.sort_order, appointment_type.c.name)
    )
    return [ServiceView(r.id, r.name, r.duration_min, r.fee_amount) for r in rows]


def contact_clients(conn: Connection, org_id: uuid.UUID, contact_id: uuid.UUID) -> list[ClientView]:
    rows = conn.execute(
        select(client.c.id, client.c.full_name)
        .where(client.c.org_id == org_id, client.c.contact_id == contact_id)
        .order_by(client.c.created_at)
    )
    return [ClientView(r.id, r.full_name) for r in rows]


def contact_bookings(
    conn: Connection, org_id: uuid.UUID, contact_id: uuid.UUID, now: datetime
) -> list[BookingView]:
    """Upcoming booked or confirmed visits for every patient on this phone, soonest first."""
    rows = conn.execute(
        select(
            booking,
            client.c.full_name,
            appointment_type.c.name.label("service_name"),
            host.c.display_name,
        )
        .join(client, client.c.id == booking.c.client_id)
        .join(appointment_type, appointment_type.c.id == booking.c.appointment_type_id)
        .join(host, host.c.id == booking.c.host_id)
        .where(
            booking.c.org_id == org_id,
            client.c.contact_id == contact_id,
            booking.c.status.in_(LIVE),
            booking.c.ends_at > now,
        )
        .order_by(booking.c.starts_at)
    )
    return [
        BookingView(
            booking_id=r.id,
            client_id=r.client_id,
            client_name=r.full_name,
            appointment_type_id=r.appointment_type_id,
            service_name=r.service_name,
            host_id=r.host_id,
            host_name=r.display_name,
            starts_at=r.starts_at,
            ends_at=r.ends_at,
            status=r.status,
            version=r.version,
        )
        for r in rows
    ]
