"""Interpretation planning and prompt preparation contracts."""

from typing import TYPE_CHECKING

from .contracts import (
    AspectContext,
    AspectFact,
    CancelInterpretation,
    CancelledInterpretation,
    ConfigurationFact,
    GenerationMetadata,
    InactiveInterpretation,
    InterpretationCommand,
    InterpretationIdentity,
    InterpretationPort,
    Placement,
    ReadyInterpretation,
    StartInterpretation,
    SubjectRef,
    parse_interpretation_command,
)
from .errors import (
    AdmissionDeniedError,
    GenerationFailedError,
    InterpretationError,
    InvalidRequestError,
    OutputRejectedError,
    RecipeUnavailableError,
    StorageFailedError,
)
from .identity import canonical_subject_ref, chart_id, interpretation_identity
from .prompt_registry import (
    DuplicatePromptRecipeError,
    InvalidPromptRecipeError,
    PromptRegistry,
    UnknownPromptRecipeError,
)
from .types import PromptBundle

if TYPE_CHECKING:
    from .prompt_builder import PromptBuilder
    from .selectors import DataSelector


def __getattr__(name: str) -> object:
    # The legacy planning interfaces import agent tools. Keep those imports
    # outside the pure interpretation contract import path.
    if name == "PromptBuilder":
        from .prompt_builder import PromptBuilder

        return PromptBuilder
    if name == "DataSelector":
        from .selectors import DataSelector

        return DataSelector
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "AdmissionDeniedError",
    "AspectContext",
    "AspectFact",
    "CancelInterpretation",
    "CancelledInterpretation",
    "ConfigurationFact",
    "DataSelector",
    "DuplicatePromptRecipeError",
    "InvalidPromptRecipeError",
    "GenerationFailedError",
    "GenerationMetadata",
    "InactiveInterpretation",
    "InterpretationCommand",
    "InterpretationError",
    "InterpretationIdentity",
    "InterpretationPort",
    "InvalidRequestError",
    "OutputRejectedError",
    "Placement",
    "PromptBuilder",
    "PromptBundle",
    "PromptRegistry",
    "ReadyInterpretation",
    "RecipeUnavailableError",
    "StartInterpretation",
    "StorageFailedError",
    "SubjectRef",
    "UnknownPromptRecipeError",
    "canonical_subject_ref",
    "chart_id",
    "interpretation_identity",
    "parse_interpretation_command",
]
