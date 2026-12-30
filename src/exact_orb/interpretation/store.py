"""Persistence contracts for permanent interpretations and generation accounting."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from .contracts import GenerationMetadata, InterpretationIdentity, ReadyInterpretation


@dataclass(frozen=True)
class GenerationSnapshot:
    prompt_id: str
    recipe_version: str
    model: str
    generated_at: datetime
    tokens_in: int | None
    tokens_out: int | None
    cost_usd: Decimal | None

    def ready_metadata(self) -> GenerationMetadata:
        return GenerationMetadata(
            prompt_id=self.prompt_id, recipe_version=self.recipe_version,
            model=self.model, generated_at=self.generated_at,
            tokens_in=self.tokens_in, tokens_out=self.tokens_out,
            cost_usd=float(self.cost_usd) if self.cost_usd is not None else None,
        )


@dataclass(frozen=True)
class StoredInterpretation:
    identity: InterpretationIdentity
    text: str
    source_operation_id: str
    source_attempt_no: int
    metadata: GenerationSnapshot
    stored_at: datetime

    def ready(self) -> ReadyInterpretation:
        return ReadyInterpretation(
            state="ready", identity=self.identity, text=self.text,
            metadata=self.metadata.ready_metadata(),
        )


class WriteAbsentError(Exception):
    """Publication failed and a fresh read confirmed the key is absent."""


class InterpretationStore(Protocol):
    async def lookup(self, identity: InterpretationIdentity) -> StoredInterpretation | None: ...

    async def persist(
        self, record: StoredInterpretation,
    ) -> StoredInterpretation | None:
        """Return the stored winner, or None when cancellation won."""
        ...
