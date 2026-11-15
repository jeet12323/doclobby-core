"""API key commands (task A6): create (or rotate) and revoke an org's third-party key.

api_key.create returns the key once; the command bus never stores its response, because the
contract marks it returns_secret. Events carry the key's ID only, never the key or its hash.
"""

import uuid
from collections.abc import Iterable

from sqlalchemy import func, insert, select, update

from packages.contracts.commands import ApiKeyCreate, ApiKeyCreateResult, ApiKeyResult, ApiKeyRevoke
from packages.contracts.errors import ErrorCode
from packages.contracts.events import EventType
from packages.core.api_keys import active_key_id, hash_key, new_key
from packages.core.bus import CommandBus, CommandContext, CommandError
from packages.db.schema import mcp_connection


def register(bus: CommandBus) -> None:
    bus.register("api_key.create", api_key_create)
    bus.register("api_key.revoke", api_key_revoke)


def api_key_create(ctx: CommandContext, inp: ApiKeyCreate) -> ApiKeyCreateResult:
    """Issue the org's key. An active key is revoked in the same transaction (rotation)."""
    key, key_id, replaced = issue_key(ctx, inp.scopes)
    return ApiKeyCreateResult(key_id=key_id, key=key, replaced_key_id=replaced)


def issue_key(
    ctx: CommandContext, scopes: Iterable[str]
) -> tuple[str, uuid.UUID, uuid.UUID | None]:
    """A new active key (MCP link) for the org, revoking the one it replaces: one active key
    per org (migration 0003). Returns (key, key_id, replaced_key_id); only the hash is stored.
    Shared with `partner_setup.go_live`, which gives a clinic's agent its link."""
    replaced = active_key_id(ctx.conn, ctx.org_id)
    if replaced is not None:
        _revoke(ctx, replaced)

    key, key_id = new_key(), uuid.uuid4()
    ctx.conn.execute(
        insert(mcp_connection).values(
            id=key_id,
            org_id=ctx.org_id,
            public_id=f"key_{key_id.hex[:12]}",
            token_hash=hash_key(key),
            scopes=sorted(set(scopes)),
            status="active",
            created_by=ctx.actor.id,
            rotated_at=func.now() if replaced else None,
        )
    )
    ctx.emit(
        EventType.API_KEY_CREATED,
        "api_key",
        key_id,
        after={"scopes": sorted(set(scopes)), "replaced_key_id": replaced},
    )
    return key, key_id, replaced


def api_key_revoke(ctx: CommandContext, inp: ApiKeyRevoke) -> ApiKeyResult:
    status = ctx.conn.execute(
        select(mcp_connection.c.status)
        .where(mcp_connection.c.org_id == ctx.org_id, mcp_connection.c.id == inp.key_id)
        .with_for_update()
    ).scalar_one_or_none()
    if status is None:
        raise CommandError(ErrorCode.NOT_FOUND, "No such API key")
    if status != "active":
        raise CommandError(ErrorCode.INVALID_STATE, "The key is already revoked")
    _revoke(ctx, inp.key_id)
    return ApiKeyResult(key_id=inp.key_id, status="revoked")


def _revoke(ctx: CommandContext, key_id: uuid.UUID) -> None:
    ctx.conn.execute(
        update(mcp_connection)
        .where(mcp_connection.c.id == key_id)
        .values(status="revoked", revoked_at=func.now())
    )
    ctx.emit(EventType.API_KEY_REVOKED, "api_key", key_id, before={"status": "active"})
