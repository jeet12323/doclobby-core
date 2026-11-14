"""Staff read queries (task J4): what the desk web app draws.

One org per query, as the agent reads are one contact per query. These build the models in
`packages/contracts/reads.py` directly, because the desk views are deep (a day holds doctors,
visits and items) and mapping them twice would only invite the two shapes to drift.

Everything here reads. Nothing writes, and nothing decides permissions: `apps/api` does that
before it calls, and the row-level security policies hold underneath.

Rule 13: these carry patient names, phone numbers and the patient's last message. They are
for the screen, never for a log line.
"""

import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection, Select, and_, func, or_, select

from packages.contracts.reads import (
    AppointmentService,
    AppointmentType,
    AppointmentTypeList,
    DayBooking,
    DayView,
    DeskItem,
    DeskItemList,
    HostSummary,
    ItemStatus,
    Me,
    PhoneClient,
    PhoneLookup,
    Session,
    SetupState,
    Slot,
    SlotList,
)
from packages.contracts.reads_calendar import AvailabilityRule, WeeklyHours
from packages.contracts.reads_chat import ChatMessage, Conversation
from packages.core.availability import load_availability
from packages.core.slots import find_slots
from packages.db.schema import (
    appointment_service,
    appointment_type,
    availability_rule,
    booking,
    calendar_connection,
    client,
    contact,
    conversation,
    host,
    host_appointment_type,
    item,
    org,
    user_account,
    utterance,
)
from packages.db.schema import (
    conversation as conversation_table,
)

# Visits that still hold their slot, and so belong on the board.
ON_THE_BOARD = (
    "held",
    "requested",
    "booked",
    "confirmed",
    "arrived",
    "in_consult",
    "completed",
    "no_show",
)


def me(conn: Connection, org_id: uuid.UUID, user_id: uuid.UUID) -> Me:
    """Who is signed in, and how far their setup has got."""
    row = conn.execute(
        select(
            user_account.c.id,
            user_account.c.display_name,
            user_account.c.role,
            user_account.c.email,
            user_account.c.platform_admin,
            user_account.c.setup_completed_at,
            org.c.name.label("org_name"),
            org.c.timezone,
            host.c.id.label("host_id"),
        )
        .select_from(user_account.join(org, org.c.id == user_account.c.org_id))
        .join(host, and_(host.c.user_id == user_account.c.id, host.c.active), isouter=True)
        .where(user_account.c.org_id == org_id, user_account.c.id == user_id)
    ).one()
    return Me(
        user_id=row.id,
        display_name=row.display_name,
        role=row.role,
        org_id=org_id,
        org_name=row.org_name,
        timezone=row.timezone,
        email=row.email,
        host_id=row.host_id,
        platform_admin=row.platform_admin,
        setup=_setup_state(conn, org_id, row.host_id, finished=row.setup_completed_at is not None),
    )


def _setup_state(
    conn: Connection, org_id: uuid.UUID, host_id: uuid.UUID | None, *, finished: bool = False
) -> SetupState:
    """What this person still has to do. Doctors have hours and a calendar; the desk does not.

    `finished` is `setup.complete` (Finish was pressed). A doctor also counts as done once the
    work is, so a clinic set up before Finish existed is not sent back through setup.
    """
    if host_id is None:
        return SetupState(types_chosen=_has_types(conn, org_id), desk_welcomed=finished)
    connected = conn.execute(
        select(calendar_connection.c.id).where(
            calendar_connection.c.org_id == org_id,
            calendar_connection.c.host_id == host_id,
            calendar_connection.c.status == "healthy",  # the statuses migration 0001 allows
        )
    ).first()
    hours = _sessions(conn, org_id, host_id, date.today(), ZoneInfo("UTC"), whole_week=True)
    state = SetupState(
        calendar_connected=connected is not None,
        types_chosen=_has_types(conn, org_id),
        hours_set=bool(hours),
    )
    work_done = state.calendar_connected and state.types_chosen and state.hours_set
    return state.model_copy(
        update={"doctor_done": finished or work_done, "desk_welcomed": finished}
    )


