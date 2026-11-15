"""A clinic's WhatsApp through the partner, WATI (decision 0012).

Commands, both MedCareCrew's (`admin`), both run in the clinic they name:

- `partner_setup.record`: a setup step's state, done by hand in WATI and recorded here, with
  what that step found out (the number, the WhatsApp account ID).
- `partner_setup.go_live`: the clinic's agent answers its number. It takes the clinic's WATI
  endpoint and token, and returns the webhook path once.

Read, admins only:
    GET /v1/admin/whatsapp   -> list[PartnerSetup]   every clinic, with its setup
"""

from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr

from packages.contracts.commands import Model

PartnerStep = Literal[
    "number", "account", "display_name", "profile", "business_verification", "templates",
    "connect",
]  # fmt: skip
PartnerStepState = Literal["todo", "waiting", "in_review", "done"]
PARTNER_STEPS: tuple[PartnerStep, ...] = (
    "number", "account", "display_name", "profile", "business_verification", "templates",
    "connect",
)  # fmt: skip
# Going live needs these done first: without them there is no number to answer.
GO_LIVE_NEEDS: tuple[PartnerStep, ...] = ("number", "account")
PARTNER = "WATI"
E164 = r"^\+[1-9]\d{6,14}$"


class PartnerSetupRecord(Model):
    """One step's state. `connect` is not recorded: going live sets it."""

    org_id: UUID
    step: PartnerStep
    state: PartnerStepState
    # What the step found out, saved with it when given.
    number_display: str | None = Field(default=None, pattern=E164)  # with `number`
    waba_id: str | None = Field(default=None, min_length=1, max_length=40)  # with `account`
    chatbot_off: bool | None = None  # WATI's own chatbot is off, so only ours answers


class PartnerSetupResult(Model):
    org_id: UUID


class PartnerGoLive(Model):
    """The clinic's WATI account, as WATI's dashboard shows it under API Docs.

    The token is write-only: it is stored encrypted and never read back.
    """

    org_id: UUID
    api_base_url: str = Field(pattern=r"^https://[^\s/]+(/[^\s]*)?$", max_length=300)
    api_token: SecretStr = Field(min_length=10, max_length=4000)
    channel_phone_e164: str = Field(pattern=E164)  # the clinic's WhatsApp number in WATI
    locale: str = "en"


class PartnerGoLiveResult(Model):
    org_id: UUID
    agent_instance_id: UUID
    # Paste `{public address}{webhook_path}` into WATI's webhook settings. Shown once: it is
    # the webhook's credential, and only its hash is stored.
    webhook_path: str


class PartnerTemplate(Model):
    name: str
    status: Literal["approved", "in_review", "rejected"]


class PartnerSteps(Model):
    number: PartnerStepState = "todo"
    account: PartnerStepState = "todo"
    display_name: PartnerStepState = "todo"
    profile: PartnerStepState = "todo"
    business_verification: PartnerStepState = "todo"
    templates: PartnerStepState = "todo"
    connect: PartnerStepState = "todo"


class PartnerSetup(Model):
    """One clinic's setup, for screen 21. A clinic with nothing recorded is all `todo`."""

    org_id: UUID
    clinic_name: str
    city: str
    partner: str = PARTNER
    number_display: str | None
    steps: PartnerSteps
    templates: list[PartnerTemplate]
    waba_id: str | None
    phone_number_id: str | None  # the number the clinic's agent answers, once live
    chatbot_off: bool
    live: bool
    # The clinic has written its assistant's copy; going live needs it.
    assistant_ready: bool = False
    assistant_missing: list[str] = []
