"""Command bus: the only way to change domain state (rules 2, 3, 9 and the ACID rules).

Every command runs in one transaction that holds its state change, its events, its outbox
rows, and its idempotency record. If any part fails, nothing is written. Handlers register
by name against the contracts in packages/contracts/commands.py; the bus never changes for
a new command.
"""

import hashlib
import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import Connection, Engine, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from packages.contracts.commands import ActorType, Channel, Model
from packages.contracts.errors import ErrorCode
from packages.contracts.registry import COMMANDS, CommandContract
from packages.db.schema import command_log, event, outbox

log = logging.getLogger(__name__)

# SQLSTATEs the bus maps or retries.
_EXCLUSION_VIOLATION = "23P01"
_RETRYABLE = frozenset({"40001", "40P01"})  # serialization failure, deadlock
_MAX_ATTEMPTS = 3

# Commands that create their org get a deterministic org ID from the idempotency key, so a
# retried org.create finds its own command_log row instead of creating a second org.
_ORG_NAMESPACE = uuid.UUID("6f1c2a52-58a4-4d3c-9c6e-2f0d3a0b7e11")


@dataclass(frozen=True)
class Actor:
    """Who runs a command. Built from authentication, never from the request body."""

    type: ActorType
    channel: Channel
    org_id: uuid.UUID | None
    id: uuid.UUID | None = None
    # Agents act for one contact, taken from the verified runtime context (rule 14). Commands
    # refuse an agent's access to any client or booking outside this contact.
    contact_id: uuid.UUID | None = None

    @property
    def for_one_patient(self) -> bool:
        """Limited to `contact_id`'s rows: an agent always, and any actor that carries one,
        such as the assistant's guards acting as `system` (decision 0013)."""
        return self.type == "agent" or self.contact_id is not None

    def require_patient_if_system(self) -> None:
        """`system` may act on a patient's visit or number only for one patient: a guard
        carrying the conversation's verified contact. A job with no patient behind it may not
        cancel visits or opt numbers out (decision 0013)."""
        if self.type == "system" and self.contact_id is None:
            raise CommandError(ErrorCode.FORBIDDEN, "The system acts here only for one patient")


class CommandError(Exception):
    """A refusal every caller can map to an HTTP status through errors.HTTP_STATUS."""

    def __init__(
        self, code: ErrorCode, message: str = "", details: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message or code.value)
        self.code = code
        self.message = message or code.value
        self.details: dict[str, Any] = dict(details or {})


@dataclass
class CommandContext:
    """What a handler gets: the open transaction, the actor, and ways to record effects."""

    conn: Connection
    actor: Actor
    org_id: uuid.UUID
    command_id: uuid.UUID
    command_name: str
    events: list[uuid.UUID] = field(default_factory=list)

    def emit(
        self,
        type: str,
        entity_type: str,
        entity_id: uuid.UUID | None,
        *,
        before: Mapping[str, Any] | None = None,
        after: Mapping[str, Any] | None = None,
    ) -> uuid.UUID:
        """Append an event. Carry IDs and changed fields only, never names or message text."""
        event_id = uuid.uuid4()
        self.conn.execute(
            event.insert().values(
                id=event_id,
                org_id=self.org_id,
                actor_type=self.actor.type,
                actor_id=self.actor.id,
                channel=self.actor.channel,
                type=type,
                entity_type=entity_type,
                entity_id=entity_id,
                before=_jsonable(before),
                after=_jsonable(after),
                command_id=self.command_id,
            )
        )
        self.events.append(event_id)
        return event_id

    def enqueue(
        self,
        destination: str,
        payload: BaseModel,
        *,
        event_id: uuid.UUID | None = None,
        entity_id: uuid.UUID | None = None,
        dedupe_key: str | None = None,
        available_at: datetime | None = None,
    ) -> bool:
        """Add an outbox row, sent after commit. Returns False if `dedupe_key` already exists."""
        values: dict[str, Any] = {
            "id": uuid.uuid4(),
            "org_id": self.org_id,
            "event_id": event_id,
            "destination": destination,
            "payload": payload.model_dump(mode="json"),
            "entity_id": entity_id,
            "dedupe_key": dedupe_key,
        }
        if available_at is not None:
            values["available_at"] = available_at
        stmt = insert(outbox).values(**values)
        if dedupe_key is not None:
            stmt = stmt.on_conflict_do_nothing(index_elements=[outbox.c.dedupe_key])
        return self.conn.execute(stmt.returning(outbox.c.id)).first() is not None


