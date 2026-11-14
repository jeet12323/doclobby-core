"""Sending email (task J2): the port, and the two senders that need no vendor.

Doclobby sends exactly two kinds of email, both to clinic staff and never to a patient: an
invite, and a six-digit sign-in code. That is a small enough surface that the choice of
service is a swap of one adapter, so the choice is not made here.

`EmailSender` is the port, like `MessagingProvider` for WhatsApp. Two implementations live
here because neither needs an account:

- `LoggingEmailSender` writes the subject and the recipient to the log and drops the body. It
  is what runs in development, and it is why a developer can sign in without an email service
  existing: the code is in the server's own log, where only they can read it.
- `NullEmailSender` accepts and discards, for tests that do not care.

The real adapter belongs in `apps/`, the composition root, once the founders pick a service
(see `docs/decisions/0010-email-provider.md`). Until then the API refuses to send rather than
pretending: `auth.code` says it sent nothing, and the sign-in screen says so plainly.

Rule 13: an address is written to the log only at DEBUG, and a code or an invite token never
is. The body never reaches the log at all.
"""

import logging
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger("doclobby.email")


class EmailError(Exception):
    """The service refused or could not be reached. `retryable` says whether to try again."""

    def __init__(self, message: str, *, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    body: str  # plain text; never logged


class EmailSender(Protocol):
    def send(self, email: Email) -> None:
        """Send one email, or raise EmailError."""
        ...


class LoggingEmailSender:
    """Development: the code lands in the server log instead of an inbox."""

    def __init__(self, *, show_body: bool = True) -> None:
        self._show_body = show_body

    def send(self, email: Email) -> None:
        if self._show_body:
            # Development only, and deliberately loud: this is the "inbox".
            log.warning("email.not_sent_development\n%s\n%s", email.subject, email.body)
        else:
            log.info("email.not_sent_development", extra={"subject": email.subject})


class NullEmailSender:
    """Accepts and discards. For tests, and for a clinic that has no email service yet."""

    def send(self, email: Email) -> None:
        return None


def invite_email(*, clinic: str, inviter: str | None, link: str) -> Email:
    who = f"{inviter} has" if inviter else "You have been"
    return Email(
        to="",  # filled by the caller, so the address is never built into the template
        subject=f"Join {clinic} on Doclobby",
        body=(
            f"{who} invited you to {clinic} on Doclobby.\n\n"
            f"Open this link to sign in:\n{link}\n\n"
            "The link works for seven days, and only for this email address.\n"
        ),
    )


def code_email(*, clinic: str | None, code: str) -> Email:
    where = f" to {clinic}" if clinic else ""
    return Email(
        to="",
        subject=f"Your Doclobby sign-in code: {code}",
        body=(
            f"Your code to sign in{where} is {code}.\n\n"
            "It works for 10 minutes and for one sign-in. "
            "If you did not ask for it, nobody has got in: ignore this email.\n"
        ),
    )
