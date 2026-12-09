"""Shared error classification for the MCP tool and REST surfaces.

Turns an exception into a machine-readable failure so callers can tell a
permanent failure (stop retrying) from a transient one, and so REST clients get
a meaningful HTTP status instead of a blanket 400. Both surfaces build their
failure body from :func:`failure_output`, keeping the contract identical.
"""

from http import HTTPStatus

from pydantic import ValidationError

from app.enum import FailureCode


class RequestNotFoundError(ValueError):
    """Raised when a request id does not exist (or belongs to another provider).

    Subclasses ``ValueError`` so the retry decorator treats it as fatal (a
    missing request will never appear by polling) while still being mapped to a
    dedicated ``NOT_FOUND_ERROR`` / HTTP 404 by :func:`classify_exception`.
    """


def classify_exception(exc: BaseException) -> tuple[FailureCode, int]:
    """Map an exception to its ``(FailureCode, HTTP status code)``.

    Order matters: more specific subclasses are checked before their bases
    (``RequestNotFoundError`` before ``ValueError``).
    """
    if isinstance(exc, TimeoutError):
        return FailureCode.TIMEOUT_ERROR, HTTPStatus.GATEWAY_TIMEOUT
    if isinstance(exc, RequestNotFoundError):
        return FailureCode.NOT_FOUND_ERROR, HTTPStatus.NOT_FOUND
    if isinstance(exc, ValidationError):
        return FailureCode.VALIDATION_ERROR, HTTPStatus.UNPROCESSABLE_ENTITY
    if isinstance(exc, ValueError):
        return FailureCode.VALIDATION_ERROR, HTTPStatus.BAD_REQUEST
    return FailureCode.UNKNOWN_ERROR, HTTPStatus.INTERNAL_SERVER_ERROR


def failure_output(exc: BaseException) -> dict:
    """Build the structured failure body shared by both surfaces."""
    code, _ = classify_exception(exc)
    return {"error": str(exc), "code": code.value}


def failure_status(exc: BaseException) -> int:
    """Return the HTTP status code for an exception."""
    _, status = classify_exception(exc)
    return int(status)
