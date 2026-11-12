"""The org API key for third-party platforms: at most one active per org.

Our own agent no longer uses a link token; it sends a signed runtime context. Third-party
platforms (hosted voice agents) send their org's API key instead. mcp_connection from 0001
already holds what a key needs (org_id, the SHA-256 token_hash, status, scopes, RLS), so it
becomes the API key table rather than adding a new one.

- A unique partial index allows one active key per org. Rotation is one command that revokes
  the old key and creates the new one in the same transaction.
- `revoked_at` records when a key stopped working.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-12
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

UPGRADE = """
ALTER TABLE mcp_connection ADD COLUMN revoked_at timestamptz;
ALTER TABLE mcp_connection ADD CONSTRAINT mcp_connection_revoked_when_revoked
    CHECK ((status = 'revoked') = (revoked_at IS NOT NULL));
CREATE UNIQUE INDEX mcp_connection_one_active_per_org
    ON mcp_connection (org_id) WHERE status = 'active';
COMMENT ON TABLE mcp_connection IS
    'Org API keys for third-party MCP callers. Only the SHA-256 hash of a key is stored.';
"""


def upgrade() -> None:
    op.execute(UPGRADE)


def downgrade() -> None:
    raise NotImplementedError("Migrations are forward-only")
