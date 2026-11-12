"""The WhatsApp number belongs to the clinic, not an agent (decision 0005, issue #14).

- `whatsapp_number` maps Meta's phone_number_id to its org and the agent that answers a new
  message first. It has no row-level security: the webhook must find the org before it knows
  the org. It holds IDs only, never patient data. This is the one exception to rule 8.
- Every number on agent_instance is copied over, with that agent as the entry agent.
- `conversation.phone_number_id` records which clinic number a chat is on, backfilled from
  the conversation's agent.
- `agent_instance.whatsapp_phone_number_id` is dropped.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-13
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

UPGRADE = """
CREATE TABLE whatsapp_number (
    phone_number_id text PRIMARY KEY,
    org_id uuid NOT NULL REFERENCES org(id),
    entry_agent_instance_id uuid NOT NULL REFERENCES agent_instance(id),
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX whatsapp_number_org ON whatsapp_number (org_id);
COMMENT ON TABLE whatsapp_number IS
    'IDs only. No RLS: the webhook reads it before any org is set (decision 0005).';

INSERT INTO whatsapp_number (phone_number_id, org_id, entry_agent_instance_id)
SELECT whatsapp_phone_number_id, org_id, id FROM agent_instance
WHERE whatsapp_phone_number_id IS NOT NULL;

ALTER TABLE conversation
    ADD COLUMN phone_number_id text REFERENCES whatsapp_number(phone_number_id);
UPDATE conversation c SET phone_number_id = a.whatsapp_phone_number_id
FROM agent_instance a
WHERE c.agent_instance_id = a.id AND a.whatsapp_phone_number_id IS NOT NULL;

ALTER TABLE agent_instance DROP COLUMN whatsapp_phone_number_id;
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
