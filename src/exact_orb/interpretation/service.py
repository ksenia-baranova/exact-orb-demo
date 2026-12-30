"""Cache-first entry point. Generation is supplied by the generation coordinator."""

import logging
from collections.abc import Awaitable, Callable
from typing import overload

from .contracts import (
    CancelInterpretation, CancelledInterpretation, InactiveInterpretation,
    ReadyInterpretation, StartInterpretation,
)
from .identity import interpretation_identity
from .store import InterpretationStore

_log = logging.getLogger(__name__)


class InterpretationService:
    def __init__(
        self,
        store: InterpretationStore,
        generate: Callable[[StartInterpretation], Awaitable[ReadyInterpretation | CancelledInterpretation]],
        cancel: Callable[[CancelInterpretation], Awaitable[CancelledInterpretation | InactiveInterpretation]],
    ) -> None:
        self._store = store
        self._generate = generate
        self._cancel = cancel

    @overload
    async def execute(
        self, command: StartInterpretation,
    ) -> ReadyInterpretation | CancelledInterpretation: ...

    @overload
    async def execute(
        self, command: CancelInterpretation,
    ) -> CancelledInterpretation | InactiveInterpretation: ...

    async def execute(
        self, command: StartInterpretation | CancelInterpretation,
    ) -> ReadyInterpretation | CancelledInterpretation | InactiveInterpretation:
        if isinstance(command, CancelInterpretation):
            return await self._cancel(command)
        return await self._start(command)

    async def _start(
        self, command: StartInterpretation,
    ) -> ReadyInterpretation | CancelledInterpretation:
        identity = interpretation_identity(command)
        _log.debug("interpretation_lookup", extra={"run_id": command.run_id})
        record = await self._store.lookup(identity)
        if record is not None:
            return record.ready()
        return await self._generate(command)
