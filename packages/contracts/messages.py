"""Channel-neutral message shapes shared by the WhatsApp adapter, the flow, and the worker.

Field limits mirror the WhatsApp Cloud API so a message that validates here can be sent.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


InboundKind = Literal["text", "button", "list", "unsupported"]


class InboundMessage(_Model):
    """One patient message after webhook signature verification and parsing."""

    provider_message_id: str
    phone_number_id: str
    from_phone_e164: str = Field(pattern=r"^\+[1-9]\d{6,14}$")
    kind: InboundKind
    text: str | None = Field(default=None, max_length=4096)
    reply_id: str | None = Field(default=None, max_length=256)


class Button(_Model):
    id: str = Field(min_length=1, max_length=256)
    title: str = Field(min_length=1, max_length=20)


class ListRow(_Model):
    id: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=24)
    description: str | None = Field(default=None, max_length=72)


class TextMessage(_Model):
    kind: Literal["text"] = "text"
    body: str = Field(min_length=1, max_length=4096)


class ButtonsMessage(_Model):
    kind: Literal["buttons"] = "buttons"
    body: str = Field(min_length=1, max_length=1024)
    buttons: list[Button] = Field(min_length=1, max_length=3)


class ListMessage(_Model):
    kind: Literal["list"] = "list"
    body: str = Field(min_length=1, max_length=1024)
    button: str = Field(min_length=1, max_length=20)
    section_title: str = Field(default="Options", min_length=1, max_length=24)
    rows: list[ListRow] = Field(min_length=1, max_length=10)


class TemplateMessage(_Model):
    """An approved template. Variables must never carry diagnosis, procedure, or intake data."""

    kind: Literal["template"] = "template"
    name: str
    language: str
    body_params: list[str] = Field(default_factory=list)
    quick_reply_payloads: list[str] = Field(default_factory=list, max_length=3)


OutboundMessage = Annotated[
    TextMessage | ButtonsMessage | ListMessage | TemplateMessage,
    Field(discriminator="kind"),
]
