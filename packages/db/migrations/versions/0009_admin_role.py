"""MedCareCrew admins get a role of their own: `admin`.

0008 made an admin an `owner` in the MedCareCrew organisation with `platform_admin` set. A
flag beside a role is two answers to one question, and every permission check would have to
read both. From here an admin is `role = 'admin'`, and the flag stays as a second lock:

1. `user_account.role` may also be `admin`;
2. `admin` and `platform_admin` always agree (a CHECK), so nobody becomes an admin by having
   one changed without the other;
3. everyone 0008 or scripts/sql/add_platform_admin.sql made an admin moves to the new role.

An admin still lives only in the MedCareCrew organisation and acts only there: the org comes
from the session, as for everyone. What an admin does for a clinic is `clinic.onboard`, which
creates the clinic and invites its first owner in one command; the owner invites the rest.

`invite.role` is unchanged on purpose: nobody can be invited as an admin. Admins are added
only by this migration and by scripts/sql/add_platform_admin.sql.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-14
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE user_account DROP CONSTRAINT user_account_role_check;
UPDATE user_account SET role = 'admin' WHERE platform_admin;
ALTER TABLE user_account ADD CONSTRAINT user_account_role_check
    CHECK (role IN ('owner', 'host', 'desk', 'admin'));
ALTER TABLE user_account ADD CONSTRAINT user_account_admin_is_platform_admin
    CHECK ((role = 'admin') = platform_admin);
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