def _has_types(conn: Connection, org_id: uuid.UUID) -> bool:
    found = conn.execute(
        select(appointment_type.c.id).where(
            appointment_type.c.org_id == org_id, appointment_type.c.active
        )
    ).first()
    return found is not None


def day(conn: Connection, org_id: uuid.UUID, on: date, timezone: ZoneInfo) -> DayView:
    """One day's board: the doctors working, their visits, and what needs a person."""
    start = datetime.combine(on, time(), timezone)
    end = start + timedelta(days=1)
    doctors = [
        _host_summary(conn, org_id, row, on, timezone)
        for row in conn.execute(
            select(host.c.id, host.c.display_name)
            .where(host.c.org_id == org_id, host.c.active)
            .order_by(host.c.display_name)
        )
    ]
    visits = [
        day_booking(row)
        for row in conn.execute(
            booking_query(org_id)
            .where(booking.c.starts_at >= start, booking.c.starts_at < end)
            .where(
                or_(
                    booking.c.status.in_(ON_THE_BOARD),
                    # A cancelled visit stays on the board for the rest of the day, so the desk
                    # can see the gap it left and who to call.
                    and_(booking.c.status == "cancelled", booking.c.cancelled_at.is_not(None)),
                )
            )
            .order_by(booking.c.starts_at, booking.c.host_id)
        )
    ]
    return DayView(
        date=on,
        timezone=str(timezone),
        hosts=doctors,
        bookings=visits,
        open_items=items(conn, org_id, ("open", "claimed")).items,
        generated_at=datetime.now(timezone),
    )


def _host_summary(
    conn: Connection, org_id: uuid.UUID, row: Any, on: date, timezone: ZoneInfo
) -> HostSummary:
    return HostSummary(
        host_id=row.id,
        display_name=row.display_name,
        sessions=_sessions(conn, org_id, row.id, on, timezone),
    )


def _sessions(
    conn: Connection,
    org_id: uuid.UUID,
    host_id: uuid.UUID,
    on: date,
    timezone: ZoneInfo,
    *,
    whole_week: bool = False,
) -> list[Session]:
    """The doctor's working stretches on that date, from their weekly rules.

    Extra and closed time are one-off intervals, not hours, so the calendar read (J8) shows
    them; the board only needs "09:30-13:30, 17:00-20:00" or "Off today".
    """
    start = datetime.combine(on, time(), timezone)
    rules = load_availability(conn, org_id, host_id, start, start + timedelta(days=1)).rules
    days = range(7) if whole_week else (on.weekday(),)
    found = sorted(
        {
            (rule.start, rule.end)
            for weekday in days
            for rule in rules
            if rule.weekday == weekday
            and (rule.valid_from is None or on >= rule.valid_from)
            and (rule.valid_to is None or on <= rule.valid_to)
        }
    )
    return [Session(start_time=s, end_time=e) for s, e in found]


def booking_query(org_id: uuid.UUID) -> Select[tuple[object, ...]]:
    return (
        select(
            booking.c.id,
            booking.c.host_id,
            booking.c.client_id,
            booking.c.appointment_type_id,
            booking.c.service_id,
            booking.c.starts_at,
            booking.c.ends_at,
            booking.c.status,
            booking.c.source,
            booking.c.calendar_sync_status,
            booking.c.version,
            booking.c.arrived_at,
            booking.c.started_at,
            booking.c.hold_expires_at,
            booking.c.request_expires_at,
            booking.c.cancelled_at,
            client.c.full_name.label("client_name"),
            contact.c.phone_e164,
            appointment_type.c.name.label("service_name"),
            appointment_service.c.name.label("service_label"),
        )
        .select_from(
            booking.join(client, client.c.id == booking.c.client_id)
            .join(contact, contact.c.id == client.c.contact_id)
            .join(appointment_type, appointment_type.c.id == booking.c.appointment_type_id)
            .outerjoin(appointment_service, appointment_service.c.id == booking.c.service_id)
        )
        .where(booking.c.org_id == org_id)
    )


