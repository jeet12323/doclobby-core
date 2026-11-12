"""Which clinic, and which agent, a WhatsApp number belongs to (decision 0005).

The WhatsApp number is the clinic's, not an agent's: one number can front several agents.
`whatsapp_number` maps Meta's `phone_number_id` to its org and the agent that answers first;
the agent handling a chat after that is `conversation.agent_instance_id`.

`whatsapp_number` is the one table without row-level security (an exception to rule 8):
the webhook must find the org before it knows the org. It holds IDs only, never patient data.

Table (Track A migration):
    whatsapp_number(
        phone_number_id         text PRIMARY KEY,         -- Meta's ID for the clinic's number
        org_id                  uuid NOT NULL REFERENCES org(id),
        entry_agent_instance_id uuid NOT NULL REFERENCES agent_instance(id),
        created_at              timestamptz NOT NULL DEFAULT now()
    )
"""

from typing import Protocol
from uuid import UUID

from packages.contracts.commands import Model


class WhatsAppRoute(Model):
    phone_number_id: str
    org_id: UUID
    entry_agent_instance_id: UUID  # the agent that answers a new message on this number


class WhatsAppRouter(Protocol):
    def __call__(self, phone_number_id: str) -> WhatsAppRoute | None:
        """The route for a clinic's number, or None when no clinic owns it. One primary-key
        read on `whatsapp_number`, with no org set."""
        ...
