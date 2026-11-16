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

from sqlalchemy import Connection, Engine, func, select, text

from packages.db.schema import (
    appointment_service,
    appointment_type,
    booking,
    client,
    host,
    host_appointment_type,
    org,
)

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
    """One bookable thing: a visit type, or one service under it (decision 0011)."""

    appointment_type_id: uuid.UUID
    name: str
    duration_min: int
    fee_amount: Decimal | None
    service_id: uuid.UUID | None = None
    type_name: str | None = None  # set for a service: the visit type it is under


@dataclass(frozen=True)
class HostView:
    """One active host, and the active appointment types it offers."""

    host_id: uuid.UUID
    name: str
    appointment_type_ids: tuple[uuid.UUID, ...]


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
    service_id: uuid.UUID | None
    service_name: str  # the service's name when the booking has one, else the visit type's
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


@contextmanager
def read_all_orgs(engine: Engine) -> Iterator[Connection]:
    """A read-only transaction across every org, for MedCareCrew admin screens only.

    No `app.org_id` is set: once the app stops connecting as the table owner, this needs a
    role that may read every org (the admin screens' own decision, not a per-route bypass).
    """
    with engine.connect() as conn, conn.begin():
        conn.execute(text("SET TRANSACTION READ ONLY"))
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
    """What a patient can book. A type with active services is listed once per service, at
    the service's own fee; a type without is listed as itself (decision 0011)."""
    types = conn.execute(
        select(appointment_type)
        .where(appointment_type.c.org_id == org_id, appointment_type.c.active)
        .order_by(appointment_type.c.sort_order, appointment_type.c.name)
    ).all()
    under: dict[uuid.UUID, list[ServiceView]] = {}
    for s in conn.execute(
        select(appointment_service)
        .where(appointment_service.c.org_id == org_id, appointment_service.c.active)
        .order_by(appointment_service.c.sort_order, appointment_service.c.name)
    ):
        under.setdefault(s.appointment_type_id, []).append(
            ServiceView(s.appointment_type_id, s.name, 0, s.fee_amount, s.id)
        )
    found: list[ServiceView] = []
    for t in types:
        listed = under.get(t.id)
        if not listed:
            found.append(ServiceView(t.id, t.name, t.duration_min, t.fee_amount))
            continue
        found.extend(
            ServiceView(t.id, s.name, t.duration_min, s.fee_amount, s.service_id, t.name)
            for s in listed
        )
    return found


def hosts(conn: Connection, org_id: uuid.UUID) -> list[HostView]:
    """Active hosts by name, each with the active types it offers. A host with no "I offer"
    rows offers every active type (0006), as the desk's own reads treat it."""
    active_types = [
        row.id
        for row in conn.execute(
            select(appointment_type.c.id)
            .where(appointment_type.c.org_id == org_id, appointment_type.c.active)
            .order_by(appointment_type.c.sort_order, appointment_type.c.name)
        )
    ]
    chosen: dict[uuid.UUID, set[uuid.UUID]] = {}
    for link in conn.execute(
        select(host_appointment_type.c.host_id, host_appointment_type.c.appointment_type_id).where(
            host_appointment_type.c.org_id == org_id
        )
    ):
        chosen.setdefault(link.host_id, set()).add(link.appointment_type_id)
    rows = conn.execute(
        select(host.c.id, host.c.display_name)
        .where(host.c.org_id == org_id, host.c.active)
        .order_by(host.c.display_name)
    )
    return [
        HostView(
            r.id,
            r.display_name,
            tuple(t for t in active_types if r.id not in chosen or t in chosen[r.id]),
        )
        for r in rows
    ]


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
            func.coalesce(appointment_service.c.name, appointment_type.c.name).label(
                "service_name"
            ),
            host.c.display_name,
        )
        .join(client, client.c.id == booking.c.client_id)
        .join(appointment_type, appointment_type.c.id == booking.c.appointment_type_id)
        .outerjoin(appointment_service, appointment_service.c.id == booking.c.service_id)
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
            service_id=r.service_id,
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
