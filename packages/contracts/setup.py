"""Setting a clinic up: the org, its people, its doctors, visit types and weekly hours.

Moved out of `commands.py` so each contract file stays small; the registry still lives there.
Task J3 adds the two commands the setup screens need: which visit types a doctor offers, and
marking a person's setup finished.
"""

from datetime import date, time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import Field, model_validator

from packages.contracts.auth import EMAIL, InviteResult
from packages.contracts.commands import Model, StaffRole

MAX_ONBOARD_PEOPLE = 20


class ClinicPerson(Model):
    """Someone MedCareCrew invites into a clinic. A doctor (`host`) always sees patients."""

    name: str = Field(min_length=1, max_length=80)
    email: str = EMAIL
    role: StaffRole
    sees_patients: bool = False


class ClinicOnboard(Model):
    """A MedCareCrew admin starts a clinic and invites its people, in one transaction.

    Exactly one person is the owner. Everyone gets an emailed invite bound to their address.
    The admin never becomes a member of the clinic, so they never see its patients.
    """

    name: str = Field(min_length=2, max_length=120)
    city: str = Field(default="", max_length=80)  # kept in org.settings["city"]
    timezone: str = "Asia/Kolkata"
    locale: str = "en"
    settings: dict[str, Any] = Field(default_factory=dict)
    people: list[ClinicPerson] = Field(min_length=1, max_length=MAX_ONBOARD_PEOPLE)

    @model_validator(mode="after")
    def _one_owner_and_no_repeats(self) -> "ClinicOnboard":
        if sum(p.role == "owner" for p in self.people) != 1:
            raise ValueError("Exactly one person must be the clinic owner")
        emails = [p.email.strip().lower() for p in self.people]
        if len(set(emails)) != len(emails):
            raise ValueError("Each person needs their own email address")
        return self


class ClinicOnboardResult(Model):
    """The new clinic and its invites. The tokens are emailed and left out of the reply."""

    org_id: UUID
    invites: list[InviteResult]
    invites_sent: int


class ClinicReinvite(Model):
    """A MedCareCrew admin invites one more person into a clinic, or sends an invite again.

    An address with an open invite gets a fresh link (the old one stops working); an address
    that has already signed in there is refused. The clinic is named here, not taken from the
    admin's session: this and `clinic.onboard` are the only ways an admin reaches a clinic.
    """

    org_id: UUID
    person: ClinicPerson


class ClinicReinviteResult(InviteResult):
    org_id: UUID


class OrgCreate(Model):
    name: str = Field(min_length=2, max_length=120)
    timezone: str = "Asia/Kolkata"
    locale: str = "en"
    settings: dict[str, Any] = Field(default_factory=dict)
    owner_display_name: str = Field(min_length=1, max_length=80)
    owner_email: str | None = Field(default=None, max_length=254)  # J2: invited, not tokened


class OrgCreateResult(Model):
    org_id: UUID
    owner_user_id: UUID
    owner_api_token: str  # shown once; only its hash is stored


class OrgUpdateProfile(Model):
    name: str | None = Field(default=None, min_length=2, max_length=120)
    timezone: str | None = None
    locale: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)  # merged into org.settings


class OrgResult(Model):
    org_id: UUID


class UserCreate(Model):
    display_name: str = Field(min_length=1, max_length=80)
    role: StaffRole
    email: str | None = Field(default=None, max_length=254)


class UserCreateResult(Model):
    user_id: UUID
    api_token: str  # shown once


class HostUpsert(Model):
    host_id: UUID | None = None
    display_name: str = Field(min_length=1, max_length=80)
    user_id: UUID | None = None
    active: bool = True


class HostResult(Model):
    host_id: UUID


class ServiceInput(Model):
    """A service under a visit type (decision 0011). A null id adds one."""

    service_id: UUID | None = None
    name: str = Field(min_length=1, max_length=60)
    fee_amount: Decimal | None = Field(default=None, ge=0)
    sort_order: int = 0
    active: bool = True


class AppointmentTypeUpsert(Model):
    appointment_type_id: UUID | None = None
    name: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=200)
    duration_min: int = Field(ge=5, le=480)
    buffer_min: int = Field(default=0, ge=0, le=120)
    fee_amount: Decimal | None = None
    sort_order: int = 0
    google_color_id: str | None = Field(default=None, pattern=r"^([1-9]|1[01])$")
    active: bool = True
    # The type's whole list of services: one left out is switched off. Empty means the type
    # is booked as it is, at its own fee. None leaves the saved services as they are.
    services: list[ServiceInput] | None = Field(default=None, max_length=30)

    @model_validator(mode="after")
    def _distinct_services(self) -> "AppointmentTypeUpsert":
        names = [s.name.strip().lower() for s in self.services or [] if s.active]
        if len(names) != len(set(names)):
            raise ValueError("Each service under a visit type needs its own name")
        ids = [s.service_id for s in self.services or [] if s.service_id is not None]
        if len(ids) != len(set(ids)):
            raise ValueError("A service is listed twice")
        return self


class AppointmentTypeResult(Model):
    appointment_type_id: UUID


class HostOfferTypes(Model):
    """Which visit types this doctor offers (screen 16's "I offer"). Replaces the whole set."""

    host_id: UUID
    appointment_type_ids: list[UUID]


class HostOfferTypesResult(Model):
    host_id: UUID
    appointment_type_ids: list[UUID]


class AvailabilityRuleIn(Model):
    weekday: int = Field(ge=0, le=6, description="0 = Monday")
    start_time: time
    end_time: time
    appointment_type_ids: list[UUID] = Field(default_factory=list, description="Empty = all types")
    valid_from: date | None = None
    valid_to: date | None = None
    # J9: a booking in these hours waits for the doctor or the desk (status `requested`).
    needs_approval: bool = False


class AvailabilitySave(Model):
    host_id: UUID
    rules: list[AvailabilityRuleIn]


class AvailabilitySaveResult(Model):
    host_id: UUID
    rule_count: int


class SetupComplete(Model):
    """The person says their part of setup is done (screens 18 and 19)."""

    step: Literal["doctor", "desk"]


class SetupCompleteResult(Model):
    user_id: UUID
    done: bool
