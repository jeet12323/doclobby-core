"""Hours that need approval, and booking requests (J9).

1. `availability_rule.needs_approval` and `availability_exception.needs_approval`: a booking
   in such hours waits for the doctor or the desk. Both default to false, so every saved
   session keeps booking straight in.
2. `booking.status` may also be `requested` (waiting for an answer) or `declined`.
3. `booking.request_expires_at`: when an unanswered request lapses.

The double-booking constraint (`booking_no_overlap`) is unchanged on purpose: a request does
not hold its slot, so several patients may ask for the same time and the desk chooses. Only
an approved booking (`booked`) takes the slot, and the constraint refuses a second one.

Revision ID: 0011
Revises: 0010
Create Date: 2026-11-16
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE availability_rule ADD COLUMN needs_approval boolean NOT NULL DEFAULT false;
ALTER TABLE availability_exception ADD COLUMN needs_approval boolean NOT NULL DEFAULT false;

ALTER TABLE booking DROP CONSTRAINT booking_status_check;
ALTER TABLE booking ADD CONSTRAINT booking_status_check CHECK (status IN (
    'held', 'requested', 'booked', 'confirmed', 'arrived', 'in_consult',
    'completed', 'cancelled', 'no_show', 'expired', 'released', 'declined'
));
ALTER TABLE booking ADD COLUMN request_expires_at timestamptz;
-- A request always says when it lapses.
ALTER TABLE booking ADD CONSTRAINT booking_request_expiry
    CHECK (status <> 'requested' OR request_expires_at IS NOT NULL);
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
