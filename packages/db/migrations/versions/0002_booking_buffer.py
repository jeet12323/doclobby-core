"""Buffer time inside the double-booking constraint.

A booking's time runs from starts_at to ends_at. The appointment type's buffer (clean-up
time) follows it, and until now nothing stopped the next booking starting inside it. The
exclusion constraint now covers the buffer too, so it is enforced by the database (rule 4)
and not only by application code.

- `occupied_until` = ends_at + the type's buffer, set by the hold command. It is nullable,
  and the constraint falls back to ends_at when it is null, so rows written without it keep
  their old meaning and no existing insert breaks.
- Patients, Google Calendar, and screens still see starts_at to ends_at.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-11
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE booking ADD COLUMN occupied_until timestamptz;
ALTER TABLE booking ADD CONSTRAINT booking_occupied_after_end
    CHECK (occupied_until IS NULL OR occupied_until >= ends_at);

ALTER TABLE booking DROP CONSTRAINT booking_no_overlap;
-- Rule 4: double-booking, buffer included, is impossible at the database level.
ALTER TABLE booking ADD CONSTRAINT booking_no_overlap EXCLUDE USING gist (
    host_id WITH =,
    tstzrange(starts_at, COALESCE(occupied_until, ends_at), '[)') WITH &&
) WHERE (
    status IN ('held', 'booked', 'confirmed', 'arrived', 'in_consult')
    AND NOT is_overbook
);
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
