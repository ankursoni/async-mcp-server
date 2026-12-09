"""Shared helpers: logging set-up, time, dynamic methods and the retry policy."""

import asyncio
import logging
import time
from datetime import datetime, timezone
from functools import wraps

import structlog
from structlog import get_logger
from tenacity import (
    AsyncRetrying,
    RetryCallState,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.config import get_config

config = get_config()


def configure_global_logging_level(is_debug_mode: bool, is_json_format: bool) -> None:
    """Configure structlog for the whole process (first call wins).

    Every event carries its level, an ISO timestamp, the calling module,
    function and line, and any context bound with ``structlog.contextvars``.
    Output is JSON for log shippers or coloured console text for local runs.
    """
    renderer = (
        structlog.processors.JSONRenderer()
        if is_json_format
        else structlog.dev.ConsoleRenderer()
    )
    callsite = structlog.processors.CallsiteParameterAdder(
        parameters={
            structlog.processors.CallsiteParameter.MODULE,
            structlog.processors.CallsiteParameter.FUNC_NAME,
            structlog.processors.CallsiteParameter.LINENO,
        }
    )
    structlog.configure_once(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            callsite,
            structlog.processors.StackInfoRenderer(),
            structlog.dev.set_exc_info,
            structlog.processors.TimeStamper(fmt="iso"),
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.DEBUG if is_debug_mode else logging.INFO
        ),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
    get_logger().info(
        "Configured logging", is_debug_mode=is_debug_mode, is_json_format=is_json_format
    )


def now_utc() -> datetime:
    """Datetime now in UTC."""

    return datetime.now(timezone.utc)


def is_callable(obj: object, method: str) -> bool:
    """Check if method is callable in object"""
    return hasattr(obj, method) and callable(getattr(obj, method))


def extend_method(cls, name: str | None = None) -> callable:
    """Attach ``func`` to ``cls`` as a method, unless ``cls`` already has one.

    ``name`` sets the method name (default: the function's own name), so several
    module-level implementations can share one method name without shadowing
    each other.
    """

    def decorator(func: callable) -> callable:
        method_name = name or func.__name__
        if not hasattr(cls, method_name):
            setattr(cls, method_name, func)
        return func

    return decorator


# Errors that retrying cannot fix: bad input (pydantic's ValidationError is a
# ValueError, as is RequestNotFoundError) and an exhausted time budget.
FATAL_ERRORS = (ValueError, TimeoutError)

# An attempt is only started if more than this many seconds of budget remain.
DEADLINE_GRACE_SECONDS = 1


def _is_retryable(error: BaseException) -> bool:
    # Exception only: cancellation (a BaseException) must never be retried.
    return isinstance(error, Exception) and not isinstance(error, FATAL_ERRORS)


class RetryWithExponentialBackoff:
    """Retry an async function with exponential backoff, on top of tenacity.

    - Delay after failed attempt *n* (1-based):
      ``min(initial_delay_seconds * exponential_base ** (n - 1), max_delay_seconds)``.
    - Stops after ``max_attempts`` and re-raises the last error.
    - ``FATAL_ERRORS`` are raised at once, never retried.
    - ``max_total_duration_seconds`` is a hard budget across all attempts and
      sleeps: each attempt is cut off when the budget runs out, and no attempt
      starts with ``DEADLINE_GRACE_SECONDS`` or less left (``TimeoutError``).
    """

    def __init__(
        self,
        max_total_duration_seconds: int = config.retry_max_total_duration_seconds,
        max_attempts: int = config.retry_max_attempts,
        initial_delay_seconds: int = config.retry_initial_delay_seconds,
        max_delay_seconds: int = config.retry_max_delay_seconds,
        exponential_base: float = config.retry_exponential_base,
    ):
        self.max_total_duration_seconds = max_total_duration_seconds
        self.max_attempts = max_attempts
        self.initial_delay_seconds = initial_delay_seconds
        self.max_delay_seconds = max_delay_seconds
        self.exponential_base = exponential_base

    def __call__(self, func: callable) -> callable:
        @wraps(func)
        async def wrapper(*args, **kwargs):
            logger = get_logger().bind(
                func_name=func.__name__,
                max_attempts=self.max_attempts,
                max_total_duration_seconds=self.max_total_duration_seconds,
            )
            deadline = time.monotonic() + self.max_total_duration_seconds

            async def attempt():
                remaining = deadline - time.monotonic()
                if remaining <= DEADLINE_GRACE_SECONDS:
                    raise TimeoutError(
                        "Exceeded maximum total duration of "
                        f"{self.max_total_duration_seconds} seconds"
                    )
                return await asyncio.wait_for(func(*args, **kwargs), timeout=remaining)

            def log_retry(state: RetryCallState) -> None:
                logger.warning(
                    "Attempt failed, retrying",
                    attempt=state.attempt_number,
                    delay_seconds=state.next_action.sleep,
                    error=str(state.outcome.exception()),
                )

            retrying = AsyncRetrying(
                stop=stop_after_attempt(self.max_attempts),
                wait=wait_exponential(
                    multiplier=self.initial_delay_seconds,
                    exp_base=self.exponential_base,
                    max=self.max_delay_seconds,
                ),
                retry=retry_if_exception(_is_retryable),
                before_sleep=log_retry,
                reraise=True,
            )
            try:
                return await retrying(attempt)
            except FATAL_ERRORS as error:
                logger.error("Fatal error, not retrying", error=str(error))
                raise
            except Exception as error:
                logger.error("All attempts failed", error=str(error))
                raise

        return wrapper
