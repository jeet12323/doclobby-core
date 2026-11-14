"""What the setup screens and the doctor's calendar need (tasks J3 and J8).

Four changes, in one migration because two of them touch `availability_rule` and doing that
twice in two days would be two rewrites of the same table for no reason.

1. `user_account.email`: who a person is when they sign in (J2). Unique per clinic, compared
   without case, so Priya@ and priya@ cannot both be invited. Nullable, because the pilot's
   own users were made with a token and no email.
2. `user_account.setup_completed_at`: when this person pressed Finish (J3's `setup.complete`).
   Until now the desk web app had to guess from the clinic's rows whether setup was done.
3. `host_appointment_type`: which visit types a doctor offers ("I offer", J3). A doctor with
   no row offers everything, so the pilot clinic keeps working unchanged.
4. `availability_rule.series_id` and `interval_weeks` (J8): rules saved together share a
   series and change together, like one repeating event in Google Calendar, and a series may
   run every other week. Both have defaults, so every existing rule becomes its own weekly
   series and code that has not learned about series yet keeps working.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-14
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

ORG_SETTING = "NULLIF(current_setting('app.org_id', true), '')::uuid"

UPGRADE = f"""
-- 1 and 2: signing in, and finishing setup.
ALTER TABLE user_account ADD COLUMN email text;
ALTER TABLE user_account ADD COLUMN setup_completed_at timestamptz;
CREATE UNIQUE INDEX user_account_org_email ON user_account (org_id, lower(email))
    WHERE email IS NOT NULL;

-- 3: which visit types a doctor offers. No row at all means every type, so a clinic that
-- never opens the screen behaves exactly as it does today.
CREATE TABLE host_appointment_type (
    org_id uuid NOT NULL REFERENCES org(id),
    host_id uuid NOT NULL REFERENCES host(id) ON DELETE CASCADE,
    appointment_type_id uuid NOT NULL REFERENCES appointment_type(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (host_id, appointment_type_id)
);
CREATE INDEX host_appointment_type_org ON host_appointment_type (org_id);
CREATE INDEX host_appointment_type_type ON host_appointment_type (appointment_type_id);
ALTER TABLE host_appointment_type ENABLE ROW LEVEL SECURITY;
CREATE POLICY host_appointment_type_org_isolation ON host_appointment_type
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});

-- 4: weekly hours as a repeating series.
-- The default gives every existing rule, and every rule written by code that has not
-- learned about series yet, a series of its own. That is exactly the old behaviour.
ALTER TABLE availability_rule
    ADD COLUMN series_id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE availability_rule ADD COLUMN interval_weeks smallint NOT NULL DEFAULT 1;
ALTER TABLE availability_rule ADD CONSTRAINT availability_rule_interval_weeks
    CHECK (interval_weeks BETWEEN 1 AND 8);
CREATE INDEX availability_rule_series ON availability_rule (host_id, series_id);
COMMENT ON COLUMN availability_rule.interval_weeks IS
    '1 = every week, 2 = every other week, counted from valid_from''s week (J8).';
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
