"""Reads for MedCareCrew admins: every clinic, and the people in each. Writes are commands.

These reads span every org, so they run only for a caller the route has checked is an admin.
"""

import uuid
from collections import defaultdict
from datetime import datetime

from sqlalchemy import Connection, select

from packages.contracts.reads_admin import ClinicList, ClinicSummary
from packages.contracts.reads_team import TeamMember
from packages.db.schema import host, invite, org, user_account


def clinics(conn: Connection, *, exclude_org_id: uuid.UUID, now: datetime) -> ClinicList:
    """Every clinic but MedCareCrew's own, newest first, with its people and open invites."""
    orgs = conn.execute(
        select(org.c.id, org.c.name, org.c.timezone, org.c.settings, org.c.created_at)
        .where(org.c.id != exclude_org_id)
        .order_by(org.c.created_at.desc())
    ).all()
    doctors = set(
        conn.execute(select(host.c.user_id).where(host.c.active, host.c.user_id.is_not(None)))
        .scalars()
        .all()
    )
    people: dict[uuid.UUID, list[TeamMember]] = defaultdict(list)
    for u in conn.execute(
        select(user_account)
        .where(user_account.c.org_id != exclude_org_id, user_account.c.active)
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
        .where(invite.c.org_id != exclude_org_id, invite.c.accepted_at.is_(None))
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
    return ClinicList(
        clinics=[
            ClinicSummary(
                org_id=o.id,
                name=o.name,
                city=(o.settings or {}).get("city") or None,
                timezone=o.timezone,
                created_at=o.created_at,
                people=people[o.id],
            )
            for o in orgs
        ]
    )
