from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
import json
import sqlite3

import pytest

from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.adapters.prompt_store import SqlitePromptStore
from exact_orb.interpretation.errors import RecipeUnavailableError
from exact_orb.interpretation.prompt_registry import build_prompt_registry
from exact_orb.interpretation.recipes import PromptPair, natal_aspect_recipes, version_of


async def test_startup_snapshot_and_explicit_version(tmp_path, caplog):
    caplog.set_level("INFO")
    with ThreadPoolExecutor() as pool:
        db = SqliteInterpretationStore(tmp_path / "registry.db", pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            await store.publish(pair, text)
        pair, text = recipes[-1]
        registry = await build_prompt_registry(store, {"natal_aspect": pair})
        recipe, parts = registry.get("natal_aspect")
        assert tuple(p.pair for p in parts) == tuple(p for p, _ in recipes[:-1])
        with pytest.raises(FrozenInstanceError):
            recipe.body = "changed"
        changed = text.replace("Целевой объём", "Рекомендуемый объём")
        newer = PromptPair(pair.prompt_id, version_of(changed))
        await store.publish(newer, changed)
        assert registry.get("natal_aspect")[0].pair == pair
        assert (await build_prompt_registry(store, {"natal_aspect": newer})).get("natal_aspect")[0].pair == newer
        assert {"prompt_version_publish", "prompt_registry_load", "prompt_registry_read"} <= {
            r.message for r in caplog.records}
        assert all(text not in r.message for r in caplog.records)


async def test_startup_rejects_missing_corrupt_and_unavailable(tmp_path):
    with ThreadPoolExecutor() as pool:
        path = tmp_path / "registry.db"
        db = SqliteInterpretationStore(path, pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        pair, text = recipes[-1]
        with pytest.raises(RecipeUnavailableError):
            await build_prompt_registry(store, {"natal_aspect": pair})
        # Deliberately corrupt only this isolated test database.
        with sqlite3.connect(path) as c:
            c.execute("INSERT INTO prompts VALUES (?,1)", (pair.prompt_id,))
            c.execute("INSERT INTO prompt_versions VALUES (?,?,?,1)", (pair.prompt_id, pair.recipe_version, text + " "))
        with pytest.raises(RecipeUnavailableError):
            await build_prompt_registry(store, {"natal_aspect": pair})
        for field, value in (("max_tokens", 2999), ("focus", "other"), ("parts", [])):
            data = json.loads(text)
            data[field] = value
            bad = json.dumps(data)
            bad_pair = PromptPair(pair.prompt_id, version_of(bad))
            with sqlite3.connect(path) as c:
                c.execute("INSERT INTO prompt_versions VALUES (?,?,?,1)", (bad_pair.prompt_id, bad_pair.recipe_version, bad))
            with pytest.raises(RecipeUnavailableError):
                await build_prompt_registry(store, {"natal_aspect": bad_pair})
        unavailable = SqlitePromptStore(SqliteInterpretationStore(tmp_path / "absent" / "db", pool))
        with pytest.raises(RecipeUnavailableError):
            await build_prompt_registry(unavailable, {"natal_aspect": pair})
