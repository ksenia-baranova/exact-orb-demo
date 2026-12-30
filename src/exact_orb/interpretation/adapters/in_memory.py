"""In-process permanent-result store for tests and nonpersistent compositions."""

import asyncio

from ..contracts import InterpretationIdentity
from ..identity import canonical_subject_ref
from ..store import StoredInterpretation


def _key(identity: InterpretationIdentity) -> tuple[str, str, str]:
    return identity.chart_id, identity.request_type, canonical_subject_ref(identity)


class InMemoryInterpretationStore:
    """Atomic first-writer-wins storage for immutable result records."""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str, str], StoredInterpretation] = {}
        self._lock = asyncio.Lock()

    async def lookup(self, identity: InterpretationIdentity) -> StoredInterpretation | None:
        async with self._lock:
            return self._records.get(_key(identity))

    async def persist(self, record: StoredInterpretation) -> StoredInterpretation | None:
        async with self._lock:
            return self._records.setdefault(_key(record.identity), record)
