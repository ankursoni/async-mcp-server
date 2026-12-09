"""Module for enumerations."""

from enum import StrEnum, auto


class SourceType(StrEnum):
    """Class for storing source type enumeration."""

    LOCAL = auto()
    TRADEME_CO_NZ = auto()


class ProcessStatus(StrEnum):
    """Class for storing process related status."""

    NOT_STARTED = auto()
    STARTED = auto()
    VALIDATION_COMPLETED = auto()
    INFERENCE_COMPLETED = auto()
    # failure statuses
    VALIDATION_FAILED = auto()
    INFERENCE_FAILED = auto()
    TIMEOUT = auto()


class TaskType(StrEnum):
    """Class for storing task type."""

    VALIDATE = auto()
    INFERENCE = auto()
    POST_PROCESS = auto()


class FailureCode(StrEnum):
    """Machine-readable failure codes returned to callers.

    These let a client distinguish a permanent failure (stop retrying) from a
    transient one, and let the REST surface map failures to HTTP statuses.
    """

    UNKNOWN_ERROR = auto()
    VALIDATION_ERROR = auto()
    NOT_FOUND_ERROR = auto()
    TIMEOUT_ERROR = auto()
    INFERENCE_PROVIDER_ERROR = auto()
