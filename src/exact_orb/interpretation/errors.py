"""Typed failures exposed by the interpretation port."""

from typing import ClassVar, Literal

ErrorCode = Literal[
    "invalid_request", "recipe_unavailable", "admission_denied",
    "generation_failed", "output_rejected", "storage_failed",
]


class InterpretationError(Exception):
    """Base port error. Messages must not contain raw provider or storage errors."""

    code: ClassVar[ErrorCode]


class InvalidRequestError(InterpretationError):
    code = "invalid_request"


class RecipeUnavailableError(InterpretationError):
    code = "recipe_unavailable"


class AdmissionDeniedError(InterpretationError):
    code = "admission_denied"


class GenerationFailedError(InterpretationError):
    code = "generation_failed"


class OutputRejectedError(InterpretationError):
    code = "output_rejected"


class StorageFailedError(InterpretationError):
    code = "storage_failed"
