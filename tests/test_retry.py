"""Unit tests for RetryWithExponentialBackoff classification & bounds."""

import asyncio

import pytest
from pydantic import BaseModel, ValidationError
from structlog.testing import capture_logs

from app.errors import RequestNotFoundError
from app.util import RetryWithExponentialBackoff


def _fast(**kw) -> RetryWithExponentialBackoff:
    # Zero delays keep the tests instant; a generous duration avoids the
    # decorator's time-budget guard tripping first.
    params = dict(
        max_total_duration_seconds=30,
        max_attempts=3,
        initial_delay_seconds=0,
        max_delay_seconds=0,
        exponential_base=2.0,
    )
    params.update(kw)
    return RetryWithExponentialBackoff(**params)


async def test_success_runs_once():
    calls = []

    @_fast()
    async def f():
        calls.append(1)
        return "ok"

    assert await f() == "ok"
    assert len(calls) == 1


async def test_retries_then_succeeds():
    calls = []

    @_fast()
    async def f():
        calls.append(1)
        if len(calls) < 3:
            raise RuntimeError("transient")
        return "done"

    assert await f() == "done"
    assert len(calls) == 3


async def test_retryable_exhausts_and_reraises():
    calls = []

    @_fast(max_attempts=3)
    async def f():
        calls.append(1)
        raise RuntimeError("always")

    with pytest.raises(RuntimeError):
        await f()
    assert len(calls) == 3


@pytest.mark.parametrize("exc_type", [ValueError, TimeoutError])
async def test_fatal_exceptions_are_not_retried(exc_type):
    calls = []

    @_fast()
    async def f():
        calls.append(1)
        raise exc_type("fatal")

    with pytest.raises(exc_type):
        await f()
    assert len(calls) == 1  # fatal -> no retry


async def test_request_not_found_is_fatal():
    calls = []

    @_fast()
    async def f():
        calls.append(1)
        raise RequestNotFoundError("missing")

    with pytest.raises(RequestNotFoundError):
        await f()
    assert len(calls) == 1


async def test_pydantic_validation_error_is_fatal():
    class Model(BaseModel):
        n: int

    calls = []

    @_fast()
    async def f():
        calls.append(1)
        Model(n="not a number")

    with pytest.raises(ValidationError):
        await f()
    assert len(calls) == 1


async def test_backoff_delays_grow_exponentially_up_to_the_cap():
    @_fast(
        max_attempts=5,
        initial_delay_seconds=0.01,
        max_delay_seconds=0.03,
        exponential_base=2.0,
    )
    async def f():
        raise RuntimeError("transient")

    with capture_logs() as logs, pytest.raises(RuntimeError):
        await f()
    delays = [
        e["delay_seconds"] for e in logs if e["event"] == "Attempt failed, retrying"
    ]
    assert delays == pytest.approx([0.01, 0.02, 0.03, 0.03])


async def test_no_attempt_starts_without_budget():
    calls = []

    @_fast(max_total_duration_seconds=1)
    async def f():
        calls.append(1)

    with pytest.raises(TimeoutError, match="maximum total duration"):
        await f()
    assert calls == []


async def test_attempt_is_cut_off_when_budget_runs_out():
    calls = []

    @_fast(max_total_duration_seconds=1.2)
    async def f():
        calls.append(1)
        await asyncio.sleep(5)

    with pytest.raises(TimeoutError):
        await f()
    assert len(calls) == 1  # TimeoutError is fatal -> no retry


async def test_cancellation_is_not_retried():
    calls = []
    started = asyncio.Event()

    @_fast()
    async def f():
        calls.append(1)
        started.set()
        await asyncio.sleep(5)

    task = asyncio.create_task(f())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(calls) == 1
