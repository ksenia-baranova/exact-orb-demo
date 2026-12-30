"""Publication and startup boundary events for the 09-A component profile."""

from concurrent.futures import ThreadPoolExecutor
import json
import logging
import sqlite3

import pytest

from exact_orb.interpretation.adapters.prompt_store import SqlitePromptStore
from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.errors import RecipeUnavailableError
from exact_orb.interpretation.prompt_registry import build_prompt_registry
from exact_orb.interpretation.recipes import PromptPair, natal_aspect_recipes, version_of


async def test_publication_and_startup_events_have_order_outcome_and_no_payload(tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="exact_orb.interpretation")
    with ThreadPoolExecutor() as pool:
        db = SqliteInterpretationStore(tmp_path / "events.db", pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            await store.publish(pair, text)
        pair, text = recipes[-1]
        caplog.clear()
        await store.publish(pair, text)
        with pytest.raises(RecipeUnavailableError):
            await store.publish(pair, text + " ")
        registry = await build_prompt_registry(store, {"natal_aspect": pair})
        missing = PromptPair(pair.prompt_id, version_of("missing"))
        with pytest.raises(RecipeUnavailableError):
            await build_prompt_registry(store, {"natal_aspect": missing})
        registry.get("natal_aspect")

    events = [r for r in caplog.records if r.name.startswith("exact_orb.interpretation")]
    assert [(r.message, r.outcome) for r in events] == [
        ("prompt_version_publish", "success"),
        ("prompt_version_publish", "error"),
        ("prompt_registry_read", "success"),
        ("prompt_registry_load", "success"),
        ("prompt_registry_read", "error"),
        ("prompt_registry_load", "error"),
    ]
    assert [(r.initiator, r.recipient) for r in events] == [
        ("prompt_publisher", "sqlite"), ("prompt_publisher", "sqlite"),
        ("prompt_registry", "sqlite"), ("composition_root", "prompt_registry"),
        ("prompt_registry", "sqlite"), ("composition_root", "prompt_registry"),
    ]
    assert events[0].prompt_id == pair.prompt_id
    assert events[0].recipe_version == pair.recipe_version
    assert events[2].prompt_pairs == events[3].prompt_pairs == ((pair.prompt_id, pair.recipe_version),)
    assert events[4].prompt_pairs == events[5].prompt_pairs == ((missing.prompt_id, missing.recipe_version),)
    assert all(text not in repr(r.__dict__) for r in events)


async def test_startup_rejects_missing_pinned_dependency(tmp_path):
    path = tmp_path / "dependency.db"
    with ThreadPoolExecutor() as pool:
        db = SqliteInterpretationStore(path, pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            await store.publish(pair, text)
        pair, text = recipes[-1]
        assert (await build_prompt_registry(store, {"natal_aspect": pair})).get("natal_aspect")[0].pair == pair
        data = json.loads(text)
        data["parts"][0]["recipe_version"] = version_of("absent dependency")
        damaged = json.dumps(data, ensure_ascii=False)
        damaged_pair = PromptPair(pair.prompt_id, version_of(damaged))
        # An isolated database simulates an externally damaged published recipe.
        with sqlite3.connect(path) as connection:
            connection.execute("INSERT INTO prompt_versions VALUES (?,?,?,1)",
                               (damaged_pair.prompt_id, damaged_pair.recipe_version, damaged))
        with pytest.raises(RecipeUnavailableError):
            await build_prompt_registry(store, {"natal_aspect": damaged_pair})
        assert (await build_prompt_registry(store, {"natal_aspect": pair})).get("natal_aspect")[0].pair == pair
