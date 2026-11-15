"""A clinic's WhatsApp through WATI (decision 0012).

1. `partner_setup`: one row per clinic. The state of each setup step done in WATI, what the
   steps found out (the number, the WhatsApp account ID), and when the clinic went live.
2. `whatsapp_account`: one row per WATI number. Its endpoint and API token, the token
   encrypted by the application (`TOKEN_ENCRYPTION_KEY`), so the worker can send from it.
3. `whatsapp_number.webhook_secret_hash`: the SHA-256 hash of the clinic's secret webhook
   URL. The webhook finds the clinic by it before any org is set, which is why it sits on the
   table decision 0005 left without row-level security. It is a hash, never the secret.

Both new tables have `org_id` and row-level security (rule 8).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-15
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

ORG_SETTING = "NULLIF(current_setting('app.org_id', true), '')::uuid"
STEP_STATES = "('todo', 'waiting', 'in_review', 'done')"

UPGRADE = f"""
CREATE TABLE partner_setup (
    org_id uuid PRIMARY KEY REFERENCES org(id),
    partner text NOT NULL DEFAULT 'WATI' CHECK (partner IN ('WATI')),
    -- One state per step, each one of {STEP_STATES}.
    steps jsonb NOT NULL DEFAULT '{{}}'::jsonb CHECK (jsonb_typeof(steps) = 'object'),
    number_display text CHECK (number_display ~ '^\\+[1-9][0-9]{{6,14}}$'),
    waba_id text CHECK (length(waba_id) BETWEEN 1 AND 40),
    chatbot_off boolean NOT NULL DEFAULT false,
    live_at timestamptz,
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE partner_setup ENABLE ROW LEVEL SECURITY;
CREATE POLICY partner_setup_org_isolation ON partner_setup
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});

CREATE TABLE whatsapp_account (
    phone_number_id text PRIMARY KEY REFERENCES whatsapp_number(phone_number_id),
    org_id uuid NOT NULL REFERENCES org(id),
    provider text NOT NULL CHECK (provider IN ('wati')),
    api_base_url text NOT NULL CHECK (api_base_url ~ '^https://'),
    encrypted_api_token text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX whatsapp_account_org ON whatsapp_account (org_id);
ALTER TABLE whatsapp_account ENABLE ROW LEVEL SECURITY;
CREATE POLICY whatsapp_account_org_isolation ON whatsapp_account
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});

ALTER TABLE whatsapp_number ADD COLUMN webhook_secret_hash text UNIQUE
    CHECK (webhook_secret_hash ~ '^[0-9a-f]{{64}}$');
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
