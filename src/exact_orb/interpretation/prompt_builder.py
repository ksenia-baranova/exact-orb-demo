"""Base prompt builder interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
import json
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from exact_orb.intent.types import InterpretationPlan
    from .contracts import StartInterpretation

from .prompt_registry import PromptRegistry
from .types import PromptBundle


class PromptBuilder(ABC):
    """Build a prompt bundle from a plan and selected evidence."""

    @abstractmethod
    def build(
        self,
        plan: InterpretationPlan,
        evidence: dict[str, Any],
    ) -> PromptBundle:
        """Build a prompt bundle for the LLM gateway."""

        raise NotImplementedError


class AspectPromptBuilder:
    """Build from the pinned recipe and already validated caller facts."""

    def __init__(self, registry: PromptRegistry):
        self.registry = registry

    def build(self, request: StartInterpretation) -> PromptBundle:
        recipe, parts = self.registry.get(request.request_type)
        context = request.context.model_dump(mode="json", by_alias=True)
        evidence = {key: context[key] for key in recipe.evidence}
        evidence["subject_ref"] = request.subject_ref.model_dump(mode="json", by_alias=True)
        return PromptBundle(
            system="\n".join(part.body for part in parts) + "\n" + recipe.body,
            user=json.dumps(evidence, ensure_ascii=False, sort_keys=True, allow_nan=False),
            recipe_id=recipe.pair.prompt_id,
        )