Handler = Callable[[CommandContext, Any], Model]


# The only actors that may name the org a command runs in, instead of taking it from their
# session: MedCareCrew staff, for the clinics they look after. Never an agent (rule 14).
_ORG_NAMING_ACTORS = frozenset({"admin"})


@dataclass(frozen=True)
class _Registration:
    contract: CommandContract
    handler: Handler
    creates_org: bool
    org_from_input: bool = False


class CommandBus:
    def __init__(self, engine: Engine, contracts: Mapping[str, CommandContract] = COMMANDS) -> None:
        self._engine = engine
        self._contracts = contracts
        self._handlers: dict[str, _Registration] = {}

    def register(
        self,
        name: str,
        handler: Handler,
        *,
        creates_org: bool = False,
        org_from_input: bool = False,
    ) -> None:
        """`org_from_input`: run in the input's `org_id`, not the caller's. Admin-only commands."""
        contract = self._contracts.get(name)
        if contract is None:
            raise ValueError(f"No contract for command {name!r}; add it to contracts first")
        if name in self._handlers:
            raise ValueError(f"Command {name!r} already has a handler")
        if org_from_input and (
            creates_org
            or not contract.allowed <= _ORG_NAMING_ACTORS
            or "org_id" not in contract.input.model_fields
        ):
            raise ValueError(f"{name!r} may not take its org from its input")
        self._handlers[name] = _Registration(contract, handler, creates_org, org_from_input)

    def handles(
        self, name: str, *, creates_org: bool = False, org_from_input: bool = False
    ) -> Callable[[Handler], Handler]:
        """Decorator form of `register`."""

        def wrap(handler: Handler) -> Handler:
            self.register(name, handler, creates_org=creates_org, org_from_input=org_from_input)
            return handler

        return wrap

    def execute(
        self,
        actor: Actor,
        name: str,
        payload: Mapping[str, Any] | BaseModel,
        *,
        idempotency_key: str,
    ) -> Model:
        registration = self._handlers.get(name)
        if registration is None:
            raise CommandError(ErrorCode.UNKNOWN_COMMAND, f"Unknown command {name!r}")
        contract = registration.contract
        if actor.type not in contract.allowed:
            raise CommandError(ErrorCode.FORBIDDEN, f"{actor.type} may not run {name}")
        if not idempotency_key or len(idempotency_key) > 200:
            raise CommandError(ErrorCode.VALIDATION_ERROR, "Idempotency key is required")

        command_input = _validate(contract, payload)
        org_id = _org_for(actor, name, idempotency_key, registration, command_input)
        request_hash = _request_hash(name, command_input)

        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                return self._run(
                    registration, actor, org_id, name, command_input, idempotency_key, request_hash
                )
            except DBAPIError as exc:
                sqlstate = getattr(exc.orig, "sqlstate", None)
                if sqlstate == _EXCLUSION_VIOLATION:
                    raise CommandError(ErrorCode.SLOT_TAKEN, "That time was just taken") from exc
                if sqlstate in _RETRYABLE and attempt < _MAX_ATTEMPTS:
                    log.warning("command.retry", extra={"command": name, "attempt": attempt})
                    continue
                raise
        raise AssertionError("unreachable")

    def _run(
        self,
        registration: _Registration,
        actor: Actor,
        org_id: uuid.UUID,
        name: str,
        command_input: Model,
        idempotency_key: str,
        request_hash: str,
    ) -> Model:
        contract = registration.contract
        command_id = uuid.uuid4()
        with self._engine.begin() as conn:
            conn.execute(
                text("SELECT set_config('app.org_id', :org_id, true)"), {"org_id": str(org_id)}
            )
            # Claiming the key first makes a concurrent duplicate wait on this row until we
            # commit, then read our response instead of running twice.
            claimed = conn.execute(
                insert(command_log)
                .values(
                    org_id=org_id,
                    idempotency_key=idempotency_key,
                    command_name=name,
                    request_hash=request_hash,
                    command_id=command_id,
                )
                .on_conflict_do_nothing()
                .returning(command_log.c.command_id)
            ).first()
            if claimed is None:
                return _replay(conn, contract, org_id, name, idempotency_key, request_hash)

            ctx = CommandContext(conn, actor, org_id, command_id, name)
            result = registration.handler(ctx, command_input)
            if not isinstance(result, contract.output):
                raise TypeError(
                    f"{name} returned {type(result).__name__}, expected {contract.output.__name__}"
                )
            if not contract.returns_secret:
                conn.execute(
                    update(command_log)
                    .where(
                        command_log.c.org_id == org_id,
                        command_log.c.idempotency_key == idempotency_key,
                    )
                    .values(response=result.model_dump(mode="json"))
                )
        log.info(
            "command.ok",
            extra={"command": name, "command_id": str(command_id), "org_id": str(org_id)},
        )
        return result


