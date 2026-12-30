import json
from concurrent.futures import ThreadPoolExecutor

from exact_orb.interpretation.adapters.sqlite import SqliteInterpretationStore
from exact_orb.interpretation.adapters.prompt_store import SqlitePromptStore
from exact_orb.interpretation.contracts import parse_interpretation_command
from exact_orb.interpretation.prompt_builder import AspectPromptBuilder
from exact_orb.interpretation.prompt_registry import build_prompt_registry
from exact_orb.interpretation.recipes import natal_aspect_recipes


async def test_builder_uses_validated_facts_and_pinned_composition(tmp_path):
    with ThreadPoolExecutor() as pool:
        db = SqliteInterpretationStore(tmp_path / "builder.db", pool)
        await db.initialize()
        store = SqlitePromptStore(db)
        recipes = natal_aspect_recipes()
        for pair, text in recipes:
            await store.publish(pair, text)
        registry = await build_prompt_registry(store, {"natal_aspect": recipes[-1][0]})
        request = parse_interpretation_command({
            "command": "start", "request_id": "r", "run_id": "run",
            "request_type": "natal_aspect", "chart_id": "chart",
            "subject_ref": {"from": "sun", "to": "jupiter", "type": "trine"},
            "context": {"placements": [{"point": "sun", "sign": "Aries", "house": 1},
                                       {"point": "jupiter", "sign": "Leo", "house": None}],
                        "aspects": [{"from": "sun", "to": "jupiter", "type": "trine",
                                     "orb": 1.5, "category": "working"}],
                        "configurations": [], "additional": {"secret": "excluded"}},
        })
        builder = AspectPromptBuilder(registry)
        bundle = builder.build(request)
        assert bundle.recipe_id == "natal_aspect"
        assert all(s in bundle.system for s in ("три", "180–250", "1–2", "термины"))
        facts = json.loads(bundle.user)
        assert set(facts) == {"subject_ref", "placements", "aspects", "configurations"}
        assert facts["aspects"][0]["orb"] == 1.5
        assert "excluded" not in bundle.user
        assert builder.build(request) == bundle
