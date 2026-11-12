"""Org API keys for third-party MCP callers: make, hash, and look up (rule 14).

A key is shown once, when api_key.create runs. Only its SHA-256 hash is stored, so a database
leak does not leak working keys. A key has 256 bits of randomness, so a fast hash is enough;
there is nothing to brute-force.
"""

import hashlib
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import Connection, func, select, update

from packages.db.schema import mcp_connection

PREFIX = "dlb_"  # lets secret scanners and support staff recognise a Doclobby key


@dataclass(frozen=True)
class KeyMatch:
    key_id: uuid.UUID
    org_id: uuid.UUID
    scopes: tuple[str, ...]


def new_key() -> str:
    return PREFIX + secrets.token_urlsafe(32)


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def find_active_key(conn: Connection, key: str) -> KeyMatch | None:
    """The active key matching `key`, and its org; None for unknown or revoked keys.

    Runs before the org is known, so it reads across orgs: call it only to authenticate a
    request (A11), then run everything else inside that org. Records when the key was last used.
    """
    if not key.startswith(PREFIX) or len(key) > 200:
        return None
    row = conn.execute(
        update(mcp_connection)
        .where(mcp_connection.c.token_hash == hash_key(key), mcp_connection.c.status == "active")
        .values(last_used_at=func.now())
        .returning(mcp_connection.c.id, mcp_connection.c.org_id, mcp_connection.c.scopes)
    ).first()
    return None if row is None else KeyMatch(row.id, row.org_id, tuple(row.scopes))


def active_key_id(conn: Connection, org_id: uuid.UUID) -> uuid.UUID | None:
    key_id: uuid.UUID | None = conn.execute(
        select(mcp_connection.c.id)
        .where(mcp_connection.c.org_id == org_id, mcp_connection.c.status == "active")
        .with_for_update()
    ).scalar_one_or_none()
    return key_id
