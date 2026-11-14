"""Reads for MedCareCrew admins: every clinic, and the people in each. Writes are commands.

These reads span every org, so they run only for a caller the route has checked is an admin.
"""

import uuid
from datetime import datetime

from sqlalchemy import Connection, select

from packages.contracts.reads_admin import ClinicList, ClinicSummary
from packages.core.team_reads import people_by_org
from packages.db.schema import org


def clinics(conn: Connection, *, exclude_org_id: uuid.UUID, now: datetime) -> ClinicList:
    """Every clinic but MedCareCrew's own, newest first, with its people and open invites."""
    orgs = conn.execute(
        select(org.c.id, org.c.name, org.c.timezone, org.c.settings, org.c.created_at)
        .where(org.c.id != exclude_org_id)
        .order_by(org.c.created_at.desc())
    ).all()
    people = people_by_org(conn, now, lambda column: column != exclude_org_id)
    return ClinicList(
        clinics=[
            ClinicSummary(
                org_id=o.id,
                name=o.name,
                city=(o.settings or {}).get("city") or None,
                timezone=o.timezone,
                created_at=o.created_at,
                people=people.get(o.id, []),
            )
            for o in orgs
        ]
    )