def day_booking(row: Any) -> DayBooking:
    return DayBooking(
        booking_id=row.id,
        host_id=row.host_id,
        client_id=row.client_id,
        client_name=row.client_name,
        phone_e164=row.phone_e164,
        service_name=row.service_name,
        appointment_type_id=row.appointment_type_id,
        service_id=row.service_id,
        service_label=row.service_label,
        starts_at=row.starts_at,
        ends_at=row.ends_at,
        status=row.status,
        source=row.source,
        calendar_sync_status=row.calendar_sync_status,
        version=row.version,
        arrived_at=row.arrived_at,
        started_at=row.started_at,
        hold_expires_at=row.hold_expires_at,
        request_expires_at=row.request_expires_at,
        cancelled_at=row.cancelled_at,
    )


def items(
    conn: Connection, org_id: uuid.UUID, statuses: tuple[ItemStatus, ...] = ("open", "claimed")
) -> DeskItemList:
    """What needs a person: urgent first, then oldest first.

    `last_message` is the patient's own words, so the desk knows what an item is about without
    opening the chat. It never leaves the screen.
    """
    last_inbound = (
        select(utterance.c.text)
        .where(
            utterance.c.conversation_id == item.c.conversation_id,
            utterance.c.direction == "in",
            utterance.c.text.is_not(None),
        )
        .order_by(utterance.c.created_at.desc())
        .limit(1)
        .correlate(item)
        .scalar_subquery()
    )
    rows = conn.execute(
        select(
            item.c.id,
            item.c.type,
            item.c.priority,
            item.c.reason,
            item.c.status,
            item.c.created_at,
            item.c.booking_id,
            item.c.contact_id,
            item.c.conversation_id,
            item.c.assignee_user_id,
            user_account.c.display_name.label("assignee_name"),
            contact.c.phone_e164,
            contact.c.whatsapp_opt_out_at,
            client.c.full_name.label("client_name"),
            conversation.c.id.label("chat_id"),
            last_inbound.label("last_message"),
        )
        .select_from(
            item.join(user_account, user_account.c.id == item.c.assignee_user_id, isouter=True)
            .join(contact, contact.c.id == item.c.contact_id, isouter=True)
            .join(
                client,
                and_(client.c.contact_id == contact.c.id, client.c.org_id == org_id),
                isouter=True,
            )
            .join(conversation, conversation.c.id == item.c.conversation_id, isouter=True)
        )
        .where(item.c.org_id == org_id, item.c.status.in_(statuses))
        .order_by((item.c.priority == "urgent").desc(), item.c.created_at)
    ).all()
    seen: set[uuid.UUID] = set()
    found: list[DeskItem] = []
    for row in rows:
        if row.id in seen:  # a contact with several clients joins more than once
            continue
        seen.add(row.id)
        reachable = row.chat_id is not None and row.whatsapp_opt_out_at is None
        found.append(
            DeskItem(
                item_id=row.id,
                type=row.type,
                priority=row.priority,
                reason=row.reason,
                status=row.status,
                created_at=row.created_at,
                client_name=row.client_name,
                phone_e164=row.phone_e164,
                booking_id=row.booking_id,
                assignee_user_id=row.assignee_user_id,
                assignee_name=row.assignee_name,
                contact_id=row.contact_id,
                conversation_id=row.conversation_id,
                reply_via="whatsapp" if reachable else "phone",
                last_message=row.last_message,
            )
        )
    return DeskItemList(items=found)


def phone_lookup(conn: Connection, org_id: uuid.UUID, phone_e164: str) -> PhoneLookup:
    """Who this number belongs to, for a booking taken on the telephone."""
    found = conn.execute(
        select(contact.c.id, contact.c.whatsapp_opt_out_at).where(
            contact.c.org_id == org_id, contact.c.phone_e164 == phone_e164
        )
    ).first()
    if found is None:
        return PhoneLookup(phone_e164=phone_e164, contact_id=None, opted_out=False, clients=[])
    people = conn.execute(
        select(client.c.id, client.c.full_name, client.c.relationship_to_contact)
        .where(client.c.org_id == org_id, client.c.contact_id == found.id)
        .order_by(client.c.created_at)
    )
    return PhoneLookup(
        phone_e164=phone_e164,
        contact_id=found.id,
        opted_out=found.whatsapp_opt_out_at is not None,
        clients=[
            PhoneClient(
                client_id=p.id,
                full_name=p.full_name,
                relationship_to_contact=p.relationship_to_contact,
            )
            for p in people
        ],
    )


