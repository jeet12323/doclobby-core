"""Error codes every command and API caller can rely on."""

from enum import StrEnum


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    NOT_FOUND = "NOT_FOUND"
    UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
    SLOT_TAKEN = "SLOT_TAKEN"
    SLOT_UNAVAILABLE = "SLOT_UNAVAILABLE"
    HOLD_EXPIRED = "HOLD_EXPIRED"
    INVALID_STATE = "INVALID_STATE"
    VERSION_CONFLICT = "VERSION_CONFLICT"
    IDEMPOTENCY_MISMATCH = "IDEMPOTENCY_MISMATCH"
    # More than 24 hours since the patient wrote, so free text is not allowed any more and
    # only an approved template may go out (rule 10). The desk sees this one, not the patient.
    WINDOW_CLOSED = "WINDOW_CLOSED"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.UNKNOWN_COMMAND: 404,
    ErrorCode.SLOT_TAKEN: 409,
    ErrorCode.SLOT_UNAVAILABLE: 409,
    ErrorCode.HOLD_EXPIRED: 409,
    ErrorCode.INVALID_STATE: 409,
    ErrorCode.VERSION_CONFLICT: 409,
    ErrorCode.IDEMPOTENCY_MISMATCH: 409,
    ErrorCode.WINDOW_CLOSED: 409,
}
