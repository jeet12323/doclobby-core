"""MedCareCrew's WhatsApp screen: every clinic's setup in WATI (decision 0012).

Spans every org, so it runs only for a caller the route has checked is an admin. A clinic
with nothing recorded yet is listed with every step `todo`, so a clinic started with
`clinic.onboard` shows up at once. It never reads a token or a webhook secret.
"""

import uuid
from collections import defaultdict
from typing import Literal

from sqlalchemy import Connection, select

from packages.contracts.partner import PartnerSetup, PartnerSteps, PartnerTemplate
from packages.core import clinic_copy
from packages.db.schema import message_template, org, partner_setup, whatsapp_account

TemplateState = Literal["approved", "in_review", "rejected"]
_TEMPLATE: dict[str, TemplateState] = {
    "approved": "approved",
    "rejected": "rejected",
    "disabled": "rejected",
}


def setups(conn: Connection, *, exclude_org_id: uuid.UUID) -> list[PartnerSetup]:
    """Every clinic but MedCareCrew's own, newest first."""
    orgs = conn.execute(
        select(org.c.id, org.c.name, org.c.settings)
        .where(org.c.id != exclude_org_id)
        .order_by(org.c.created_at.desc())
    ).all()
    rows = {r.org_id: r for r in conn.execute(select(partner_setup)).all()}
    numbers = {
        r.org_id: r.phone_number_id
        for r in conn.execute(
            select(whatsapp_account.c.org_id, whatsapp_account.c.phone_number_id).order_by(
                whatsapp_account.c.updated_at
            )
        ).all()
    }  # the latest WATI number per clinic wins
    templates: dict[uuid.UUID, list[PartnerTemplate]] = defaultdict(list)
    for t in conn.execute(
        select(
            message_template.c.org_id, message_template.c.provider_name, message_template.c.status
        ).order_by(message_template.c.provider_name)
    ).all():
        templates[t.org_id].append(
            PartnerTemplate(name=t.provider_name, status=_TEMPLATE.get(t.status, "in_review"))
        )

    found: list[PartnerSetup] = []
    for o in orgs:
        row = rows.get(o.id)
        live = row is not None and row.live_at is not None
        found.append(
            PartnerSetup(
                org_id=o.id,
                clinic_name=o.name,
                city=(o.settings or {}).get("city") or "",
                number_display=row.number_display if row else None,
                steps=PartnerSteps.model_validate(row.steps if row else {}),
                templates=templates.get(o.id, []),
                waba_id=row.waba_id if row else None,
                phone_number_id=numbers.get(o.id) if live else None,
                chatbot_off=bool(row and row.chatbot_off),
                live=live,
                assistant_ready=not clinic_copy.missing(o.settings),
                assistant_missing=clinic_copy.missing(o.settings),
            )
        )
    return found
