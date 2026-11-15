"""The ID of a tapped option, found from what we sent (decision 0012).

Meta returns the ID we gave each button, list row and template quick reply. WATI cannot carry
those IDs, so a tap arrives as its text alone. The options we offered are still in the chat's
queued `whatsapp.send` rows (the outbox keeps them), so a tap's text is matched to the newest
offered option with that title. A reminder template's buttons are its own, in the order
Confirm, Reschedule, Cancel (`reminders.ACTIONS`).

A text that matches nothing returns None: the assistant reads it as the patient wrote it.
"""

import uuid
from collections.abc import Iterator, Mapping
from typing import Any

from sqlalchemy import Connection, select

from packages.contracts.events import Destination
from packages.core.commands.reminders import ACTIONS
from packages.db.schema import outbox

RECENT = 5  # options further back than this are not what the patient is answering


def option_id(
    conn: Connection, org_id: uuid.UUID, conversation_id: uuid.UUID, title: str
) -> str | None:
    wanted = _key(title)
    if not wanted:
        return None
    payloads = conn.execute(
        select(outbox.c.payload)
        .where(
            outbox.c.org_id == org_id,
            outbox.c.entity_id == conversation_id,
            outbox.c.destination == Destination.WHATSAPP_SEND,
        )
        .order_by(outbox.c.created_at.desc())
        .limit(RECENT)
    ).scalars()
    for payload in payloads:
        message = payload.get("message") if isinstance(payload, Mapping) else None
        if not isinstance(message, Mapping):
            continue
        for offered_id, offered_title in _options(message):
            if _key(offered_title) == wanted:
                return offered_id
    return None


def _options(message: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    kind = message.get("kind")
    if kind == "buttons":
        choices = [(b.get("id"), b.get("title")) for b in _maps(message.get("buttons"))]
    elif kind == "list":
        choices = [(r.get("id"), r.get("title")) for r in _maps(message.get("rows"))]
    elif kind == "template":
        payloads = message.get("quick_reply_payloads")
        titles = [title for _, title in ACTIONS]
        choices = list(zip(payloads if isinstance(payloads, list) else [], titles, strict=False))
    else:
        choices = []
    for offered_id, offered_title in choices:
        if isinstance(offered_id, str) and isinstance(offered_title, str):
            yield offered_id, offered_title


def _maps(value: object) -> list[Mapping[str, Any]]:
    return [v for v in value if isinstance(v, Mapping)] if isinstance(value, list) else []


def _key(text: str) -> str:
    return " ".join(text.casefold().split())
