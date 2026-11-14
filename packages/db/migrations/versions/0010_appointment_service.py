"""Services under a visit type (decision 0011): Dressing or Injection under Procedure.

1. `appointment_service`: one row per service. It belongs to one visit type and has its own
   name and fee; its length and gap are the visit type's, so slots and the double-booking
   constraint are unchanged. A removed service is switched off (`active = false`), never
   deleted, because bookings point to it.
2. `booking.service_id` has been in the schema since 0001 and never set. It now points at
   the service through `(service_id, appointment_type_id)`, so the database refuses a booking
   whose service belongs to another visit type. A booking with no service still passes: a
   composite key with a null in it is not checked (MATCH SIMPLE).

Which bookings must name a service (a type with active services) is checked by `slot.hold`,
because it depends on other rows; everything above is enforced here.

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-15
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

ORG_SETTING = "NULLIF(current_setting('app.org_id', true), '')::uuid"

UPGRADE = f"""
CREATE TABLE appointment_service (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES org(id),
    appointment_type_id uuid NOT NULL REFERENCES appointment_type(id),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60),
    fee_amount numeric(10, 2) CHECK (fee_amount >= 0),
    sort_order integer NOT NULL DEFAULT 0,
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now(),
    -- The target of booking's composite key: a service together with its own visit type.
    CONSTRAINT appointment_service_id_type UNIQUE (id, appointment_type_id)
);
CREATE INDEX appointment_service_org ON appointment_service (org_id);
CREATE UNIQUE INDEX appointment_service_active_name
    ON appointment_service (appointment_type_id, lower(btrim(name))) WHERE active;
ALTER TABLE appointment_service ENABLE ROW LEVEL SECURITY;
CREATE POLICY appointment_service_org_isolation ON appointment_service
    USING (org_id = {ORG_SETTING}) WITH CHECK (org_id = {ORG_SETTING});

ALTER TABLE booking ADD CONSTRAINT booking_service_of_type
    FOREIGN KEY (service_id, appointment_type_id)
    REFERENCES appointment_service (id, appointment_type_id);
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
