"""MedCareCrew admins: the people who set clinics up, and the default one.

An admin is an ordinary signed-in person: an owner in an organisation of its own,
"MedCareCrew", with `user_account.platform_admin` set. Signing in, sessions and row-level
security therefore work exactly as they do for a clinic, and no table gives up its `org_id`
(rule 8). `GET /v1/me` reports `platform_admin: true` for them.

This migration:

1. adds `user_account.platform_admin`, false for everyone already there;
2. creates the MedCareCrew organisation, with a fixed ID, so it is the same in every database;
3. adds the default admin, japendra.oza@medcarecrew.app.

Because it is a migration, every database gets the admin the first time it is migrated: a
laptop, a test run, the pilot server. Nothing else has to be run or remembered. To add more
admins, use scripts/sql/add_platform_admin.sql.

An admin signs in with a six-digit code emailed to their address, so the row holds no password
and no token, and nothing secret is in this file. Running it on a database that already has
the admin changes nothing.

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-14
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# Fixed, so the organisation is the same everywhere; scripts/sql/add_platform_admin.sql uses it.
PLATFORM_ORG_ID = "a01b651e-9d0a-4282-829f-d869f1b9773e"
DEFAULT_ADMIN_EMAIL = "japendra.oza@medcarecrew.app"
DEFAULT_ADMIN_NAME = "Japendra Oza"

UPGRADE = f"""
ALTER TABLE user_account ADD COLUMN platform_admin boolean NOT NULL DEFAULT false;
COMMENT ON COLUMN user_account.platform_admin IS
    'MedCareCrew staff, who set clinics up. Only people in the MedCareCrew org have it.';

INSERT INTO org (id, name) VALUES ('{PLATFORM_ORG_ID}', 'MedCareCrew')
ON CONFLICT (id) DO NOTHING;

INSERT INTO user_account (org_id, display_name, role, email, active, platform_admin)
VALUES ('{PLATFORM_ORG_ID}', '{DEFAULT_ADMIN_NAME}', 'owner', '{DEFAULT_ADMIN_EMAIL}', true, true)
ON CONFLICT (org_id, lower(email)) WHERE email IS NOT NULL
DO UPDATE SET platform_admin = true, active = true;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
