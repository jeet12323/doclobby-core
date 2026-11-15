"""SQLAlchemy Core table definitions.

These mirror the Alembic migrations, which are the source of truth for DDL (including the
exclusion constraint and row-level security). Change a migration first, then this file.
"""

from sqlalchemy import (
    ARRAY,
    Boolean,
    Column,
    Date,
    ForeignKey,
    Integer,
    MetaData,
    Numeric,
    SmallInteger,
    Table,
    Text,
    Time,
)
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID

metadata = MetaData()


def _ts(name: str, **kw: object) -> Column[object]:
    return Column(name, TIMESTAMP(timezone=True), **kw)  # type: ignore[arg-type]


def _uuid(name: str, *args: object, **kw: object) -> Column[object]:
    return Column(name, UUID(as_uuid=True), *args, **kw)  # type: ignore[arg-type]


def _org() -> Column[object]:
    return _uuid("org_id", ForeignKey("org.id"), nullable=False)


# --- Core ---------------------------------------------------------------------------------

org = Table(
    "org",
    metadata,
    _uuid("id", primary_key=True),
    Column("name", Text, nullable=False),
    Column("timezone", Text, nullable=False),
    Column("locale", Text, nullable=False),
    Column("settings", JSONB, nullable=False),
    _ts("created_at", nullable=False),
)

