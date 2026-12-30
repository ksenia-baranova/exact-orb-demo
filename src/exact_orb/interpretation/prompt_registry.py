"""Startup-only registry of validated, version-pinned prompt recipes."""

from collections.abc import Mapping
import logging
from types import MappingProxyType
from typing import Protocol

from .errors import RecipeUnavailableError
from .recipes import PromptPair, Recipe

_log = logging.getLogger(__name__)


class UnknownPromptRecipeError(RecipeUnavailableError):
    """The request type has no configured recipe."""


class PromptStore(Protocol):
    async def read_selected(self, pairs: tuple[PromptPair, ...]) -> tuple[
        tuple[Recipe, tuple[Recipe, ...]], ...
    ]: ...


class PromptRegistry:
    """A complete immutable snapshot; construct through the startup loader."""

    def __init__(self, recipes: Mapping[str, tuple[Recipe, tuple[Recipe, ...]]]):
        self._recipes = MappingProxyType(dict(recipes))

    def get(self, request_type: str) -> tuple[Recipe, tuple[Recipe, ...]]:
        try:
            return self._recipes[request_type]
        except KeyError:
            raise UnknownPromptRecipeError("Prompt recipe unavailable") from None

    @classmethod
    async def load(cls, store: PromptStore, config: Mapping[str, PromptPair]) -> "PromptRegistry":
        entries = tuple(config.items())
        if not entries or any(k != "natal_aspect" or p.prompt_id != "natal_aspect" for k, p in entries):
            raise RecipeUnavailableError("Invalid prompt registry configuration")
        loaded = await store.read_selected(tuple(p for _, p in entries))
        return cls({key: value for (key, _), value in zip(entries, loaded, strict=True)})


async def build_prompt_registry(store: PromptStore, config: Mapping[str, PromptPair]) -> PromptRegistry:
    """Composition root for startup. No registry is returned on a failed load."""
    outcome = "error"
    try:
        registry = await PromptRegistry.load(store, config)
        outcome = "success"
        return registry
    finally:
        _log.info("prompt_registry_load", extra={"initiator": "composition_root",
                  "recipient": "prompt_registry", "prompt_pairs": tuple(
                      (p.prompt_id, p.recipe_version) for p in config.values()), "outcome": outcome})