def _validate(contract: CommandContract, payload: Mapping[str, Any] | BaseModel) -> Model:
    data = payload.model_dump() if isinstance(payload, BaseModel) else payload
    try:
        return contract.input.model_validate(data)
    except ValidationError as exc:
        # include_input=False keeps names, phone numbers, and message text out of errors.
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        raise CommandError(
            ErrorCode.VALIDATION_ERROR,
            f"Invalid command input: {_first_problem(errors)}",
            {"errors": errors},
        ) from exc


def _first_problem(errors: list[Any]) -> str:
    """The first error, said plainly: where it is and what is wrong, never the value sent."""
    first = errors[0]
    problem = str(first.get("msg", "")).removeprefix("Value error, ")
    where = ".".join(str(part) for part in first.get("loc", ()))
    return f"{where}: {problem}" if where else problem


def _org_for(
    actor: Actor,
    name: str,
    idempotency_key: str,
    registration: _Registration,
    command_input: Model,
) -> uuid.UUID:
    if registration.creates_org:
        return uuid.uuid5(_ORG_NAMESPACE, f"{name}:{idempotency_key}")
    if registration.org_from_input:
        # Checked at registration: only admin-only commands get here, and the contract already
        # refused anyone else. The handler checks the org exists.
        named: uuid.UUID = getattr(command_input, "org_id")  # noqa: B009
        return named
    if actor.org_id is None:
        raise CommandError(ErrorCode.FORBIDDEN, f"{name} needs an org")
    return actor.org_id


def _request_hash(name: str, command_input: Model) -> str:
    body = json.dumps(command_input.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{name}\n{body}".encode()).hexdigest()


def _replay(
    conn: Connection,
    contract: CommandContract,
    org_id: uuid.UUID,
    name: str,
    idempotency_key: str,
    request_hash: str,
) -> Model:
    row = conn.execute(
        select(
            command_log.c.command_name, command_log.c.request_hash, command_log.c.response
        ).where(
            command_log.c.org_id == org_id,
            command_log.c.idempotency_key == idempotency_key,
        )
    ).one()
    if row.command_name != name or row.request_hash != request_hash:
        raise CommandError(
            ErrorCode.IDEMPOTENCY_MISMATCH, "This idempotency key was used for another request"
        )
    if row.response is None:
        # Only commands that return a one-time secret leave no stored response.
        raise CommandError(
            ErrorCode.INVALID_STATE, f"{name} already ran; its one-time secret is not shown again"
        )
    return contract.output.model_validate(row.response)


def _jsonable(value: Mapping[str, Any] | None) -> Any:
    if value is None:
        return None
    return json.loads(json.dumps(value, default=str))
