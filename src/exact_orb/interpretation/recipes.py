"""Versioned prompt composition. Versions identify the exact stored UTF-8 text."""

from dataclasses import dataclass
import hashlib
import json
import re

from .errors import RecipeUnavailableError

_HASH = re.compile(r"[0-9a-f]{64}")
_FIELDS = {"id", "topic", "focus", "mode", "chart_kind", "evidence", "forbids",
           "max_tokens", "body", "parts"}


def version_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PromptPair:
    prompt_id: str
    recipe_version: str


@dataclass(frozen=True)
class Recipe:
    pair: PromptPair
    topic: str
    focus: str
    mode: str
    chart_kind: str
    evidence: tuple[str, ...]
    forbids: tuple[str, ...]
    max_tokens: int
    body: str
    parts: tuple[PromptPair, ...]


def parse_recipe(pair: PromptPair, text: str) -> Recipe:
    try:
        if not _HASH.fullmatch(pair.recipe_version) or version_of(text) != pair.recipe_version:
            raise ValueError
        data = json.loads(text)
        if not isinstance(data, dict) or set(data) != _FIELDS:
            raise ValueError
        if any(not isinstance(data[k], str) or not data[k].strip()
               for k in ("id", "topic", "focus", "mode", "chart_kind", "body")):
            raise ValueError
        if data["id"] != pair.prompt_id or type(data["max_tokens"]) is not int or data["max_tokens"] <= 0:
            raise ValueError
        for key in ("evidence", "forbids"):
            values = data[key]
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError
            if len(set(values)) != len(values):
                raise ValueError
        if not isinstance(data["parts"], list):
            raise ValueError
        parts = []
        for part in data["parts"]:
            if not isinstance(part, dict) or set(part) != {"prompt_id", "recipe_version"}:
                raise ValueError
            if not isinstance(part["prompt_id"], str) or not part["prompt_id"].strip():
                raise ValueError
            if not isinstance(part["recipe_version"], str) or not _HASH.fullmatch(part["recipe_version"]):
                raise ValueError
            parts.append(PromptPair(**part))
        recipe = Recipe(pair, data["topic"], data["focus"], data["mode"], data["chart_kind"],
                        tuple(data["evidence"]), tuple(data["forbids"]), data["max_tokens"],
                        data["body"], tuple(parts))
        if pair.prompt_id == "natal_aspect" and (
            recipe.topic != "natal" or recipe.focus != "aspect" or recipe.mode != "beginner"
            or recipe.chart_kind != "natal" or recipe.max_tokens != 3000
            or set(recipe.evidence) != {"placements", "aspects", "configurations"}
            or set(recipe.forbids) != {"invent_facts", "external_sources"}
        ):
            raise ValueError
        return recipe
    except (ValueError, TypeError, KeyError, UnicodeError):
        raise RecipeUnavailableError("Invalid prompt recipe") from None


def validate_parts(recipe: Recipe, parts: tuple[Recipe, ...]) -> None:
    if not recipe.parts:
        if recipe.pair.prompt_id == "natal_aspect":
            raise RecipeUnavailableError("Missing prompt composition")
        return
    expected = (f"base.{recipe.topic}", f"focus.{recipe.focus}",
                f"mode.{recipe.mode}", f"kind.{recipe.chart_kind}")
    if tuple(p.pair.prompt_id for p in parts) != expected or any(p.parts for p in parts):
        raise RecipeUnavailableError("Invalid prompt composition")
    if any(not set(p.evidence) <= set(recipe.evidence) or
           not set(p.forbids) <= set(recipe.forbids) or p.max_tokens != recipe.max_tokens
           for p in parts):
        raise RecipeUnavailableError("Inconsistent prompt composition")


def natal_aspect_recipes() -> tuple[tuple[PromptPair, str], ...]:
    """Publication order for the initial recipe and its exact component versions."""
    header = dict(topic="natal", focus="aspect", mode="beginner", chart_kind="natal",
                  evidence=["placements", "aspects", "configurations"],
                  forbids=["invent_facts", "external_sources"], max_tokens=3000)
    bodies = (
        ("base.natal", "Объясняй только переданные факты карты. Не выдумывай факты и не используй внешние источники."),
        ("focus.aspect", "Разбери выбранный аспект, положения его точек и переданные связи с конфигурациями."),
        ("mode.beginner", "Пиши для начинающего, поясняй астрологические термины простыми словами."),
        ("kind.natal", "Рассматривай натальную карту. Используй 1–2 примера, опираясь на факты карты."),
    )
    result = []
    def encode(id: str, body: str, parts: list[dict]) -> tuple[PromptPair, str]:
        text = json.dumps(dict(id=id, **header, body=body, parts=parts),
                          ensure_ascii=False, separators=(",", ":"))
        return PromptPair(id, version_of(text)), text
    for id, body in bodies:
        result.append(encode(id, body, []))
    refs = [dict(prompt_id=p.prompt_id, recipe_version=p.recipe_version) for p, _ in result]
    result.append(encode("natal_aspect", "Дай три части: смысл аспекта, проявления по фактам, вывод. "
                         "Целевой объём 180–250 слов.", refs))
    return tuple(result)
