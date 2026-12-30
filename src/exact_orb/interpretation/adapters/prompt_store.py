"""Publication and consistent reads using the interpretation database."""

import logging
import sqlite3
import time

from ..errors import RecipeUnavailableError
from ..recipes import PromptPair, parse_recipe, validate_parts
from .sqlite import SqliteInterpretationStore

_log = logging.getLogger(__name__)


def _read(c: sqlite3.Connection, pair: PromptPair) -> str:
    row = c.execute("SELECT recipe_text FROM prompt_versions WHERE prompt_id=? AND recipe_version=?",
                    (pair.prompt_id, pair.recipe_version)).fetchone()
    if row is None:
        raise RecipeUnavailableError("Prompt version unavailable")
    return row[0]


def _validate(c: sqlite3.Connection, pair: PromptPair, text: str):
    recipe = parse_recipe(pair, text)
    parts = tuple(parse_recipe(p, _read(c, p)) for p in recipe.parts)
    validate_parts(recipe, parts)
    return recipe, parts


class SqlitePromptStore:
    def __init__(self, database: SqliteInterpretationStore):
        self.database = database

    async def publish(self, pair: PromptPair, text: str) -> PromptPair:
        def write(c):
            _validate(c, pair, text)
            row = c.execute("SELECT recipe_text FROM prompt_versions WHERE prompt_id=? AND recipe_version=?",
                            (pair.prompt_id, pair.recipe_version)).fetchone()
            if row:
                if row[0] != text:
                    raise RecipeUnavailableError("Prompt version content mismatch")
                return pair
            now = time.time_ns() // 1000
            c.execute("INSERT INTO prompts VALUES (?,?) ON CONFLICT(prompt_id) DO NOTHING",
                      (pair.prompt_id, now))
            c.execute("INSERT INTO prompt_versions VALUES (?,?,?,?)",
                      (pair.prompt_id, pair.recipe_version, text, now))
            return pair

        outcome = "error"
        try:
            result = await self.database._run(lambda: self.database._transaction(write))
            outcome = "success"
            return result
        except (sqlite3.Error, OSError, ValueError):
            raise RecipeUnavailableError("Prompt publication failed") from None
        finally:
            _log.info("prompt_version_publish", extra={"initiator": "prompt_publisher",
                      "recipient": "sqlite", "prompt_id": pair.prompt_id,
                      "recipe_version": pair.recipe_version, "outcome": outcome})

    async def read_selected(self, pairs: tuple[PromptPair, ...]):
        def read():
            c = self.database._connect()
            try:
                c.execute("BEGIN")
                result = tuple(_validate(c, p, _read(c, p)) for p in pairs)
                c.commit()
                return result
            finally:
                c.close()

        outcome = "error"
        try:
            result = await self.database._run(read)
            outcome = "success"
            return result
        except (sqlite3.Error, OSError, ValueError):
            raise RecipeUnavailableError("Prompt registry read failed") from None
        finally:
            _log.info("prompt_registry_read", extra={"initiator": "prompt_registry",
                      "recipient": "sqlite", "prompt_pairs": tuple((p.prompt_id, p.recipe_version)
                      for p in pairs), "outcome": outcome})