def appointment_types(conn: Connection, org_id: uuid.UUID) -> AppointmentTypeList:
    """Every visit type the clinic offers, with the doctors who offer it."""
    rows = conn.execute(
        select(appointment_type)
        .where(appointment_type.c.org_id == org_id, appointment_type.c.active)
        .order_by(appointment_type.c.sort_order, appointment_type.c.name)
    ).all()
    services = services_by_type(conn, org_id)
    offered_by = _offered_by(conn, org_id, [row.id for row in rows])
    return AppointmentTypeList(
        appointment_types=[
            AppointmentType(
                appointment_type_id=row.id,
                name=row.name,
                description=row.description,
                duration_min=row.duration_min,
                buffer_min=row.buffer_min,
                fee_amount=row.fee_amount,
                sort_order=row.sort_order,
                google_color_id=row.google_color_id,
                active=row.active,
                services=services.get(row.id, []),
                host_ids=offered_by[row.id],
            )
            for row in rows
        ]
    )


def _offered_by(
    conn: Connection, org_id: uuid.UUID, type_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Which active doctors offer each type. A doctor with no "I offer" rows offers every
    type (0006), so a clinic that never opened that screen books as before."""
    doctors = (
        conn.execute(
            select(host.c.id)
            .where(host.c.org_id == org_id, host.c.active)
            .order_by(host.c.created_at)
        )
        .scalars()
        .all()
    )
    chosen: dict[uuid.UUID, set[uuid.UUID]] = {}
    for link in conn.execute(
        select(host_appointment_type.c.host_id, host_appointment_type.c.appointment_type_id).where(
            host_appointment_type.c.org_id == org_id
        )
    ):
        chosen.setdefault(link.host_id, set()).add(link.appointment_type_id)
    return {t: [d for d in doctors if d not in chosen or t in chosen[d]] for t in type_ids}


def weekly_hours(conn: Connection, org_id: uuid.UUID, host_id: uuid.UUID) -> WeeklyHours | None:
    """One doctor's weekly hours as `availability.save` last saved them; None for no doctor."""
    found = conn.execute(
        select(host.c.id).where(host.c.org_id == org_id, host.c.id == host_id)
    ).first()
    if found is None:
        return None
    rules = conn.execute(
        select(availability_rule)
        .where(availability_rule.c.org_id == org_id, availability_rule.c.host_id == host_id)
        .order_by(availability_rule.c.weekday, availability_rule.c.start_time)
    ).all()
    first = rules[0] if rules else None
    return WeeklyHours(
        host_id=host_id,
        rules=[
            AvailabilityRule(
                weekday=r.weekday,
                start_time=r.start_time,
                end_time=r.end_time,
                appointment_type_ids=list(r.appointment_type_ids),
                needs_approval=r.needs_approval,
            )
            for r in rules
        ],
        # Rules are saved together, so they share their dates: the first one's stand for all.
        valid_from=first.valid_from if first else None,
        valid_to=first.valid_to if first else None,
    )


def services_by_type(
    conn: Connection, org_id: uuid.UUID
) -> dict[uuid.UUID, list[AppointmentService]]:
    """Each visit type's active services, in the clinic's order (decision 0011)."""
    found: dict[uuid.UUID, list[AppointmentService]] = {}
    for s in conn.execute(
        select(appointment_service)
        .where(appointment_service.c.org_id == org_id, appointment_service.c.active)
        .order_by(appointment_service.c.sort_order, appointment_service.c.name)
    ):
        found.setdefault(s.appointment_type_id, []).append(
            AppointmentService(
                service_id=s.id, name=s.name, fee_amount=s.fee_amount, sort_order=s.sort_order
            )
        )
    return found


def slots_on(
    conn: Connection,
    org_id: uuid.UUID,
    *,
    on: date,
    appointment_type_id: uuid.UUID,
    timezone: ZoneInfo,
    now: datetime,
    host_id: uuid.UUID | None = None,
    limit: int = 9,
) -> SlotList:
    """Open times on one date, for a booking the desk is taking now.

    The desk books for a patient on the telephone, so unlike the assistant it may offer the
    next few minutes: the lead time is zero, and a time already past is simply not open.
    """
    start = datetime.combine(on, time(), timezone)
    end = start + timedelta(days=1)
    found = find_slots(
        conn,
        org_id,
        appointment_type_id,
        now=now,
        after=max(start, now),
        host_id=host_id,
        limit=limit,
        lead=timedelta(0),
    )
    return SlotList(
        slots=[
            Slot(host_id=s.host_id, host_name=s.host_name, starts_at=s.starts_at, ends_at=s.ends_at)
            for s in found
            if s.starts_at < end
        ]
    )


def host_count(conn: Connection, org_id: uuid.UUID) -> int:
    """How many doctors the clinic has, for the owner's checklist."""
    return int(
        conn.execute(
            select(func.count()).select_from(host).where(host.c.org_id == org_id, host.c.active)
        ).scalar_one()
    )


# --- The desk's own chat (J6) ----------------------------------------------------------------

WINDOW = timedelta(hours=24)


def chat(
    conn: Connection, org_id: uuid.UUID, conversation_id: uuid.UUID, *, limit: int = 50
) -> Conversation:
    """One conversation and its last messages, oldest first.

    This is message text, so it is staff-only and never logged. `window_closes_at` is 24 hours
    after the patient's last message: the screen greys the box out before a send is tried.
    """
    chat_row = conn.execute(
        select(
            conversation_table.c.id,
            conversation_table.c.contact_id,
            conversation_table.c.last_inbound_at,
            conversation_table.c.handoff_user_id,
            contact.c.phone_e164,
            contact.c.whatsapp_opt_out_at,
            user_account.c.display_name.label("paused_by_name"),
        )
        .select_from(
            conversation_table.join(contact, contact.c.id == conversation_table.c.contact_id).join(
                user_account,
                user_account.c.id == conversation_table.c.handoff_user_id,
                isouter=True,
            )
        )
        .where(conversation_table.c.org_id == org_id, conversation_table.c.id == conversation_id)
    ).first()
    if chat_row is None:
        raise LookupError("No such conversation")

    client_name = conn.execute(
        select(client.c.full_name)
        .where(client.c.org_id == org_id, client.c.contact_id == chat_row.contact_id)
        .order_by(client.c.created_at)
        .limit(1)
    ).scalar_one_or_none()
    # The newest `limit` messages, then turned back the way a chat reads.
    rows = conn.execute(
        select(utterance)
        .where(utterance.c.org_id == org_id, utterance.c.conversation_id == conversation_id)
        .order_by(utterance.c.created_at.desc(), utterance.c.id.desc())
        .limit(limit)
    ).all()
    return Conversation(
        conversation_id=chat_row.id,
        contact_id=chat_row.contact_id,
        client_name=client_name,
        phone_e164=chat_row.phone_e164,
        window_closes_at=(chat_row.last_inbound_at + WINDOW if chat_row.last_inbound_at else None),
        assistant_paused=chat_row.handoff_user_id is not None,
        paused_by_name=chat_row.paused_by_name,
        opted_out=chat_row.whatsapp_opt_out_at is not None,
        messages=[_message(row, client_name) for row in reversed(rows)],
    )


def _message(row: Any, client_name: str | None) -> ChatMessage:
    author = (
        "patient" if row.direction == "in" else ("desk" if row.actor == "desk" else "assistant")
    )
    names = {"patient": client_name or "Patient", "assistant": "Assistant", "desk": "The desk"}
    return ChatMessage(
        message_id=row.id,
        direction=row.direction,
        author=author,
        author_name=names[author],
        text=row.text or "",
        created_at=row.created_at,
        delivery_status=row.delivery_status,
        # A template is the clinic's own words, sent as approved: the screen marks it so staff
        # know no model wrote it.
        fixed_text=row.kind == "template",
    )
