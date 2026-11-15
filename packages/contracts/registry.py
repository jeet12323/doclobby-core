"""The one list of commands: name, input, output, and who may run it.

Every write in Doclobby goes through a name in this table (rule 2). The models live beside it,
grouped by what they are for: `commands.py` (booking, clients, messaging, access),
`setup.py`, `calendar.py`, `auth.py` and `staff.py`.

Who may run a command is checked here, but *whose* row it is cannot be: a doctor (`host`) may
only act on their own column, and a desk item belongs to one clinic. Handlers still check
that, as the booking handlers already do.
"""

from dataclasses import dataclass

from packages.contracts.auth import (
    InviteAccept,
    InviteAcceptResult,
    InviteCreate,
    InviteResend,
    InviteResult,
)
from packages.contracts.calendar import (
    AvailabilityExceptionAdd,
    AvailabilityExceptionRemove,
    AvailabilityExceptionResult,
    AvailabilitySeriesDelete,
    AvailabilitySeriesResult,
    AvailabilitySeriesSave,
    CalendarConnectComplete,
    CalendarConnectResult,
    CalendarDisconnect,
    CalendarDisconnectResult,
    CalendarRecordSync,
    CalendarRecordSyncResult,
    CalendarSyncBusy,
)
from packages.contracts.commands import (
    ActorType,
    AgentInstanceResult,
    ApiKeyCreate,
    ApiKeyCreateResult,
    ApiKeyResult,
    ApiKeyRevoke,
    BookingApprove,
    BookingCancel,
    BookingConfirm,
    BookingCreate,
    BookingDecline,
    BookingReschedule,
    BookingResult,
    ClientRegister,
    ClientRegisterResult,
    ContactOptIn,
    ContactOptOut,
    ContactResult,
    ConversationAdvance,
    ConversationAdvanceResult,
    CountResult,
    HandoffCreate,
    ItemCreate,
    ItemResolve,
    ItemResult,
    MessageReceive,
    MessageReceiveResult,
    Model,
    ReminderResult,
    ReminderSend,
    SlotExpireHolds,
    SlotHold,
    SlotHoldResult,
    SlotRelease,
    TemplateResult,
    TemplateSetStatus,
    WhatsAppConnectComplete,
)
from packages.contracts.partner import (
    PartnerGoLive,
    PartnerGoLiveResult,
    PartnerSetupRecord,
    PartnerSetupResult,
)
from packages.contracts.setup import (
    AppointmentTypeResult,
    AppointmentTypeUpsert,
    AvailabilitySave,
    AvailabilitySaveResult,
    ClinicOnboard,
    ClinicOnboardResult,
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
    SetupComplete,
    SetupCompleteResult,
    UserCreate,
    UserCreateResult,
)
from packages.contracts.staff import (
    BookingStep,
    ContactUpsert,
    ConversationHandBack,
    ConversationResult,
    ItemClaim,
    ItemUnclaim,
    MessageResult,
    MessageSend,
    MessageSendTemplate,
)


@dataclass(frozen=True)
class CommandContract:
    input: type[Model]
    output: type[Model]
    allowed: frozenset[ActorType]
    summary: str
    # The output holds a secret shown once: never store it in command_log for replay.
    returns_secret: bool = False


def _c(
    i: type[Model],
    o: type[Model],
    allowed: set[ActorType],
    summary: str,
    *,
    returns_secret: bool = False,
) -> CommandContract:
    return CommandContract(i, o, frozenset(allowed), summary, returns_secret)


# A MedCareCrew admin (migration 0009) may do whatever an owner may, in the org they signed in
# to. That org is always MedCareCrew's own, never a clinic's: the bus takes the org from the
# session, so this widens what an admin may run, not where. A clinic is reached only through
# `clinic.onboard` (make it and invite its people) and `clinic.reinvite` (one more invite).
OWNER: set[ActorType] = {"owner", "admin"}
STAFF: set[ActorType] = OWNER | {"desk"}
# A doctor acts on their own column: their hours, their visit types, their own setup.
# Only commands whose handler is still to be written carry this today. Widening a command
# that already has a handler, such as slot.hold or booking.create, waits for J8, where the
# handler learns to check that the host row belongs to the signed-in doctor. Until then a
# doctor booking into their own column would also be able to book into anyone else's.
WITH_HOST: set[ActorType] = STAFF | {"host"}

