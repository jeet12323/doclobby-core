"""Event types and outbox destinations.

Events are append-only and carry IDs and changed fields only: never message text,
names, phone numbers, or clinical notes.
"""

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict

from packages.contracts.messages import OutboundMessage


class EventType:
    SLOT_HELD = "slot.held"
    SLOT_RELEASED = "slot.released"
    SLOT_EXPIRED = "slot.expired"
    BOOKING_CREATED = "booking.created"
    BOOKING_CONFIRMED = "booking.confirmed"
    BOOKING_CANCELLED = "booking.cancelled"
    BOOKING_RESCHEDULED = "booking.rescheduled"
    # The visit as it happens at the desk (J5)
    BOOKING_CHECKED_IN = "booking.checked_in"
    BOOKING_STARTED = "booking.started"
    BOOKING_COMPLETED = "booking.completed"
    BOOKING_NO_SHOW = "booking.no_show"
    CLIENT_REGISTERED = "client.registered"
    MESSAGE_RECEIVED = "message.received"
    CONVERSATION_ADVANCED = "conversation.advanced"
    CONTACT_OPTED_OUT = "contact.opted_out"
    CONTACT_OPTED_IN = "contact.opted_in"
    HANDOFF_CREATED = "handoff.created"
    ITEM_CREATED = "item.created"
    ITEM_RESOLVED = "item.resolved"
    ITEM_CLAIMED = "item.claimed"
    ITEM_UNCLAIMED = "item.unclaimed"
    CONTACT_UPSERTED = "contact.upserted"
    # The desk's own chat (J6)
    MESSAGE_SENT = "message.sent"
    CONVERSATION_HANDED_BACK = "conversation.handed_back"
    ORG_CREATED = "org.created"
    ORG_PROFILE_UPDATED = "org.profile_updated"
    USER_CREATED = "user.created"
    # Signing in (J2). An invite's token and address never reach an event.
    INVITE_SENT = "invite.sent"
    INVITE_ACCEPTED = "invite.accepted"
    SESSION_STARTED = "session.started"
    SESSION_ENDED = "session.ended"
    HOST_UPSERTED = "host.upserted"
    APPOINTMENT_TYPE_UPSERTED = "appointment_type.upserted"
    AVAILABILITY_SAVED = "availability.saved"
    HOST_TYPES_OFFERED = "host.types_offered"
    # J9: booking requests in hours that need approval
    BOOKING_REQUESTED = "booking.requested"
    BOOKING_APPROVED = "booking.approved"
    BOOKING_DECLINED = "booking.declined"
    BOOKING_REQUEST_LAPSED = "booking.request_lapsed"
    SETUP_COMPLETED = "setup.completed"
    WHATSAPP_CONNECTED = "whatsapp.connected"
    # Decision 0012: a WhatsApp setup step recorded, and a clinic gone live through WATI
    PARTNER_STEP_RECORDED = "partner_setup.step_recorded"
    PARTNER_WENT_LIVE = "partner_setup.went_live"
    API_KEY_CREATED = "api_key.created"
    API_KEY_REVOKED = "api_key.revoked"
    TEMPLATE_STATUS_CHANGED = "template.status_changed"
    # B3: a reminder went out as a template or session message, or became a desk call
    REMINDER_SENT = "reminder.sent"
    CALENDAR_CONNECTED = "calendar.connected"
    CALENDAR_DISCONNECTED = "calendar.disconnected"
    CALENDAR_BUSY_SYNCED = "calendar.busy_synced"
    CALENDAR_BOOKING_SYNCED = "calendar.booking_synced"


class Destination:
    # Reconciles the booking's current state into Google (create, update, or delete), so
    # retries and out-of-order delivery converge on the same result.
    GCAL_SYNC_BOOKING = "gcal.sync_booking"
    # Rewrites one doctor's open hours as green recurring "Open for booking" events in their
    # Doclobby calendar, set to Free so Google never counts them as busy. `entity_id` is the host.
    GCAL_SYNC_HOURS = "gcal.sync_hours"
    WHATSAPP_SEND = "whatsapp.send"
    WHATSAPP_REMINDER = "whatsapp.reminder"
    # Runs one agent turn for a conversation (decision 0002). The worker runs at most one
    # per conversation at a time; `entity_id` is the conversation.
    AGENT_TURN = "agent.turn"


ReminderKey = Literal["appointment_confirmation", "appointment_same_day"]


class _Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CalendarEventPayload(_Payload):
    booking_id: UUID


class HoursSyncPayload(_Payload):
    host_id: UUID


class WhatsAppSendPayload(_Payload):
    agent_instance_id: UUID
    phone_number_id: str  # send from the clinic number the conversation is on (decision 0005)
    contact_id: UUID
    message: OutboundMessage


class AgentTurnPayload(_Payload):
    """Queued by `message.receive` in the same transaction. The worker signs the runtime
    context from these IDs, so only a webhook-verified message can start a turn."""

    agent_instance_id: UUID
    contact_id: UUID
    conversation_id: UUID
    provider_message_id: str


class ReminderPayload(_Payload):
    booking_id: UUID
    template_key: ReminderKey
    # The visit time it was queued for, so a reminder for a moved booking is skipped (B3).
    # Optional: rows queued before B3 do not carry it.
    starts_at: AwareDatetime | None = None
