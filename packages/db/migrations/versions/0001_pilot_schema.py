"""Pilot schema: core scheduling, messaging, Google sync, event log, outbox, Clinic Pack.

Revision ID: 0001
Revises:
Create Date: 2026-11-11
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

CORE = """
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE org (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    timezone text NOT NULL DEFAULT 'Asia/Kolkata',
    locale text NOT NULL DEFAULT 'en',
    settings jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE user_account (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    display_name text NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'host', 'desk')),
    api_token_hash text UNIQUE,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE host (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    user_id uuid REFERENCES user_account(id),
    display_name text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE appointment_type (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    name text NOT NULL,
    description text,
    duration_min integer NOT NULL CHECK (duration_min BETWEEN 5 AND 480),
    buffer_min integer NOT NULL DEFAULT 0 CHECK (buffer_min BETWEEN 0 AND 120),
    fee_amount numeric(10, 2),
    currency text NOT NULL DEFAULT 'INR',
    approval_required boolean NOT NULL DEFAULT false,
    advance_amount numeric(10, 2),
    ui_color text,
    google_color_id text,
    sort_order integer NOT NULL DEFAULT 0,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE availability_rule (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL REFERENCES host(id),
    weekday smallint NOT NULL CHECK (weekday BETWEEN 0 AND 6),
    start_time time NOT NULL,
    end_time time NOT NULL,
    appointment_type_ids uuid[] NOT NULL DEFAULT '{}',
    valid_from date,
    valid_to date,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (end_time > start_time)
);
CREATE INDEX availability_rule_host ON availability_rule (host_id);

CREATE TABLE availability_exception (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL REFERENCES host(id),
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    kind text NOT NULL CHECK (kind IN ('blocked', 'extra')),
    reason text,
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (ends_at > starts_at)
);
CREATE INDEX availability_exception_host ON availability_exception (host_id, starts_at);

CREATE TABLE contact (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    phone_e164 text NOT NULL,
    whatsapp_opt_in_at timestamptz,
    whatsapp_opt_out_at timestamptz,
    preferred_locale text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, phone_e164)
);

CREATE TABLE client (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    contact_id uuid NOT NULL REFERENCES contact(id),
    full_name text NOT NULL,
    relationship_to_contact text,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX client_contact ON client (contact_id);

CREATE TABLE booking (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL REFERENCES host(id),
    client_id uuid NOT NULL REFERENCES client(id),
    service_id uuid,
    appointment_type_id uuid NOT NULL REFERENCES appointment_type(id),
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    status text NOT NULL CHECK (status IN (
        'held', 'booked', 'confirmed', 'arrived', 'in_consult',
        'completed', 'cancelled', 'no_show', 'expired', 'released'
    )),
    source text NOT NULL,
    hold_expires_at timestamptz,
    is_overbook boolean NOT NULL DEFAULT false,
    overbook_approved_by uuid,
    arrived_at timestamptz,
    started_at timestamptz,
    ended_at timestamptz,
    cancelled_at timestamptz,
    cancel_reason text,
    google_event_id text,
    google_etag text,
    calendar_sync_status text NOT NULL DEFAULT 'not_required'
        CHECK (calendar_sync_status IN ('not_required', 'pending', 'synced', 'failed')),
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    CHECK (ends_at > starts_at),
    -- Rule 4: double-booking is impossible at the database level.
    CONSTRAINT booking_no_overlap EXCLUDE USING gist (
        host_id WITH =,
        tstzrange(starts_at, ends_at, '[)') WITH &&
    ) WHERE (
        status IN ('held', 'booked', 'confirmed', 'arrived', 'in_consult')
        AND NOT is_overbook
    )
);
CREATE INDEX booking_org_starts ON booking (org_id, starts_at);
CREATE INDEX booking_client ON booking (client_id);

-- Rule 14: an opaque, revocable link token stored only as a hash. Org comes from the token.
CREATE TABLE mcp_connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    public_id text NOT NULL UNIQUE,
    token_hash text NOT NULL UNIQUE,
    scopes text[] NOT NULL DEFAULT '{patient}',
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
    created_by uuid,
    rotated_at timestamptz,
    last_used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE agent_instance (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    mcp_connection_id uuid REFERENCES mcp_connection(id),
    -- The runtime's copy of the link (it is the MCP client), encrypted at rest.
    encrypted_mcp_link text,
    channel text NOT NULL DEFAULT 'whatsapp',
    whatsapp_phone_number_id text UNIQUE,
    prompt_version text,
    locale text NOT NULL DEFAULT 'en',
    status text NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'booking_live', 'fully_live', 'paused')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE conversation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    contact_id uuid NOT NULL REFERENCES contact(id),
    channel text NOT NULL,
    agent_instance_id uuid REFERENCES agent_instance(id),
    state text NOT NULL DEFAULT 'idle',
    state_data jsonb NOT NULL DEFAULT '{}'::jsonb,
    handoff_user_id uuid,
    last_inbound_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, contact_id, channel)
);

