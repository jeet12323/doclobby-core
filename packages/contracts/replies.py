"""The agent's channel-neutral reply, and the facts a renderer prints (decision 0002).

The model writes `Reply.text` and picks blocks. Blocks point at facts by reference (`s3` is
the third slot the tools returned), and the agent builds `Facts` from tool results. A
renderer for each channel turns a Reply and its Facts into that channel's messages, so
every time, fee, and booking status the patient sees comes from a tool result, never from
the model (AGENTS.md rule 5).

Tap IDs: a renderer gives each button or list row the ID `<action>:<ref>` (for example
`pick:s3` or `confirm:h1`), and the channel echoes it back on the patient's next message.
"""

import re
from decimal import Decimal
from typing import Annotated, Literal, get_args

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from packages.contracts.commands import BookingStatus

REF_PATTERN = r"^[a-z]\d{1,3}$"
Ref = Annotated[str, Field(pattern=REF_PATTERN)]

NoticeKind = Literal["consent", "emergency", "directions"]
BookingAction = Literal["confirm", "cancel", "reschedule"]
TapAction = Literal["pick", "confirm", "change", "cancel", "reschedule"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- Reply: what the model chooses ------------------------------------------------------


class OptionsBlock(_Model):
    """Choices for the patient to tap: services, slots, patients on this number, or bookings.
    All references in one block are of the same kind."""

    kind: Literal["options"] = "options"
    refs: list[Ref] = Field(min_length=1, max_length=10)


class HoldBlock(_Model):
    """A held slot, with Confirm and Pick another."""

    kind: Literal["hold"] = "hold"
    ref: Ref


class BookingBlock(_Model):
    """One booking's service, doctor, time, and status, with optional action buttons."""

    kind: Literal["booking"] = "booking"
    ref: Ref
    actions: list[BookingAction] = Field(default_factory=list, max_length=3)


class NoticeBlock(_Model):
    """The clinic's own text, printed word for word."""

    kind: Literal["notice"] = "notice"
    notice: NoticeKind


ReplyBlock = Annotated[
    OptionsBlock | HoldBlock | BookingBlock | NoticeBlock,
    Field(discriminator="kind"),
]


class Reply(_Model):
    """One turn's answer. `text` is in the patient's language and never states a time, fee,
    or booking status: those appear only through blocks."""

    text: str = Field(min_length=1, max_length=1000)
    blocks: list[ReplyBlock] = Field(default_factory=list, max_length=3)


# --- Facts: what the tools returned -----------------------------------------------------


class ServiceFact(_Model):
    kind: Literal["service"] = "service"
    name: str
    duration_min: int
    fee_amount: Decimal | None


class SlotFact(_Model):
    kind: Literal["slot"] = "slot"
    starts_at: AwareDatetime
    host_name: str


class ClientFact(_Model):
    kind: Literal["client"] = "client"
    full_name: str


class BookingFact(_Model):
    kind: Literal["booking"] = "booking"
    service_name: str
    host_name: str
    starts_at: AwareDatetime
    status: BookingStatus


class HoldFact(_Model):
    kind: Literal["hold"] = "hold"
    service_name: str
    host_name: str
    starts_at: AwareDatetime
    expires_at: AwareDatetime


Fact = Annotated[
    ServiceFact | SlotFact | ClientFact | BookingFact | HoldFact,
    Field(discriminator="kind"),
]


class Facts(_Model):
    """Everything a renderer may print for one reply."""

    timezone: str
    currency: str = "INR"
    items: dict[str, Fact] = Field(default_factory=dict)
    notices: dict[NoticeKind, str] = Field(default_factory=dict)


# --- Tap IDs ----------------------------------------------------------------------------

_REF = re.compile(REF_PATTERN)
_TAP_ACTIONS: dict[str, TapAction] = {action: action for action in get_args(TapAction)}


def is_ref(value: str) -> bool:
    return _REF.fullmatch(value) is not None


def tap_id(action: TapAction, ref: str) -> str:
    return f"{action}:{ref}"


def parse_tap(reply_id: str | None) -> tuple[TapAction, str] | None:
    """The action and reference in a tap ID, or None if it is not one of ours."""
    if not reply_id:
        return None
    name, _, ref = reply_id.partition(":")
    action = _TAP_ACTIONS.get(name)
    if action is None or not is_ref(ref):
        return None
    return action, ref
