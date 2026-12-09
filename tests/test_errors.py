"""Unit tests for the shared error-classification contract."""

from http import HTTPStatus

import pytest
from pydantic import BaseModel, ValidationError

from app.enum import FailureCode
from app.errors import (
    RequestNotFoundError,
    classify_exception,
    failure_output,
    failure_status,
)


class _M(BaseModel):
    x: int


def _validation_error() -> ValidationError:
    try:
        _M(x="not-an-int")
    except ValidationError as e:
        return e
    raise AssertionError("expected a ValidationError")


@pytest.mark.parametrize(
    "exc, code, status",
    [
        (RequestNotFoundError("x"), FailureCode.NOT_FOUND_ERROR, HTTPStatus.NOT_FOUND),
        (TimeoutError("x"), FailureCode.TIMEOUT_ERROR, HTTPStatus.GATEWAY_TIMEOUT),
        (ValueError("x"), FailureCode.VALIDATION_ERROR, HTTPStatus.BAD_REQUEST),
        (
            RuntimeError("x"),
            FailureCode.UNKNOWN_ERROR,
            HTTPStatus.INTERNAL_SERVER_ERROR,
        ),
    ],
)
def test_classify_exception(exc, code, status):
    got_code, got_status = classify_exception(exc)
    assert got_code == code
    assert got_status == status
    assert failure_status(exc) == int(status)


def test_validation_error_maps_to_422():
    code, status = classify_exception(_validation_error())
    assert code == FailureCode.VALIDATION_ERROR
    assert status == HTTPStatus.UNPROCESSABLE_ENTITY


def test_not_found_before_value_error():
    # RequestNotFoundError subclasses ValueError; it must classify as NOT_FOUND.
    assert isinstance(RequestNotFoundError("x"), ValueError)
    assert (
        classify_exception(RequestNotFoundError("x"))[0] == FailureCode.NOT_FOUND_ERROR
    )


def test_failure_output_shape():
    assert failure_output(ValueError("boom")) == {
        "error": "boom",
        "code": "validation_error",
    }