CREATE TABLE utterance (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    conversation_id uuid NOT NULL REFERENCES conversation(id),
    direction text NOT NULL CHECK (direction IN ('in', 'out')),
    actor text NOT NULL,
    kind text NOT NULL,
    text text,
    reply_id text,
    media_ref text,
    provider_message_id text,
    delivery_status text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, provider_message_id)
);
CREATE INDEX utterance_conversation ON utterance (conversation_id, created_at);

CREATE TABLE item (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    assignee_user_id uuid REFERENCES user_account(id),
    type text NOT NULL CHECK (type IN ('handoff', 'call', 'task', 'note', 'approval', 'block')),
    status text NOT NULL DEFAULT 'open'
        CHECK (status IN ('open', 'claimed', 'done', 'cancelled')),
    priority text NOT NULL DEFAULT 'normal' CHECK (priority IN ('normal', 'urgent')),
    reason text NOT NULL,
    contact_id uuid REFERENCES contact(id),
    booking_id uuid REFERENCES booking(id),
    conversation_id uuid REFERENCES conversation(id),
    due_at timestamptz,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    resolved_by uuid
);
CREATE INDEX item_open ON item (org_id, created_at) WHERE status IN ('open', 'claimed');

CREATE TABLE message_template (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    key text NOT NULL,
    locale text NOT NULL,
    provider_name text NOT NULL,
    category text NOT NULL,
    status text NOT NULL
        CHECK (status IN ('draft', 'submitted', 'approved', 'rejected', 'disabled')),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, key, locale)
);

CREATE TABLE calendar_connection (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL UNIQUE REFERENCES host(id),
    google_email text,
    encrypted_refresh_token text,
    granted_scopes text[] NOT NULL DEFAULT '{}',
    doclobby_calendar_id text,
    sync_token text,
    watch_channel_id text,
    watch_expires_at timestamptz,
    busy_synced_at timestamptz,
    consent_version text,
    consented_at timestamptz,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'healthy', 'needs_reconnect', 'disconnected')),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE busy_interval (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL REFERENCES host(id),
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL,
    fetched_at timestamptz NOT NULL DEFAULT now(),
    CHECK (ends_at > starts_at)
);
CREATE INDEX busy_interval_host ON busy_interval (host_id, starts_at);

CREATE TABLE event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    actor_type text NOT NULL,
    actor_id uuid,
    channel text NOT NULL,
    type text NOT NULL,
    entity_type text NOT NULL,
    entity_id uuid,
    before jsonb,
    after jsonb,
    command_id uuid NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX event_entity ON event (entity_type, entity_id, occurred_at);

CREATE FUNCTION forbid_event_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'event is append-only';
END;
$$;
CREATE TRIGGER event_append_only BEFORE UPDATE OR DELETE ON event
    FOR EACH ROW EXECUTE FUNCTION forbid_event_mutation();

CREATE TABLE outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    event_id uuid REFERENCES event(id),
    destination text NOT NULL,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    entity_id uuid,
    dedupe_key text UNIQUE,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'cancelled', 'skipped')),
    attempts integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    locked_until timestamptz,
    provider_ref text,
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbox_due ON outbox (available_at) WHERE status IN ('pending', 'sending');
CREATE INDEX outbox_entity ON outbox (entity_id) WHERE status = 'pending';

CREATE TABLE command_log (
    org_id uuid NOT NULL,
    idempotency_key text NOT NULL,
    command_name text NOT NULL,
    request_hash text NOT NULL,
    response jsonb,
    command_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, idempotency_key)
);
"""

CLINIC_PACK = """
CREATE TABLE patient_profile (
    client_id uuid PRIMARY KEY REFERENCES client(id),
    org_id uuid NOT NULL REFERENCES org(id),
    date_of_birth date,
    gender text,
    city text,
    referral_source text,
    consent_version text NOT NULL,
    consented_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
"""

TENANT_TABLES = (
    "user_account",
    "host",
    "appointment_type",
    "availability_rule",
    "availability_exception",
    "contact",
    "client",
    "booking",
    "mcp_connection",
    "agent_instance",
    "conversation",
    "utterance",
    "item",
    "message_template",
    "calendar_connection",
    "busy_interval",
    "event",
    "outbox",
    "command_log",
    "patient_profile",
)

ORG_SETTING = "NULLIF(current_setting('app.org_id', true), '')::uuid"


def upgrade() -> None:
    op.execute(CORE)
    op.execute(CLINIC_PACK)
    # Rule 8: every tenant table has org_id and row-level security. Policies key off
    # `SET LOCAL app.org_id`, which the command bus and read helpers always set. The
    # pilot connects as the table owner, which bypasses RLS; switching the app to a
    # non-owner role turns enforcement on without another schema change.
    op.execute("ALTER TABLE org ENABLE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY org_isolation ON org USING (id = {ORG_SETTING}) "
        f"WITH CHECK (id = {ORG_SETTING})"
    )
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_org_isolation ON {table} "
            f"USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING})"
        )


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
