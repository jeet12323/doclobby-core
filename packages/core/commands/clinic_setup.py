"""Setting a clinic up (task J3): the clinic, its people, its doctors, types and hours.

These commands were in `packages/contracts` from the start with nothing behind them, so the
pilot clinic was seeded by hand. The setup screens need them for real, and so does every
clinic after the first.

Two things hold throughout:
- A clinic only ever touches its own rows. Every statement carries `org_id`, and anything
  named in an input (a user, a doctor, a visit type) is checked to be this clinic's before it
  is used, so a guessed id from another clinic is `NOT_FOUND`, never a silent cross-write.
- A doctor may work on their own column, and on nobody else's. `availability.save` takes a
  `host_id`, so when the caller is a `host` the handler checks that the host row belongs to
  that user. Without it, letting doctors in at all would let any doctor rewrite any other
  doctor's hours (J8 widens the booking commands the same way, with the same check). Adding
  or renaming a doctor stays with the owner, as the contract says.

Tokens: `org.create` and `user.create` return an API token once and store only its hash, as
`api_key.create` does. The command log never keeps the response for either (`returns_secret`),
so a replayed idempotency key cannot hand the token out a second time.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, delete, func, insert, select, update

from packages.contracts.auth import InviteCreate, InviteResult
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.contracts.setup import (
    AppointmentTypeResult,
    AppointmentTypeUpsert,
    AvailabilitySave,
    AvailabilitySaveResult,
    ClinicOnboard,
    ClinicOnboardResult,
    ClinicPerson,
    ClinicReinvite,
    ClinicReinviteResult,
    HostOfferTypes,
    HostOfferTypesResult,
    HostResult,
    HostUpsert,
    OrgCreate,
    OrgCreateResult,
    OrgResult,
    OrgUpdateProfile,
    ServiceInput,
    SetupComplete,
    SetupCompleteResult,
    UserCreate,
    UserCreateResult,
)
from packages.core import clinic_copy
from packages.core.api_keys import hash_key, new_key
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.core.commands import booking_effects
from packages.core.commands.invites import invite_create
from packages.db.schema import (
    appointment_service,
    appointment_type,
    availability_rule,
    host,
    host_appointment_type,
    org,
    user_account,
)


def register(bus: CommandBus) -> None:
    bus.register("clinic.onboard", clinic_onboard, creates_org=True)
    bus.register("clinic.reinvite", clinic_reinvite, org_from_input=True)
    bus.register("org.create", org_create, creates_org=True)
    bus.register("org.update_profile", org_update_profile)
    bus.register("user.create", user_create)
    bus.register("host.upsert", host_upsert)
    bus.register("appointment_type.upsert", appointment_type_upsert)
    bus.register("availability.save", availability_save)
    bus.register("host.offer_types", host_offer_types)
    bus.register("setup.complete", setup_complete)


def clinic_onboard(ctx: CommandContext, inp: ClinicOnboard) -> ClinicOnboardResult:
    """A MedCareCrew admin starts a clinic and invites its people, in one transaction.

    The org id comes from the bus (`creates_org`), so the admin's own org is never touched and
    the admin is never added to the clinic. Each invite is the same row `invite.create` makes,
    with `invited_by` naming the admin. If any one fails, there is no clinic and no invite. A
    retried key finds the clinic already there and refuses, as `org.create` does, because the
    reply holds invite tokens and is never kept.
    """
    existing = ctx.conn.execute(select(org.c.id).where(org.c.id == ctx.org_id)).first()
    if existing is not None:
        raise CommandError(ErrorCode.INVALID_STATE, "That clinic already exists")

    settings = {**inp.settings, **({"city": inp.city.strip()} if inp.city.strip() else {})}
    ctx.conn.execute(
        insert(org).values(
            id=ctx.org_id,
            name=inp.name,
            timezone=inp.timezone,
            locale=inp.locale,
            settings=settings,
            created_at=func.now(),
        )
    )
    ctx.emit(
        EventType.ORG_CREATED,
        "org",
        ctx.org_id,
        after={"name": inp.name, "timezone": inp.timezone, "onboarded_by": str(ctx.actor.id)},
    )
    invites = [_invite(ctx, person) for person in inp.people]
    return ClinicOnboardResult(org_id=ctx.org_id, invites=invites, invites_sent=len(invites))


def clinic_reinvite(ctx: CommandContext, inp: ClinicReinvite) -> ClinicReinviteResult:
    """One more invite into a clinic, or the same person's invite again with a fresh link.

    The bus runs this in `inp.org_id` (`org_from_input`), which only an admin may do. It is for
    clinics: MedCareCrew's own team is invited with `invite.create`, like any clinic's.
    """
    if ctx.org_id == ctx.actor.org_id:
        raise CommandError(ErrorCode.INVALID_STATE, "Invite your own team with invite.create")
    found = ctx.conn.execute(select(org.c.id).where(org.c.id == ctx.org_id)).first()
    if found is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such clinic")
    invited = _invite(ctx, inp.person)
    return ClinicReinviteResult(org_id=ctx.org_id, **invited.model_dump())


def _invite(ctx: CommandContext, person: ClinicPerson) -> InviteResult:
    """The same invite `invite.create` makes. A doctor always gets a host row."""
    return invite_create(
        ctx,
        InviteCreate(
            email=person.email,
            display_name=person.name,
            role=person.role,
            sees_patients=person.sees_patients or person.role == "host",
        ),
    )


def org_create(ctx: CommandContext, inp: OrgCreate) -> OrgCreateResult:
    """The clinic and its owner, in one transaction. The org id comes from the bus.

    Running it twice with the same idempotency key replays nothing (the token is a secret),
    so it refuses rather than making a second owner for a clinic that already exists.
    """
    existing = ctx.conn.execute(select(org.c.id).where(org.c.id == ctx.org_id)).first()
    if existing is not None:
        raise CommandError(ErrorCode.INVALID_STATE, "That clinic already exists")

    ctx.conn.execute(
        insert(org).values(
            id=ctx.org_id,
            name=inp.name,
            timezone=inp.timezone,
            locale=inp.locale,
            settings=inp.settings,
            created_at=func.now(),
        )
    )
    owner_id, token = uuid.uuid4(), new_key()
    ctx.conn.execute(
        insert(user_account).values(
            id=owner_id,
            org_id=ctx.org_id,
            display_name=inp.owner_display_name,
            role="owner",
            api_token_hash=hash_key(token),
            active=True,
            created_at=func.now(),
        )
    )
    ctx.emit(
        EventType.ORG_CREATED,
        "org",
        ctx.org_id,
        after={"name": inp.name, "timezone": inp.timezone, "owner_user_id": str(owner_id)},
    )
    return OrgCreateResult(org_id=ctx.org_id, owner_user_id=owner_id, owner_api_token=token)


def org_update_profile(ctx: CommandContext, inp: OrgUpdateProfile) -> OrgResult:
    """Edit the clinic. `settings` is merged key by key, so one screen cannot wipe another's.

    The assistant's copy in `settings` must be finished: a `<<fill in` marker is refused, and
    a changed consent notice gets a new `consent_version` unless the caller gives one.
    """
    row = ctx.conn.execute(
        select(org.c.name, org.c.timezone, org.c.locale, org.c.settings)
        .where(org.c.id == ctx.org_id)
        .with_for_update()
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such clinic")

    changes: dict[str, Any] = {
        field: value
        for field, value in (
            ("name", inp.name),
            ("timezone", inp.timezone),
            ("locale", inp.locale),
        )
        if value is not None
    }
    if inp.settings:
        markers = clinic_copy.unfinished(inp.settings)
        if markers:
            raise CommandError(
                ErrorCode.VALIDATION_ERROR,
                "Still to fill in: " + ", ".join(markers) + ". Replace each <<fill in ...>>.",
            )
        merged = {**(row.settings or {}), **inp.settings}
        notice = inp.settings.get("consent_notice")
        before = row.settings or {}
        if (
            isinstance(notice, str)
            and notice.strip() != str(before.get("consent_notice") or "").strip()
            and inp.settings.get("consent_version") in (None, before.get("consent_version"))
        ):
            # New consent words get a new version, so patients agree to what they read.
            merged["consent_version"] = clinic_copy.consent_version_for(notice, datetime.now(UTC))
        changes["settings"] = merged
    if changes:
        ctx.conn.execute(update(org).where(org.c.id == ctx.org_id).values(**changes))
    ctx.emit(
        EventType.ORG_PROFILE_UPDATED,
        "org",
        ctx.org_id,
        # Settings hold clinic text, never patient data, but keys alone say enough here.
        after={"fields": sorted(changes), "settings_keys": sorted(inp.settings)},
    )
    return OrgResult(org_id=ctx.org_id)


def user_create(ctx: CommandContext, inp: UserCreate) -> UserCreateResult:
    """Add a person at the desk. J2 replaces the token with an invite and a sign-in."""
    user_id, token = uuid.uuid4(), new_key()
    ctx.conn.execute(
        insert(user_account).values(
            id=user_id,
            org_id=ctx.org_id,
            display_name=inp.display_name,
            role=inp.role,
            api_token_hash=hash_key(token),
            active=True,
            created_at=func.now(),
        )
    )
    ctx.emit(
        EventType.USER_CREATED,
        "user_account",
        user_id,
        after={"role": inp.role},  # never the name: rule 13
    )
    return UserCreateResult(user_id=user_id, api_token=token)


def host_upsert(ctx: CommandContext, inp: HostUpsert) -> HostResult:
    """Add or edit a doctor. The clinic owner does this; a doctor edits their hours, not this."""
    if inp.user_id is not None:
        _own_row(ctx.conn, user_account, ctx.org_id, inp.user_id, "No such person")
    if inp.host_id is None:
        host_id = uuid.uuid4()
        ctx.conn.execute(
            insert(host).values(
                id=host_id,
                org_id=ctx.org_id,
                user_id=inp.user_id,
                display_name=inp.display_name,
                active=inp.active,
                created_at=func.now(),
            )
        )
        created = True
    else:
        host_id = inp.host_id
        _own_row(ctx.conn, host, ctx.org_id, host_id, "No such doctor")
        ctx.conn.execute(
            update(host)
            .where(host.c.org_id == ctx.org_id, host.c.id == host_id)
            .values(display_name=inp.display_name, active=inp.active, user_id=inp.user_id)
        )
        created = False
    ctx.emit(
        EventType.HOST_UPSERTED,
        "host",
        host_id,
        after={"created": created, "active": inp.active},
    )
    return HostResult(host_id=host_id)


def appointment_type_upsert(
    ctx: CommandContext, inp: AppointmentTypeUpsert
) -> AppointmentTypeResult:
    """A visit type and what it costs. The fee is a decimal: money never becomes a float."""
    values: dict[str, Any] = {
        "name": inp.name,
        "description": inp.description,
        "duration_min": inp.duration_min,
        "buffer_min": inp.buffer_min,
        "fee_amount": inp.fee_amount,
        "sort_order": inp.sort_order,
        "google_color_id": inp.google_color_id,
        "active": inp.active,
    }
    if inp.appointment_type_id is None:
        type_id = uuid.uuid4()
        ctx.conn.execute(
            insert(appointment_type).values(
                id=type_id,
                org_id=ctx.org_id,
                currency="INR",
                approval_required=False,
                created_at=func.now(),
                **values,
            )
        )
        created = True
    else:
        type_id = inp.appointment_type_id
        _own_row(ctx.conn, appointment_type, ctx.org_id, type_id, "No such visit type")
        ctx.conn.execute(
            update(appointment_type)
            .where(appointment_type.c.org_id == ctx.org_id, appointment_type.c.id == type_id)
            .values(**values)
        )
        created = False
    after: dict[str, Any] = {
        "created": created,
        "duration_min": inp.duration_min,
        "active": inp.active,
    }
    if inp.services is not None:
        after["service_ids"] = _save_services(ctx, type_id, inp.services)
    ctx.emit(EventType.APPOINTMENT_TYPE_UPSERTED, "appointment_type", type_id, after=after)
    return AppointmentTypeResult(appointment_type_id=type_id)


def _save_services(
    ctx: CommandContext, type_id: uuid.UUID, services: list[ServiceInput]
) -> list[uuid.UUID]:
    """Make the type's services exactly `services` (decision 0011). Returns the active ids.

    The type row is locked first, so two saves of one type queue instead of mixing. Every
    service is switched off, then each listed one is written back: final names are distinct
    (the contract checks), so swapping two names never trips the unique index halfway.
    """
    ctx.conn.execute(
        select(appointment_type.c.id)
        .where(appointment_type.c.org_id == ctx.org_id, appointment_type.c.id == type_id)
        .with_for_update()
    )
    mine = appointment_service.c.org_id == ctx.org_id
    of_type = appointment_service.c.appointment_type_id == type_id
    saved = set(ctx.conn.execute(select(appointment_service.c.id).where(mine, of_type)).scalars())
    if any(s.service_id is not None and s.service_id not in saved for s in services):
        raise CommandError(ErrorCode.NOT_FOUND, "No such service")
    ctx.conn.execute(update(appointment_service).where(mine, of_type).values(active=False))
    active: list[uuid.UUID] = []
    for s in services:
        values = {
            "name": s.name.strip(),
            "fee_amount": s.fee_amount,
            "sort_order": s.sort_order,
            "active": s.active,
        }
        if s.service_id is None:
            if not s.active:
                continue  # a new row removed before it was saved
            service_id = uuid.uuid4()
            ctx.conn.execute(
                insert(appointment_service).values(
                    id=service_id,
                    org_id=ctx.org_id,
                    appointment_type_id=type_id,
                    created_at=func.now(),
                    **values,
                )
            )
        else:
            service_id = s.service_id
            ctx.conn.execute(
                update(appointment_service)
                .where(mine, appointment_service.c.id == service_id)
                .values(**values)
            )
        if s.active:
            active.append(service_id)
    return active


def availability_save(ctx: CommandContext, inp: AvailabilitySave) -> AvailabilitySaveResult:
    """Replace one doctor's weekly hours.

    The whole week is replaced in this transaction: the screen sends the week it is showing,
    so a rule it deleted is gone, and nothing is left half-saved. Visits already booked stay
    where they are; hours decide what may be booked next, not what was.
    """
    _host_of_caller(ctx, inp.host_id)
    for rule in inp.rules:
        if rule.start_time >= rule.end_time:
            raise CommandError(ErrorCode.VALIDATION_ERROR, "Hours must start before they end")
        dates = (rule.valid_from, rule.valid_to)
        if all(d is not None for d in dates) and rule.valid_to < rule.valid_from:  # type: ignore[operator]
            raise CommandError(ErrorCode.VALIDATION_ERROR, "Dates must start before they end")
        for type_id in rule.appointment_type_ids:
            _own_row(ctx.conn, appointment_type, ctx.org_id, type_id, "No such visit type")

    ctx.conn.execute(
        delete(availability_rule).where(
            availability_rule.c.org_id == ctx.org_id,
            availability_rule.c.host_id == inp.host_id,
        )
    )
    now = datetime.now(UTC)
    if inp.rules:
        ctx.conn.execute(
            insert(availability_rule),
            [
                {
                    "id": uuid.uuid4(),
                    "org_id": ctx.org_id,
                    "host_id": inp.host_id,
                    "weekday": rule.weekday,
                    "start_time": rule.start_time,
                    "end_time": rule.end_time,
                    "appointment_type_ids": list(rule.appointment_type_ids),
                    "needs_approval": rule.needs_approval,
                    "valid_from": rule.valid_from,
                    "valid_to": rule.valid_to,
                    "created_at": now,
                }
                for rule in inp.rules
            ],
        )
    event_id = ctx.emit(
        EventType.AVAILABILITY_SAVED,
        "host",
        inp.host_id,
        after={"rule_count": len(inp.rules)},
    )
    booking_effects.sync_hours(ctx, inp.host_id, event_id)  # green open hours in Google
    return AvailabilitySaveResult(host_id=inp.host_id, rule_count=len(inp.rules))


def host_offer_types(ctx: CommandContext, inp: HostOfferTypes) -> HostOfferTypesResult:
    """Which visit types this doctor offers ("I offer"). Replaces the whole set.

    The doctor row is locked so two saves queue. An empty set is kept as no rows, which 0006
    reads as "every type", so a doctor cannot switch themselves off by unticking all.
    """
    _host_of_caller(ctx, inp.host_id)
    ctx.conn.execute(
        select(host.c.id)
        .where(host.c.org_id == ctx.org_id, host.c.id == inp.host_id)
        .with_for_update()
    )
    type_ids = list(dict.fromkeys(inp.appointment_type_ids))
    for type_id in type_ids:
        _own_row(ctx.conn, appointment_type, ctx.org_id, type_id, "No such visit type")
    ctx.conn.execute(
        delete(host_appointment_type).where(
            host_appointment_type.c.org_id == ctx.org_id,
            host_appointment_type.c.host_id == inp.host_id,
        )
    )
    if type_ids:
        ctx.conn.execute(
            insert(host_appointment_type),
            [
                {"org_id": ctx.org_id, "host_id": inp.host_id, "appointment_type_id": t}
                for t in type_ids
            ],
        )
    ctx.emit(
        EventType.HOST_TYPES_OFFERED,
        "host",
        inp.host_id,
        after={"appointment_type_ids": [str(t) for t in type_ids]},
    )
    return HostOfferTypesResult(host_id=inp.host_id, appointment_type_ids=type_ids)


def setup_complete(ctx: CommandContext, inp: SetupComplete) -> SetupCompleteResult:
    """The caller pressed Finish (screens 18 and 19). The first time counts; later ones keep it.

    Only a doctor finishes the doctor's setup. The person's row is locked, so two presses
    record one time and one event.
    """
    if ctx.actor.id is None:
        raise CommandError(ErrorCode.FORBIDDEN, "Sign in to finish setup")
    person = ctx.conn.execute(
        select(user_account.c.setup_completed_at)
        .where(user_account.c.org_id == ctx.org_id, user_account.c.id == ctx.actor.id)
        .with_for_update()
    ).first()
    if person is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such person")
    if inp.step == "doctor":
        doctor = ctx.conn.execute(
            select(host.c.id).where(
                host.c.org_id == ctx.org_id, host.c.user_id == ctx.actor.id, host.c.active
            )
        ).first()
        if doctor is None:
            raise CommandError(ErrorCode.INVALID_STATE, "Only a doctor finishes doctor setup")
    if person.setup_completed_at is None:
        ctx.conn.execute(
            update(user_account)
            .where(user_account.c.org_id == ctx.org_id, user_account.c.id == ctx.actor.id)
            .values(setup_completed_at=func.now())
        )
        ctx.emit(EventType.SETUP_COMPLETED, "user", ctx.actor.id, after={"step": inp.step})
    return SetupCompleteResult(user_id=ctx.actor.id, done=True)


def _own_row(
    conn: Connection, table: Any, org_id: uuid.UUID, row_id: uuid.UUID, missing: str
) -> None:
    """The row must be this clinic's. Another clinic's id reads as missing, and says no more."""
    found = conn.execute(
        select(table.c.id).where(table.c.org_id == org_id, table.c.id == row_id)
    ).first()
    if found is None:
        raise CommandError(ErrorCode.NOT_FOUND, missing)


def _host_of_caller(ctx: CommandContext, host_id: uuid.UUID) -> None:
    """The doctor exists here, and a doctor caller is that doctor."""
    row = ctx.conn.execute(
        select(host.c.user_id).where(host.c.org_id == ctx.org_id, host.c.id == host_id)
    ).first()
    if row is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such doctor")
    if ctx.actor.type == "host" and row.user_id != ctx.actor.id:
        raise CommandError(ErrorCode.FORBIDDEN, "A doctor may only change their own column")
