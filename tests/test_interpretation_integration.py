"""09-A integration of published recipes, startup snapshots and stored hits."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
import sqlite3

import pytest

from exact_orb.interpretation.adapters.prompt_store import SqlitePromptStore
from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.contracts import parse_interpretation_command
from exact_orb.interpretation.errors import StorageFailedError
from exact_orb.interpretation.identity import interpretation_identity
from exact_orb.interpretation.prompt_builder import AspectPromptBuilder
from exact_orb.interpretation.prompt_registry import build_prompt_registry
from exact_orb.interpretation.recipes import PromptPair, natal_aspect_recipes, version_of
from exact_orb.interpretation.service import InterpretationService
from exact_orb.interpretation.store import GenerationSnapshot, StoredInterpretation


def command():
    return parse_interpretation_command({
        "command": "start", "request_id": "request", "run_id": "run",
        "request_type": "natal_aspect", "chart_id": "chart",
        "subject_ref": {"from": "sun", "to": "jupiter", "type": "trine"},
        "context": {
            "placements": [{"point": "sun", "sign": "Aries", "house": 1},
                           {"point": "jupiter", "sign": "Leo", "house": None}],
            "aspects": [{"from": "sun", "to": "jupiter", "type": "trine",
                         "orb": 1.0, "category": "working"}],
            "configurations": [],
        },
    })


async def test_reopened_registry_and_ready_hit_keep_original_version(tmp_path, caplog):
    statements = []

    class TracedStore(SqliteInterpretationStore):
        def _connect(self):
            connection = super()._connect()
            connection.set_trace_callback(statements.append)
            return connection

    async def forbidden(_):
        pytest.fail("A stored hit must not enter generation or cancellation")

    caplog.set_level(logging.INFO, logger="exact_orb.interpretation")
    path = tmp_path / "integration.db"
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    with ThreadPoolExecutor() as pool:
        db = TracedStore(path, pool)
        await db.initialize()
        publisher = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            await publisher.publish(pair, text)
        v1, text = recipes[-1]
        old = await build_prompt_registry(publisher, {"natal_aspect": v1})
        request = command()
        original_bundle = AspectPromptBuilder(old).build(request)
        identity = interpretation_identity(request)
        await db.create_operation("op", identity, "request", "run", now)
        await db.pin("op", v1.prompt_id, v1.recipe_version)
        await db.create_attempt("op", 1, v1.prompt_id, v1.recipe_version, "model", now)
        await db.record_attempt("op", 1, gateway_state="response", outcome="saved",
                                response_model="model", dispatched_at=now, received_at=now,
                                tokens_out=0)
        record = StoredInterpretation(identity, "original text", "op", 1,
                                      GenerationSnapshot(v1.prompt_id, v1.recipe_version,
                                                         "model", now, None, 0, None), now)
        assert await db.persist(record) == record
        changed = text.replace("Целевой объём", "Рекомендуемый объём")
        v2 = PromptPair(v1.prompt_id, version_of(changed))
        await publisher.publish(v2, changed)
        assert AspectPromptBuilder(old).build(request) == original_bundle

        reopened = TracedStore(path, pool)
        await reopened.initialize()
        new = await build_prompt_registry(SqlitePromptStore(reopened), {"natal_aspect": v2})
        assert new.get("natal_aspect")[0].pair == v2
        assert AspectPromptBuilder(new).build(request).system != original_bundle.system
        statements.clear()
        caplog.clear()
        result = await InterpretationService(reopened, forbidden, forbidden).execute(request)
        assert result == record.ready()
        assert result.metadata.recipe_version == v1.recipe_version
        assert len(statements) == 1 and "FROM interpretations" in statements[0]
        events = [r for r in caplog.records if r.name.startswith("exact_orb.interpretation")]
        assert [(r.message, r.outcome) for r in events] == [
            ("interpretation_lookup", "hit"), ("interpretation_result", "ready")]
        assert all(r.run_id == "run" and r.request_id == "request" for r in events)
        assert all("original text" not in repr(r.__dict__) for r in events)
        with sqlite3.connect(path) as connection:
            assert connection.execute("SELECT count(*) FROM interpretation_operations").fetchone() == (1,)
            assert connection.execute("SELECT count(*) FROM interpretation_attempts").fetchone() == (1,)
            assert connection.execute("SELECT count(*) FROM admission_reservations").fetchone() == (0,)


async def test_lookup_failure_is_logged_and_does_not_generate(tmp_path, caplog):
    async def forbidden(_):
        pytest.fail("Storage failure must not become a cache miss")

    caplog.set_level(logging.INFO, logger="exact_orb.interpretation")
    with ThreadPoolExecutor() as pool:
        db = SqliteInterpretationStore(tmp_path / "uninitialized.db", pool)
        with pytest.raises(StorageFailedError):
            await InterpretationService(db, forbidden, forbidden).execute(command())
    events = [r for r in caplog.records if r.name.startswith("exact_orb.interpretation")]
    assert [(r.message, r.outcome) for r in events] == [("interpretation_lookup", "error")]
