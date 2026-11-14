"""Signing in: invites, one-time codes, and sessions (task J2).

Three tables, all holding secrets only as hashes, so a database leak hands nobody a way in:

- `invite`: one open invite per email per clinic. The token is emailed; only its SHA-256 hash
  is stored. Valid for seven days, and only for the email it was sent to.
- `auth_code`: the six-digit code. Hashed with its email, so one code is useless on another
  address. It carries `attempts`, because a six-digit code is guessable if nothing counts the
  guesses. No row-level security and no `org_id`: the code is checked *before* anyone is
  signed in, so there is no clinic to scope it to yet, and it holds no patient data.
- `staff_session`: the HttpOnly cookie's opaque token, hashed. One row per sign-in, so a
  person can be signed out everywhere by revoking their rows.

Row-level security is on `invite` and `staff_session`, which belong to a clinic, and off
`auth_code`, which cannot (the same exception as `whatsapp_number` in 0005: the request has
to find the clinic before it can set one).

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-14
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

ORG_SETTING = "NULLIF(current_setting('app.org_id', true), '')::uuid"

UPGRADE = f"""
CREATE TABLE invite (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    email text NOT NULL,
    display_name text NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'host', 'desk')),
    sees_patients boolean NOT NULL DEFAULT false,
    token_hash text NOT NULL UNIQUE,
    invited_by uuid REFERENCES user_account(id),
    expires_at timestamptz NOT NULL,
    accepted_at timestamptz,
    accepted_user_id uuid REFERENCES user_account(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
-- One open invite per address per clinic: inviting again resends rather than piling up.
CREATE UNIQUE INDEX invite_open_per_email ON invite (org_id, lower(email))
    WHERE accepted_at IS NULL;
CREATE INDEX invite_org ON invite (org_id);
ALTER TABLE invite ENABLE ROW LEVEL SECURITY;
CREATE POLICY invite_org_isolation ON invite
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});

CREATE TABLE auth_code (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email text NOT NULL,
    code_hash text NOT NULL,
    expires_at timestamptz NOT NULL,
    attempts smallint NOT NULL DEFAULT 0,
    used_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX auth_code_email ON auth_code (lower(email), created_at DESC);
COMMENT ON TABLE auth_code IS
    'No org_id and no RLS: a code is checked before anyone is signed in, so there is no
     clinic to scope it to yet. Holds an email and a hash, never patient data.';

CREATE TABLE staff_session (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    user_id uuid NOT NULL REFERENCES user_account(id) ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    last_seen_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX staff_session_user ON staff_session (user_id) WHERE revoked_at IS NULL;
ALTER TABLE staff_session ENABLE ROW LEVEL SECURITY;
CREATE POLICY staff_session_org_isolation ON staff_session
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
