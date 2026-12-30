"""Contracts for LLM prompt preparation."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class PromptBundle(BaseModel):
    """System and user prompt pair prepared from a recipe."""

    system: str
    user: str
    recipe_id: str
    model_config = ConfigDict(frozen=True)