user_account = Table(
    "user_account",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("display_name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("email", Text),  # 0006: unique per org, compared without case
    Column("api_token_hash", Text, unique=True),
    Column("active", Boolean, nullable=False),
    _ts("setup_completed_at"),  # 0006: when this person pressed Finish
    _ts("created_at", nullable=False),
    # 0008: MedCareCrew staff, who set clinics up. The database defaults it to false.
    Column("platform_admin", Boolean, nullable=False, server_default="false"),
)

host = Table(
    "host",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("user_id", ForeignKey("user_account.id")),
    Column("display_name", Text, nullable=False),
    Column("active", Boolean, nullable=False),
    _ts("created_at", nullable=False),
)

appointment_type = Table(
    "appointment_type",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("name", Text, nullable=False),
    Column("description", Text),
    Column("duration_min", Integer, nullable=False),
    Column("buffer_min", Integer, nullable=False),
    Column("fee_amount", Numeric(10, 2)),
    Column("currency", Text, nullable=False),
    Column("approval_required", Boolean, nullable=False),
    Column("advance_amount", Numeric(10, 2)),
    Column("ui_color", Text),
    Column("google_color_id", Text),
    Column("sort_order", Integer, nullable=False),
    Column("active", Boolean, nullable=False),
    _ts("created_at", nullable=False),
)

# 0010 (decision 0011): a service under a visit type, with its own name and fee. Its length
# and gap are the visit type's. Switched off, never deleted: bookings point to it.
appointment_service = Table(
    "appointment_service",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("appointment_type_id", ForeignKey("appointment_type.id"), nullable=False),
    Column("name", Text, nullable=False),
    Column("fee_amount", Numeric(10, 2)),
    Column("sort_order", Integer, nullable=False),
    Column("active", Boolean, nullable=False),
    _ts("created_at", nullable=False),
)

# --- Signing in (0007) --------------------------------------------------------------------

invite = Table(
    "invite",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("email", Text, nullable=False),
    Column("display_name", Text, nullable=False),
    Column("role", Text, nullable=False),
    Column("sees_patients", Boolean, nullable=False),
    Column("token_hash", Text, nullable=False, unique=True),
    _uuid("invited_by", ForeignKey("user_account.id")),
    _ts("expires_at", nullable=False),
    _ts("accepted_at"),
    _uuid("accepted_user_id", ForeignKey("user_account.id")),
    _ts("created_at", nullable=False),
)

# No org_id: a code is checked before anyone is signed in (0007). Not a tenant table.
auth_code = Table(
    "auth_code",
    metadata,
    _uuid("id", primary_key=True),
    Column("email", Text, nullable=False),
    Column("code_hash", Text, nullable=False),
    _ts("expires_at", nullable=False),
    Column("attempts", SmallInteger, nullable=False),
    _ts("used_at"),
    _ts("created_at", nullable=False),
)

staff_session = Table(
    "staff_session",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("user_id", ForeignKey("user_account.id"), nullable=False),
    Column("token_hash", Text, nullable=False, unique=True),
    _ts("expires_at", nullable=False),
    _ts("revoked_at"),
    _ts("last_seen_at"),
    _ts("created_at", nullable=False),
)


# 0006: which visit types a doctor offers. No row for a doctor means every type.
host_appointment_type = Table(
    "host_appointment_type",
    metadata,
    _org(),
    _uuid("host_id", ForeignKey("host.id"), primary_key=True),
    _uuid("appointment_type_id", ForeignKey("appointment_type.id"), primary_key=True),
    _ts("created_at", nullable=False),
)

availability_rule = Table(
    "availability_rule",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("host_id", ForeignKey("host.id"), nullable=False),
    _uuid("series_id", nullable=False),  # 0006: rules saved together change together
    Column("interval_weeks", SmallInteger, nullable=False),  # 0006: 2 = every other week
    Column("weekday", SmallInteger, nullable=False),
    Column("start_time", Time, nullable=False),
    Column("end_time", Time, nullable=False),
    Column("appointment_type_ids", ARRAY(UUID(as_uuid=True)), nullable=False),
    Column("needs_approval", Boolean, nullable=False, server_default="false"),  # 0011
    Column("valid_from", Date),
    Column("valid_to", Date),
    _ts("created_at", nullable=False),
)

availability_exception = Table(
    "availability_exception",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("host_id", ForeignKey("host.id"), nullable=False),
    _ts("starts_at", nullable=False),
    _ts("ends_at", nullable=False),
    Column("kind", Text, nullable=False),
    Column("reason", Text),
    Column("needs_approval", Boolean, nullable=False, server_default="false"),  # 0011
    _ts("created_at", nullable=False),
)

contact = Table(
    "contact",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("phone_e164", Text, nullable=False),
    _ts("whatsapp_opt_in_at"),
    _ts("whatsapp_opt_out_at"),
    Column("preferred_locale", Text),
    _ts("created_at", nullable=False),
)

client = Table(
    "client",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("contact_id", ForeignKey("contact.id"), nullable=False),
    Column("full_name", Text, nullable=False),
    Column("relationship_to_contact", Text),
    _ts("created_at", nullable=False),
)

booking = Table(
    "booking",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("host_id", ForeignKey("host.id"), nullable=False),
    _uuid("client_id", ForeignKey("client.id"), nullable=False),
    _uuid("service_id"),  # 0010: with appointment_type_id, points at appointment_service
    _uuid("appointment_type_id", ForeignKey("appointment_type.id"), nullable=False),
    _ts("starts_at", nullable=False),
    _ts("ends_at", nullable=False),
    _ts("occupied_until"),  # ends_at + buffer; the double-booking constraint uses it (0002)
    Column("status", Text, nullable=False),
    Column("source", Text, nullable=False),
    _ts("hold_expires_at"),
    _ts("request_expires_at"),  # 0011: when an unanswered request lapses
    Column("is_overbook", Boolean, nullable=False),
    _uuid("overbook_approved_by"),
    _ts("arrived_at"),
    _ts("started_at"),
    _ts("ended_at"),
    _ts("cancelled_at"),
    Column("cancel_reason", Text),
    Column("google_event_id", Text),
    Column("google_etag", Text),
    Column("calendar_sync_status", Text, nullable=False),
    Column("version", Integer, nullable=False),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

item = Table(
    "item",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("assignee_user_id", ForeignKey("user_account.id")),
    Column("type", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("priority", Text, nullable=False),
    Column("reason", Text, nullable=False),
    _uuid("contact_id", ForeignKey("contact.id")),
    _uuid("booking_id", ForeignKey("booking.id")),
    _uuid("conversation_id"),
    _ts("due_at"),
    Column("payload", JSONB, nullable=False),
    _ts("created_at", nullable=False),
    _ts("resolved_at"),
    _uuid("resolved_by"),
)

mcp_connection = Table(
    "mcp_connection",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("public_id", Text, nullable=False, unique=True),
    Column("token_hash", Text, nullable=False, unique=True),
    Column("scopes", ARRAY(Text), nullable=False),
    Column("status", Text, nullable=False),
    _uuid("created_by"),
    _ts("rotated_at"),
    _ts("last_used_at"),
    _ts("created_at", nullable=False),
    _ts("revoked_at"),  # 0003: one active key per org
)

agent_instance = Table(
    "agent_instance",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("mcp_connection_id", ForeignKey("mcp_connection.id")),
    Column("encrypted_mcp_link", Text),
    Column("channel", Text, nullable=False),
    Column("prompt_version", Text),
    Column("locale", Text, nullable=False),
    Column("status", Text, nullable=False),
    _ts("created_at", nullable=False),
)

# 0005: which clinic owns a WhatsApp number. No RLS (rule 8 exception, decision 0005).
whatsapp_number = Table(
    "whatsapp_number",
    metadata,
    Column("phone_number_id", Text, primary_key=True),
    _org(),
    _uuid("entry_agent_instance_id", ForeignKey("agent_instance.id"), nullable=False),
    _ts("created_at", nullable=False),
    Column("webhook_secret_hash", Text, unique=True),  # 0012: a WATI clinic's webhook URL
)

# 0012: a WATI number's endpoint and token (encrypted), for sending from it.
whatsapp_account = Table(
    "whatsapp_account",
    metadata,
    Column(
        "phone_number_id",
        Text,
        ForeignKey("whatsapp_number.phone_number_id"),
        primary_key=True,
    ),
    _org(),
    Column("provider", Text, nullable=False),
    Column("api_base_url", Text, nullable=False),
    Column("encrypted_api_token", Text, nullable=False),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

# 0012: a clinic's WhatsApp setup in WATI, step by step (decision 0012).
partner_setup = Table(
    "partner_setup",
    metadata,
    _uuid("org_id", ForeignKey("org.id"), primary_key=True),
    Column("partner", Text, nullable=False),
    Column("steps", JSONB, nullable=False),
    Column("number_display", Text),
    Column("waba_id", Text),
    Column("chatbot_off", Boolean, nullable=False),
    _ts("live_at"),
    Column("version", Integer, nullable=False),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

conversation = Table(
    "conversation",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("contact_id", ForeignKey("contact.id"), nullable=False),
    Column("channel", Text, nullable=False),
    _uuid("agent_instance_id", ForeignKey("agent_instance.id")),
    Column("phone_number_id", Text, ForeignKey("whatsapp_number.phone_number_id")),  # 0005
    Column("state", Text, nullable=False),
    Column("state_data", JSONB, nullable=False),
    _uuid("handoff_user_id"),
    _ts("last_inbound_at"),
    Column("version", Integer, nullable=False),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

utterance = Table(
    "utterance",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("conversation_id", ForeignKey("conversation.id"), nullable=False),
    Column("direction", Text, nullable=False),
    Column("actor", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("text", Text),
    Column("reply_id", Text),
    Column("media_ref", Text),
    Column("provider_message_id", Text),
    Column("delivery_status", Text),
    _ts("created_at", nullable=False),
)

message_template = Table(
    "message_template",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("key", Text, nullable=False),
    Column("locale", Text, nullable=False),
    Column("provider_name", Text, nullable=False),
    Column("category", Text, nullable=False),
    Column("status", Text, nullable=False),
    _ts("updated_at", nullable=False),
)

calendar_connection = Table(
    "calendar_connection",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("host_id", ForeignKey("host.id"), nullable=False, unique=True),
    Column("google_email", Text),
    Column("encrypted_refresh_token", Text),
    Column("granted_scopes", ARRAY(Text), nullable=False),
    Column("doclobby_calendar_id", Text),
    Column("sync_token", Text),
    Column("watch_channel_id", Text),
    _ts("watch_expires_at"),
    _ts("busy_synced_at"),
    Column("consent_version", Text),
    _ts("consented_at"),
    Column("status", Text, nullable=False),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

busy_interval = Table(
    "busy_interval",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("host_id", ForeignKey("host.id"), nullable=False),
    _ts("starts_at", nullable=False),
    _ts("ends_at", nullable=False),
    _ts("fetched_at", nullable=False),
)

event = Table(
    "event",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    Column("actor_type", Text, nullable=False),
    _uuid("actor_id"),
    Column("channel", Text, nullable=False),
    Column("type", Text, nullable=False),
    Column("entity_type", Text, nullable=False),
    _uuid("entity_id"),
    Column("before", JSONB),
    Column("after", JSONB),
    _uuid("command_id", nullable=False),
    _ts("occurred_at", nullable=False),
)

outbox = Table(
    "outbox",
    metadata,
    _uuid("id", primary_key=True),
    _org(),
    _uuid("event_id", ForeignKey("event.id")),
    Column("destination", Text, nullable=False),
    Column("payload", JSONB, nullable=False),
    _uuid("entity_id"),
    Column("dedupe_key", Text, unique=True),
    Column("status", Text, nullable=False),
    Column("attempts", Integer, nullable=False),
    _ts("available_at", nullable=False),
    _ts("locked_until"),
    Column("provider_ref", Text),
    Column("last_error", Text),
    _ts("created_at", nullable=False),
    _ts("updated_at", nullable=False),
)

command_log = Table(
    "command_log",
    metadata,
    _uuid("org_id", primary_key=True),
    Column("idempotency_key", Text, primary_key=True),
    Column("command_name", Text, nullable=False),
    Column("request_hash", Text, nullable=False),
    Column("response", JSONB),
    _uuid("command_id", nullable=False),
    _ts("created_at", nullable=False),
)

# --- Clinic Pack --------------------------------------------------------------------------

patient_profile = Table(
    "patient_profile",
    metadata,
    _uuid("client_id", ForeignKey("client.id"), primary_key=True),
    _org(),
    Column("date_of_birth", Date),
    Column("gender", Text),
    Column("city", Text),
    Column("referral_source", Text),
    Column("consent_version", Text, nullable=False),
    _ts("consented_at", nullable=False),
    _ts("created_at", nullable=False),
)

# Tables with org_id and row-level security. whatsapp_number has org_id but no RLS: the
# webhook reads it before any org is set (decision 0005, the one exception to rule 8).
# `whatsapp_number` and `auth_code` are the two exceptions to rule 8: both are read before
# the request knows which clinic it is for (decisions 0005 and migration 0007).
TENANT_TABLES: tuple[str, ...] = tuple(
    t.name for t in metadata.sorted_tables if t.name not in {"org", "whatsapp_number", "auth_code"}
)
