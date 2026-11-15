"""The clinic's own words for its WhatsApp assistant, and whether they are complete.

Stored in `org.settings` (decision 0002): `consent_notice` and `consent_version`,
`emergency_message`, `directions`, and `agent.playbook`. The assistant reads them every turn
through `get_clinic_info`, so they must come from the clinic, finished:

- Complete means every one is written and none still holds a `<<fill in: ...>>` marker. The
  owner's setup checklist and `partner_setup.go_live` both use `missing`, so a clinic whose
  assistant has nothing to say cannot be put in front of patients.
- `org.update_profile` refuses a marker, and gives a changed consent notice a new version
  itself (`consent_version_for`), so patients are asked to agree to the words they read.
"""

import hashlib
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, select

from packages.contracts.reads_assistant import AssistantCopy, ClinicAssistant
from packages.db.schema import org

FILL_IN = re.compile(r"<<\s*fill in", re.IGNORECASE)
# What the assistant needs, in the order the screen shows them.
REQUIRED: tuple[tuple[str, str], ...] = (
    ("consent_notice", "consent notice"),
    ("emergency_message", "emergency message"),
    ("directions", "directions"),
    ("playbook", "playbook"),
)


def fields(settings: Mapping[str, Any] | None) -> dict[str, str]:
    """The clinic's copy as plain text, empty where nothing is written."""
    settings = settings or {}
    agent = settings.get("agent")
    playbook = agent.get("playbook") if isinstance(agent, Mapping) else None
    found = {
        "consent_notice": settings.get("consent_notice"),
        "emergency_message": settings.get("emergency_message"),
        "directions": settings.get("directions"),
        "playbook": playbook,
    }
    return {key: value.strip() if isinstance(value, str) else "" for key, value in found.items()}


def missing(settings: Mapping[str, Any] | None) -> list[str]:
    """What is still to write, by its plain name. Empty when the copy is complete."""
    copy = fields(settings)
    return [label for key, label in REQUIRED if not copy[key] or FILL_IN.search(copy[key])]


def unfinished(changes: Mapping[str, Any]) -> list[str]:
    """Keys of incoming settings that still hold a `<<fill in` marker."""
    found: list[str] = []
    for key, value in changes.items():
        if isinstance(value, str) and FILL_IN.search(value):
            found.append(key)
        elif isinstance(value, Mapping):
            found += [f"{key}.{inner}" for inner in unfinished(value)]
    return found


def consent_version_for(notice: str, now: datetime) -> str:
    """A new version for new consent words: the date, and a short hash of the text."""
    digest = hashlib.sha256(notice.strip().encode()).hexdigest()[:6]
    return f"clinic-{now:%Y%m%d}-{digest}"


def assistant(conn: Connection, org_id: Any, template: AssistantCopy) -> ClinicAssistant:
    """The owner's screen: the copy today, what is missing, and the draft to start from."""
    settings = conn.execute(select(org.c.settings).where(org.c.id == org_id)).scalar_one()
    gaps = missing(settings)
    return ClinicAssistant(
        current=AssistantCopy(**fields(settings)),
        consent_version=str((settings or {}).get("consent_version") or ""),
        missing=gaps,
        ready=not gaps,
        template=template,
    )