COMMANDS: dict[str, CommandContract] = {
    # Booking (milestone 1)
    "slot.hold": _c(SlotHold, SlotHoldResult, STAFF | {"agent"}, "Hold a slot for 10 minutes"),
    "slot.release": _c(SlotRelease, BookingResult, STAFF | {"agent", "system"}, "Release a hold"),
    "slot.expire_holds": _c(SlotExpireHolds, CountResult, {"system"}, "Expire stale holds"),
    "booking.create": _c(BookingCreate, BookingResult, STAFF | {"agent"}, "Book a held slot"),
    # `system`: the assistant's guards, acting for the conversation's verified contact
    # (decision 0013), e.g. a reminder's Confirm tap.
    "booking.confirm": _c(
        BookingConfirm, BookingResult, STAFF | {"agent", "system"}, "Patient confirms"
    ),
    "booking.cancel": _c(
        BookingCancel, BookingResult, STAFF | {"host", "agent", "system"}, "Cancel a booking"
    ),
    "booking.approve": _c(BookingApprove, BookingResult, WITH_HOST, "Say yes to a request"),
    "booking.decline": _c(BookingDecline, BookingResult, WITH_HOST, "Say no to a request"),
    "booking.reschedule": _c(
        BookingReschedule, BookingResult, STAFF | {"agent"}, "Move a booking to a held slot"
    ),
    # The visit as it happens at the desk (J5)
    "booking.check_in": _c(BookingStep, BookingResult, STAFF, "The patient has arrived"),
    "booking.start": _c(BookingStep, BookingResult, WITH_HOST, "The patient is with the doctor"),
    "booking.complete": _c(BookingStep, BookingResult, WITH_HOST, "The visit is done"),
    "booking.mark_no_show": _c(BookingStep, BookingResult, STAFF, "The patient did not come"),
    # Clients and contacts
    "client.register": _c(
        ClientRegister, ClientRegisterResult, STAFF | {"agent"}, "Register a patient with consent"
    ),
    "contact.upsert": _c(ContactUpsert, ContactResult, STAFF, "Find or add a caller by phone"),
    # `system`: the STOP and START guards (decision 0013).
    "contact.opt_out": _c(
        ContactOptOut, ContactResult, STAFF | {"agent", "system"}, "Stop automation"
    ),
    "contact.opt_in": _c(
        ContactOptIn, ContactResult, STAFF | {"agent", "system"}, "Resume automation"
    ),
    # Messaging
    "message.receive": _c(MessageReceive, MessageReceiveResult, {"system"}, "Record inbound"),
    "conversation.advance": _c(
        ConversationAdvance,
        ConversationAdvanceResult,
        {"agent", "system"},
        "Set flow state and queue replies",
    ),
    "handoff.create": _c(HandoffCreate, ItemResult, {"agent", "system"}, "Hand off to the desk"),
    "reminder.send": _c(ReminderSend, ReminderResult, {"system"}, "Send a due visit reminder"),
    # Desk chat (J6): staff only, never an assistant tool
    "message.send": _c(MessageSend, MessageResult, STAFF, "Desk writes to the patient"),
    "message.send_template": _c(
        MessageSendTemplate, MessageResult, STAFF, "Send the approved message after 24 hours"
    ),
    "conversation.hand_back": _c(
        ConversationHandBack, ConversationResult, STAFF, "Let the assistant answer again"
    ),
    # Desk items
    "item.create": _c(ItemCreate, ItemResult, STAFF | {"system", "admin"}, "Create a desk item"),
    "item.claim": _c(ItemClaim, ItemResult, STAFF, "Take a desk item"),
    "item.unclaim": _c(ItemUnclaim, ItemResult, STAFF, "Put a desk item back"),
    "item.resolve": _c(ItemResolve, ItemResult, STAFF, "Close a desk item"),
    # Setting the clinic up
    "clinic.onboard": _c(
        ClinicOnboard,
        ClinicOnboardResult,
        {"admin"},
        "MedCareCrew starts a clinic and invites its people",
        returns_secret=True,
    ),
    "clinic.reinvite": _c(
        ClinicReinvite,
        ClinicReinviteResult,
        {"admin"},
        "MedCareCrew invites one more person into a clinic, or sends an invite again",
        returns_secret=True,
    ),
    # A clinic's WhatsApp through WATI (decision 0012). Both run in the clinic they name.
    "partner_setup.record": _c(
        PartnerSetupRecord,
        PartnerSetupResult,
        {"admin"},
        "MedCareCrew records a WhatsApp setup step done in WATI",
    ),
    "partner_setup.go_live": _c(
        PartnerGoLive,
        PartnerGoLiveResult,
        {"admin"},
        "MedCareCrew makes a clinic's WhatsApp agent answer its number",
        returns_secret=True,  # the webhook path is the webhook's credential
    ),
    # Scripts and the demo seed only. An admin uses clinic.onboard, which invites by email
    # instead of handing back the owner's API token.
    "org.create": _c(
        OrgCreate,
        OrgCreateResult,
        {"system"},
        "Create an org and its owner",
        returns_secret=True,
    ),
    "org.update_profile": _c(OrgUpdateProfile, OrgResult, OWNER | {"system", "admin"}, "Edit org"),
    "user.create": _c(
        UserCreate,
        UserCreateResult,
        OWNER | {"system", "admin"},
        "Add a staff user",
        returns_secret=True,
    ),
    "invite.create": _c(
        InviteCreate,
        InviteResult,
        OWNER | {"system", "admin"},
        "Invite a colleague",
        returns_secret=True,
    ),
    "invite.resend": _c(
        InviteResend,
        InviteResult,
        OWNER | {"system", "admin"},
        "Send the invite again",
        returns_secret=True,
    ),
    "invite.accept": _c(
        InviteAccept, InviteAcceptResult, {"system", "admin"}, "Turn an accepted invite into a user"
    ),
    "setup.complete": _c(SetupComplete, SetupCompleteResult, WITH_HOST, "My setup is done"),
    "api_key.create": _c(
        ApiKeyCreate,
        ApiKeyCreateResult,
        OWNER | {"system", "admin"},
        "Create the org's API key for third-party platforms, replacing any active one",
        returns_secret=True,
    ),
    "api_key.revoke": _c(
        ApiKeyRevoke, ApiKeyResult, OWNER | {"system", "admin"}, "Revoke an API key"
    ),
    "host.upsert": _c(HostUpsert, HostResult, OWNER | {"system", "admin"}, "Add or edit a doctor"),
    "host.offer_types": _c(
        HostOfferTypes, HostOfferTypesResult, WITH_HOST, "Which visit types a doctor offers"
    ),
    "appointment_type.upsert": _c(
        AppointmentTypeUpsert,
        AppointmentTypeResult,
        WITH_HOST | {"system", "admin"},
        "Add or edit a type",
    ),
    "availability.save": _c(
        AvailabilitySave,
        AvailabilitySaveResult,
        WITH_HOST | {"system", "admin"},
        "Replace weekly hours",
    ),
    "whatsapp.connect_complete": _c(
        WhatsAppConnectComplete, AgentInstanceResult, OWNER | {"system", "admin"}, "Link a number"
    ),
    "template.set_status": _c(
        TemplateSetStatus,
        TemplateResult,
        OWNER | {"system", "admin"},
        "Record Meta template status",
    ),
    # The doctor's calendar (J8)
    "availability.series_save": _c(
        AvailabilitySeriesSave, AvailabilitySeriesResult, WITH_HOST, "Save repeating hours"
    ),
    "availability.series_delete": _c(
        AvailabilitySeriesDelete, AvailabilitySeriesResult, WITH_HOST, "Drop repeating hours"
    ),
    "availability.exception_add": _c(
        AvailabilityExceptionAdd, AvailabilityExceptionResult, WITH_HOST, "Open or close time"
    ),
    "availability.exception_remove": _c(
        AvailabilityExceptionRemove,
        AvailabilityExceptionResult,
        WITH_HOST,
        "Undo one-off time",
    ),
    # Google Calendar
    "calendar.disconnect": _c(
        CalendarDisconnect, CalendarDisconnectResult, WITH_HOST, "Stop Google sync"
    ),
    "calendar.connect_complete": _c(
        CalendarConnectComplete,
        CalendarConnectResult,
        {"system", "admin"},
        "Store a host's connection",
    ),
    "calendar.sync_busy": _c(
        CalendarSyncBusy, CountResult, {"system", "admin"}, "Replace busy times"
    ),
    "calendar.record_sync": _c(
        CalendarRecordSync, CalendarRecordSyncResult, {"system", "admin"}, "Record a Google write"
    ),
}
