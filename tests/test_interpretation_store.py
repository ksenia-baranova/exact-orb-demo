"""Permanent SQLite result storage and component migration tests."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import sqlite3

import pytest

from exact_orb.interpretation.adapters.in_memory import InMemoryInterpretationStore
from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.contracts import InterpretationIdentity, SubjectRef, StartInterpretation
from exact_orb.interpretation.errors import StorageFailedError
from exact_orb.interpretation.service import InterpretationService
from exact_orb.interpretation.store import GenerationSnapshot, StoredInterpretation, WriteAbsentError

NOW = datetime(2026, 1, 2, tzinfo=timezone.utc)
V1 = "a" * 64
V2 = "b" * 64


def identity(chart="chart"):
    return InterpretationIdentity(chart_id=chart, request_type="natal_aspect",
                                subject_ref=SubjectRef.model_validate(
                                    {"from": "sun", "to": "jupiter", "type": "trine"}))


def record(text="original", chart="chart", op="op"):
    return StoredInterpretation(identity(chart), text, op, 1,
                                GenerationSnapshot("aspect", V1, "model", NOW, None, 0,
                                                   Decimal("0.000000000000000000123")), NOW)


def sql(path, statement, args=()):
    with sqlite3.connect(path) as c:
        c.execute("PRAGMA foreign_keys=ON")
        return c.execute(statement, args).fetchall()


def seed_prompt(path):
    sql(path, "INSERT INTO prompts VALUES ('aspect', 1)")
    for v in (V1, V2):
        sql(path, "INSERT INTO prompt_versions VALUES ('aspect', ?, 'recipe', 1)", (v,))


async def prepared(store, op="op", chart="chart"):
    await store.create_operation(op, identity(chart), "request", "run", NOW)
    await store.pin(op, "aspect", V1)
    await store.create_attempt(op, 1, "aspect", V1, "model", NOW)
    await store.record_attempt(op, 1, gateway_state="response", outcome="saved",
                               response_model="model", dispatched_at=NOW, received_at=NOW,
                               tokens_out=0, cost_usd=Decimal("0.000000000000000000123"))


def test_migration_reopen_constraints_and_lifetime(tmp_path):
    async def scenario():
        path = tmp_path / "test.db"
        sql(path, "CREATE TABLE schema_migrations(component TEXT, version INTEGER, PRIMARY KEY(component,version))")
        sql(path, "INSERT INTO schema_migrations VALUES ('session', 1)")
        with ThreadPoolExecutor() as pool:
            store = SqliteInterpretationStore(path, pool)
            await store.initialize()
            await store.initialize()
            assert sql(path, "SELECT component,version FROM schema_migrations ORDER BY component") == [
                ("admission", 1), ("interpretation", 1), ("prompt_registry", 1), ("session", 1)]
            seed_prompt(path)
            for statement in (
                "UPDATE prompt_versions SET recipe_text='changed'",
                "DELETE FROM prompt_versions",
                "INSERT OR REPLACE INTO prompt_versions SELECT * FROM prompt_versions",
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    sql(path, statement)
            await store.create_operation("op", identity(), "request", "run", NOW)
            with pytest.raises(StorageFailedError):
                await store.create_attempt("op", 1, "aspect", V1, "model", NOW)
            await store.pin("op", "aspect", V1)
            with pytest.raises(StorageFailedError):
                await store.pin("op", "aspect", V2)
            with pytest.raises(StorageFailedError):
                await store.create_attempt("op", 2, "aspect", V2, "model", NOW)
            await store.create_attempt("op", 1, "aspect", V1, "model", NOW)
            await store.record_attempt("op", 1, gateway_state="response", outcome="saved",
                                       response_model="model", dispatched_at=NOW, received_at=NOW,
                                       tokens_out=0, cost_usd=Decimal("0.000000000000000000123"))
            saved = await store.persist(record())
            assert saved == record()
            await prepared(store, "op2")
            assert await store.persist(record("replacement", op="op2")) == saved
            assert not await store.cancel("op", NOW)
            sql(path, "CREATE TABLE session_states(session_id TEXT PRIMARY KEY)")
            sql(path, "CREATE TABLE session_charts(session_id TEXT REFERENCES session_states ON DELETE CASCADE)")
            sql(path, "INSERT INTO session_states VALUES ('session')")
            sql(path, "INSERT INTO session_charts VALUES ('session')")
            sql(path, "DELETE FROM session_states")
            reopened = SqliteInterpretationStore(path, pool)
            await reopened.initialize()
            assert await reopened.lookup(identity()) == saved
            assert sql(path, "SELECT typeof(cost_usd),cost_usd FROM interpretation_attempts WHERE operation_id='op'") == [
                ("text", "0.000000000000000000123")]
            with pytest.raises(sqlite3.IntegrityError):
                sql(path, "UPDATE interpretations SET recipe_version=? WHERE source_operation_id='op'", (V2,))
            with pytest.raises(sqlite3.IntegrityError):
                sql(path, "UPDATE interpretation_attempts SET attempt_no=3 WHERE operation_id='op'")
            await prepared(store, "cancel")
            assert await store.cancel("cancel", NOW)
            assert await store.persist(record(op="cancel")) is None
            assert sql(path, "SELECT outcome FROM interpretation_attempts WHERE operation_id='cancel'") == [("saved",)]
    asyncio.run(scenario())


@pytest.mark.parametrize("mode", ["committed", "absent", "unreadable"])
def test_unknown_commit_recovery(tmp_path, mode):
    class FaultStore(SqliteInterpretationStore):
        fault = False

        def _commit(self, c):
            if self.fault:
                self.fault = False
                if mode != "absent":
                    c.commit()
                raise sqlite3.OperationalError("uncertain commit")
            super()._commit(c)

        def _lookup(self, key):
            if mode == "unreadable" and not self.fault:
                raise sqlite3.OperationalError("read failed")
            return super()._lookup(key)

    async def scenario():
        path = tmp_path / "test.db"
        with ThreadPoolExecutor() as pool:
            store = FaultStore(path, pool)
            await store.initialize()
            seed_prompt(path)
            await prepared(store)
            store.fault = True
            if mode == "committed":
                assert await store.persist(record()) == record()
            elif mode == "absent":
                with pytest.raises(WriteAbsentError):
                    await store.persist(record())
                assert sql(path, "SELECT outcome FROM interpretation_attempts") == [("saved",)]
            else:
                with pytest.raises(StorageFailedError):
                    await store.persist(record())
                assert sql(path, "SELECT text FROM interpretations") == [("original",)]
    asyncio.run(scenario())


def test_cache_hit_before_generation_and_no_prompt_sql(tmp_path):
    async def scenario():
        path = tmp_path / "test.db"
        statements = []

        class TracedStore(SqliteInterpretationStore):
            def _connect(self):
                c = super()._connect()
                c.set_trace_callback(statements.append)
                return c

        with ThreadPoolExecutor() as pool:
            store = TracedStore(path, pool)
            await store.initialize()
            seed_prompt(path)
            await prepared(store)
            await store.persist(record())
            statements.clear()

            async def forbidden(command):
                pytest.fail("generation, registry and admission must not be reached")

            # Validated start command, same canonical subject.
            command = StartInterpretation.model_validate({
                "command": "start", "request_id": "new", "run_id": "new-run",
                "chart_id": "chart", "request_type": "natal_aspect",
                "subject_ref": {"from": "sun", "to": "jupiter", "type": "trine"},
                "context": {"placements": [{"point": "sun", "sign": "Aries", "house": 1},
                                           {"point": "jupiter", "sign": "Leo", "house": None}],
                            "aspects": [{"from": "sun", "to": "jupiter", "type": "trine",
                                         "orb": 1.0, "category": "working"}], "configurations": []}})
            result = await InterpretationService(store, forbidden, forbidden).execute(command)
            assert result.text == "original" and result.metadata.recipe_version == V1
            assert len(statements) == 1
            assert "FROM interpretations" in statements[0]
            assert not any(word in statements[0] for word in ("prompt_versions", "admission", "operations"))
            assert sql(path, "SELECT count(*) FROM interpretation_operations") == [(1,)]
            assert sql(path, "SELECT count(*) FROM interpretation_attempts") == [(1,)]
            assert sql(path, "SELECT count(*) FROM admission_reservations") == [(0,)]
    asyncio.run(scenario())


def test_memory_first_writer_and_lookup():
    async def scenario():
        store = InMemoryInterpretationStore()
        assert await store.lookup(identity()) is None
        first = await store.persist(record())
        assert await store.persist(replace(first, text="later")) == first
        assert await store.lookup(identity()) == first
    asyncio.run(scenario())


def test_reject_incompatible_schema_and_early_read(tmp_path):
    async def scenario():
        path = tmp_path / "bad.db"
        with ThreadPoolExecutor() as pool:
            store = SqliteInterpretationStore(path, pool)
            with pytest.raises(StorageFailedError):
                await store.lookup(identity())
            sql(path, "CREATE TABLE schema_migrations(component TEXT, version TEXT)")
            with pytest.raises(StorageFailedError):
                await store.initialize()
    asyncio.run(scenario())
