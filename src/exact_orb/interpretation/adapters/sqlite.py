"""SQLite persistence. Connections and transactions are confined to executor threads."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
import sqlite3
from pathlib import Path
from typing import TypeVar

from ..contracts import InterpretationIdentity
from ..errors import StorageFailedError
from ..identity import canonical_subject_ref
from ..store import GenerationSnapshot, StoredInterpretation, WriteAbsentError
from .migrations import MIGRATIONS

T = TypeVar("T")
_log = logging.getLogger(__name__)
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_LEDGER = "CREATE TABLE IF NOT EXISTS schema_migrations (component TEXT, version INTEGER, PRIMARY KEY (component, version))"


def micros(value: datetime) -> int:
    if value.utcoffset() != timedelta(0):
        raise ValueError("UTC timestamp required")
    delta = value - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def decimal_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    if not value.is_finite() or value < 0:
        raise ValueError("invalid cost")
    return format(abs(value), "f")


def _key(identity: InterpretationIdentity) -> tuple[str, str, str]:
    return identity.chart_id, identity.request_type, canonical_subject_ref(identity)


def _normalized(sql: str) -> str:
    return " ".join(sql.strip().rstrip(";").split())


def _migrate(c: sqlite3.Connection) -> None:
    c.execute(_LEDGER)
    shape = [(r[1], r[2], r[3], r[5]) for r in c.execute("PRAGMA table_info(schema_migrations)")]
    if shape != [("component", "TEXT", 0, 1), ("version", "INTEGER", 0, 2)]:
        raise ValueError("incompatible ledger")
    for component, version, statements in MIGRATIONS:
        versions = [r[0] for r in c.execute(
            "SELECT version FROM schema_migrations WHERE component=? ORDER BY version", (component,),
        )]
        if versions not in ([], [version]):
            raise ValueError("incompatible migration version")
        for statement in statements:
            match = re.match(r"CREATE (TABLE|TRIGGER|INDEX) (\w+)", statement)
            if not match:
                raise ValueError("invalid migration")
            kind, name = match.groups()
            row = c.execute("SELECT sql FROM sqlite_schema WHERE type=? AND name=?",
                            (kind.lower(), name)).fetchone()
            if versions:
                if row is None or _normalized(row[0]) != _normalized(statement):
                    raise ValueError("incompatible schema")
            elif row is not None:
                raise ValueError("untracked schema")
        if not versions:
            for statement in statements:
                c.execute(statement)
            c.execute("INSERT INTO schema_migrations(component,version) VALUES (?,?)",
                      (component, version))


class SqliteInterpretationStore:
    """Open explicitly at startup; request methods never create or migrate schema."""

    def __init__(self, path: str | Path, executor: ThreadPoolExecutor):
        self.path = str(path)
        self.executor = executor

    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, isolation_level=None, timeout=5)
        c.execute("PRAGMA foreign_keys=ON")
        return c

    def _commit(self, c: sqlite3.Connection) -> None:
        c.commit()

    async def _run(self, fn: Callable[[], T]) -> T:
        return await asyncio.get_running_loop().run_in_executor(self.executor, fn)

    def _transaction(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        c = self._connect()
        try:
            c.execute("BEGIN IMMEDIATE")
            result = fn(c)
            self._commit(c)
            return result
        except BaseException:
            if c.in_transaction:
                c.rollback()
            raise
        finally:
            try:
                c.close()
            except sqlite3.Error:
                _log.warning("Interpretation connection close failed")

    async def initialize(self) -> None:
        try:
            await self._run(lambda: self._transaction(_migrate))
        except (sqlite3.Error, OSError, ValueError):
            raise StorageFailedError("Interpretation migration failed") from None

    def _lookup(self, identity: InterpretationIdentity) -> StoredInterpretation | None:
        c = self._connect()
        try:
            row = c.execute(
                """SELECT text,source_operation_id,source_attempt_no,prompt_id,recipe_version,
                model,generated_at_us,stored_at_us,tokens_in,tokens_out,cost_usd
                FROM interpretations WHERE chart_id=? AND request_type=? AND subject_ref=?""",
                _key(identity),
            ).fetchone()
            if row is None:
                return None
            text, op, attempt, prompt, version, model, generated, stored, ti, tout, cost = row
            return StoredInterpretation(identity, text, op, attempt, GenerationSnapshot(
                prompt, version, model, _EPOCH + timedelta(microseconds=generated), ti, tout,
                Decimal(cost) if cost is not None else None,
            ), _EPOCH + timedelta(microseconds=stored))
        finally:
            c.close()

    async def lookup(self, identity: InterpretationIdentity) -> StoredInterpretation | None:
        try:
            return await self._run(lambda: self._lookup(identity))
        except (sqlite3.Error, OSError, ValueError, ArithmeticError):
            raise StorageFailedError("Interpretation lookup failed") from None

    def _publish(self, record: StoredInterpretation) -> bool:
        def write(c: sqlite3.Connection) -> bool:
            op = c.execute(
                """SELECT chart_id,request_type,subject_ref,prompt_id,recipe_version,state
                FROM interpretation_operations WHERE operation_id=?""",
                (record.source_operation_id,),
            ).fetchone()
            if op is not None and op[5] == "cancelled":
                return False
            m = record.metadata
            if op is None or op[:5] != (*_key(record.identity), m.prompt_id, m.recipe_version):
                raise ValueError("operation mismatch")
            attempt = c.execute(
                """SELECT outcome,gateway_state,response_model,response_received_at_us,
                tokens_in,tokens_out,cost_usd FROM interpretation_attempts
                WHERE operation_id=? AND attempt_no=?""",
                (record.source_operation_id, record.source_attempt_no),
            ).fetchone()
            if op[5] != "active" or attempt is None or attempt[:2] != ("saved", "response"):
                raise ValueError("attempt is not confirmed")
            if (attempt[2:6] != (m.model, micros(m.generated_at), m.tokens_in, m.tokens_out)
                or (Decimal(attempt[6]) if attempt[6] is not None else None) != m.cost_usd):
                raise ValueError("attempt snapshot mismatch")
            c.execute(
                """INSERT INTO interpretations
                (chart_id,request_type,subject_ref,text,source_operation_id,source_attempt_no,
                 prompt_id,recipe_version,model,generated_at_us,stored_at_us,tokens_in,tokens_out,cost_usd)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(chart_id,request_type,subject_ref) DO NOTHING""",
                (*_key(record.identity), record.text, record.source_operation_id, record.source_attempt_no,
                 m.prompt_id, m.recipe_version, m.model, micros(m.generated_at), micros(record.stored_at),
                 m.tokens_in, m.tokens_out, decimal_text(m.cost_usd)),
            )
            c.execute("""UPDATE interpretation_operations SET state='ready',finished_at_us=?
                         WHERE operation_id=?""", (micros(record.stored_at), record.source_operation_id))
            return True

        return self._transaction(write)

    async def persist(self, record: StoredInterpretation) -> StoredInterpretation | None:
        _log.debug("interpretation_persist", extra={"operation_id": record.source_operation_id})
        # A failed transaction has been closed before the independent verification read.
        try:
            published = await self._run(lambda: self._publish(record))
        except (sqlite3.Error, OSError, ValueError):
            winner = await self.lookup(record.identity)
            if winner is not None:
                return winner
            raise WriteAbsentError("Publication absent after transaction") from None
        if not published:
            return None
        winner = await self.lookup(record.identity)
        if winner is None:
            raise StorageFailedError("Published interpretation missing")
        return winner

    async def create_operation(self, operation_id: str, identity: InterpretationIdentity,
                               request_id: str, run_id: str, created_at: datetime) -> None:
        await self._execute(
            """INSERT INTO interpretation_operations
            (operation_id,chart_id,request_type,subject_ref,initiator_request_id,run_id,state,created_at_us)
            VALUES (?,?,?,?,?,?,'active',?)""",
            (operation_id, *_key(identity), request_id, run_id, micros(created_at)),
        )

    async def pin(self, operation_id: str, prompt_id: str, version: str) -> None:
        await self._execute(
            "UPDATE interpretation_operations SET prompt_id=?,recipe_version=? WHERE operation_id=?",
            (prompt_id, version, operation_id), require_row=True,
        )

    async def create_attempt(self, operation_id: str, number: int, prompt_id: str, version: str,
                             model: str, created_at: datetime) -> None:
        await self._execute(
            """INSERT INTO interpretation_attempts
            (operation_id,attempt_no,prompt_id,recipe_version,requested_model,max_tokens,
             gateway_state,outcome,created_at_us) VALUES (?,?,?,?,?,3000,'not_dispatched','pending',?)""",
            (operation_id, number, prompt_id, version, model, micros(created_at)),
        )

    async def record_attempt(self, operation_id: str, number: int, *, gateway_state: str,
                             outcome: str, response_model: str | None = None,
                             dispatched_at: datetime | None = None, received_at: datetime | None = None,
                             tokens_in: int | None = None, tokens_out: int | None = None,
                             cost_usd: Decimal | None = None) -> None:
        await self._execute(
            """UPDATE interpretation_attempts SET gateway_state=?,outcome=?,response_model=?,
            dispatched_at_us=?,response_received_at_us=?,tokens_in=?,tokens_out=?,cost_usd=?
            WHERE operation_id=? AND attempt_no=?""",
            (gateway_state, outcome, response_model,
             micros(dispatched_at) if dispatched_at is not None else None,
             micros(received_at) if received_at is not None else None,
             tokens_in, tokens_out, decimal_text(cost_usd), operation_id, number), require_row=True,
        )

    async def cancel(self, operation_id: str, at: datetime) -> bool:
        return await self._execute(
            """UPDATE interpretation_operations SET state='cancelled',finished_at_us=?
            WHERE operation_id=? AND state='active'""", (micros(at), operation_id),
        ) == 1

    async def _execute(self, sql: str, args: tuple, *, require_row: bool = False) -> int:
        def write(c: sqlite3.Connection) -> int:
            count = c.execute(sql, args).rowcount
            if require_row and count != 1:
                raise ValueError("missing row")
            return count
        try:
            return await self._run(lambda: self._transaction(write))
        except (sqlite3.Error, OSError, ValueError):
            raise StorageFailedError("Interpretation storage failed") from None
