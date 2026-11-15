"""The owner's screens (J4): the team, and the setup checklist. Writes are commands.

A team row is a person who has signed in, or an invite not accepted yet, so the owner sees one
list. The same rows feed MedCareCrew's clinic list (admin_reads).
"""

import uuid
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, func, select

from packages.contracts.reads_team import (
    SetupChecklist,
    TeamList,
    TeamMember,
    WhatsAppSummary,
)
from packages.core import clinic_copy
from packages.db.schema import (
    availability_rule,
    calendar_connection,
    host,
    invite,
    org,
    user_account,
    whatsapp_number,
)

NOT_STARTED = "MedCareCrew is setting up your WhatsApp number. We will tell you when it is live."
OrgFilter = Callable[[Any], Any]  # given a table's org_id column, the condition to apply


def people_by_org(
    conn: Connection, now: datetime, which: OrgFilter
) -> dict[uuid.UUID, list[TeamMember]]:
    """Active people, then open invites, for each org the filter keeps, oldest first."""
    doctors = set(
        conn.execute(
            select(host.c.user_id).where(
                which(host.c.org_id), host.c.active, host.c.user_id.is_not(None)
            )
        ).scalars()
    )
    people: dict[uuid.UUID, list[TeamMember]] = defaultdict(list)
    for u in conn.execute(
        select(user_account)
        .where(which(user_account.c.org_id), user_account.c.active)
        .order_by(user_account.c.created_at)
    ):
        people[u.org_id].append(
            TeamMember(
                user_id=u.id,
                invite_id=None,
                display_name=u.display_name,
                email=u.email or "",
                role=u.role,
                sees_patients=u.id in doctors,
                status="ready" if u.setup_completed_at else "setting_up",
            )
        )
    for i in conn.execute(
        select(invite)
        .where(which(invite.c.org_id), invite.c.accepted_at.is_(None))
        .order_by(invite.c.created_at)
    ):
        people[i.org_id].append(
            TeamMember(
                user_id=None,
                invite_id=i.id,
                display_name=i.display_name,
                email=i.email,
                role=i.role,
                sees_patients=i.sees_patients,
                status="invited" if i.expires_at > now else "invite_expired",
                invited_at=i.created_at,
            )
        )
    return people


def team(conn: Connection, org_id: uuid.UUID, now: datetime) -> TeamList:
    return TeamList(members=people_by_org(conn, now, lambda c: c == org_id)[org_id])


def setup_checklist(conn: Connection, org_id: uuid.UUID, now: datetime) -> SetupChecklist:
    """What is left before the clinic is ready: details, team, doctors, and WhatsApp."""
    clinic = conn.execute(select(org.c.name, org.c.settings).where(org.c.id == org_id)).one()
    settings = clinic.settings or {}
    members = team(conn, org_id, now).members
    doctors = conn.execute(
        select(host.c.id, user_account.c.setup_completed_at)
        .outerjoin(user_account, user_account.c.id == host.c.user_id)
        .where(host.c.org_id == org_id, host.c.active)
    ).all()
    with_hours = set(
        conn.execute(
            select(availability_rule.c.host_id).where(availability_rule.c.org_id == org_id)
        ).scalars()
    )
    connected = set(
        conn.execute(
            select(calendar_connection.c.host_id).where(
                calendar_connection.c.org_id == org_id, calendar_connection.c.status == "healthy"
            )
        ).scalars()
    )
    ready = sum(
        1
        for d in doctors
        if d.setup_completed_at is not None or (d.id in with_hours and d.id in connected)
    )
    numbers = conn.execute(
        select(func.count()).select_from(whatsapp_number).where(whatsapp_number.c.org_id == org_id)
    ).scalar_one()
    return SetupChecklist(
        # The assistant's copy from the clinic: consent, emergency, directions, playbook.
        clinic_details_done=bool(clinic.name) and not clinic_copy.missing(settings),
        team_signed_in=sum(1 for m in members if m.user_id is not None),
        team_total=len(members),
        doctors_ready=ready,
        doctors_total=len(doctors),
        whatsapp=(
            WhatsAppSummary(
                number_display=None,
                state="connected",
                label="Your WhatsApp number is connected. Patients can book on it.",
            )
            if numbers
            else WhatsAppSummary(
                number_display=None,
                state="not_started",
                label=NOT_STARTED,
            )
        ),
    )
