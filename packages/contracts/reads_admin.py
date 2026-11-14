"""MedCareCrew's own screens: every clinic it has started, and who is in each.

Endpoint:
    GET /v1/admin/clinics   -> ClinicList   (admins only)

The admin screen lists clinics from here, so a reload shows what was already made, and a
clinic's people can be invited again with `clinic.reinvite` instead of filling in a new form
(which would start a second clinic). A person is someone who has signed in *or* an invite not
accepted yet, as on the owner's team list.
"""

from datetime import datetime
from uuid import UUID

from packages.contracts.commands import Model
from packages.contracts.reads_team import TeamMember


class ClinicSummary(Model):
    org_id: UUID
    name: str
    city: str | None
    timezone: str
    created_at: datetime
    people: list[TeamMember]


class ClinicList(Model):
    clinics: list[ClinicSummary]  # newest first; MedCareCrew's own org is not listed
