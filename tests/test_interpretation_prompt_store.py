import asyncio
from concurrent.futures import ThreadPoolExecutor
import sqlite3

import pytest

from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.adapters.prompt_store import SqlitePromptStore
from exact_orb.interpretation.errors import RecipeUnavailableError
from exact_orb.interpretation.recipes import PromptPair, natal_aspect_recipes, version_of


async def test_publication_is_exact_immutable_and_concurrent(tmp_path):
    path = tmp_path / "prompts.db"
    with ThreadPoolExecutor(max_workers=4) as pool:
        db = SqliteInterpretationStore(path, pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            assert pair.recipe_version == version_of(text)
            assert await asyncio.gather(*(store.publish(pair, text) for _ in range(4))) == [pair] * 4
        pair, text = recipes[-1]
        with pytest.raises(RecipeUnavailableError):
            await store.publish(pair, text + " ")
        with sqlite3.connect(path) as c:
            assert c.execute("SELECT recipe_text FROM prompt_versions WHERE prompt_id=? AND recipe_version=?",
                             (pair.prompt_id, pair.recipe_version)).fetchone() == (text,)
            for statement in (
                "UPDATE prompt_versions SET recipe_text=recipe_text",
                "DELETE FROM prompt_versions",
                "INSERT OR REPLACE INTO prompt_versions SELECT * FROM prompt_versions",
            ):
                with pytest.raises(sqlite3.IntegrityError):
                    c.execute(statement)
        reopened = SqlitePromptStore(SqliteInterpretationStore(path, pool))
        assert (await reopened.read_selected((pair,)))[0][0].pair == pair
        changed = text.replace("Целевой объём", "Рекомендуемый объём")
        newer = PromptPair(pair.prompt_id, version_of(changed))
        assert await store.publish(newer, changed) == newer
