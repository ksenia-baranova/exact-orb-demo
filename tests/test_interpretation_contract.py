"""Port validation and immutable interpretation messages."""

from copy import deepcopy
from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter, ValidationError

from exact_orb.interpretation import (
    CancelInterpretation, InvalidRequestError, parse_interpretation_command,
)
from exact_orb.interpretation.contracts import (
    CancelResult, GenerationMetadata, ReadyInterpretation, StartResult,
)
from exact_orb.interpretation.identity import interpretation_identity


@pytest.fixture
def request_data():
    return {
        "command": "start", "request_id": "request-1", "run_id": "run-1",
        "request_type": "natal_aspect", "chart_id": "chart-1",
        "subject_ref": {"from": "sun", "to": "jupiter", "type": "trine"},
        "context": {
            "placements": [
                {"point": "sun", "sign": "Aries", "house": 1},
                {"point": "jupiter", "sign": "Leo", "house": None},
            ],
            "aspects": [
                {"from": "sun", "to": "jupiter", "type": "trine",
                 "orb": 1.5, "category": "working"},
                {"from": "jupiter", "to": "moon", "type": "square",
                 "orb": 0.5, "category": "exact"},
                {"from": "jupiter", "to": "mars", "type": "square",
                 "orb": 1.0, "category": "working"},
                {"from": "moon", "to": "mars", "type": "opposition",
                 "orb": 1.5, "category": "working"},
            ],
            "configurations": [{
                "type": "t_square",
                "points": {"base_1": "moon", "base_2": "mars", "apex": "jupiter"},
                "aspects": [
                    {"from": "moon", "to": "jupiter", "type": "square"},
                    {"from": "mars", "to": "jupiter", "type": "square"},
                    {"from": "moon", "to": "mars", "type": "opposition"},
                ],
            }],
            "additional": {"facts": ["one", {"value": 2}]},
        },
    }


def test_valid_start_is_canonical_and_deeply_immutable(request_data):
    command = parse_interpretation_command(request_data)
    assert command.subject_ref.from_id == "jupiter"
    assert command.model_dump(mode="json")["subject_ref"] == {
        "from": "jupiter", "to": "sun", "type": "trine",
    }
    request_data["context"]["additional"]["facts"][1]["value"] = 9
    assert command.model_dump(mode="json")["context"]["additional"]["facts"][1]["value"] == 2
    with pytest.raises(ValidationError):
        command.run_id = "changed"
    with pytest.raises(TypeError):
        command.context.configurations[0].points["base_1"] = "sun"
    with pytest.raises(TypeError):
        command.context.__pydantic_extra__["additional"]["facts"][1]["value"] = 3
    assert parse_interpretation_command(command.model_dump(mode="json")) == command


@pytest.mark.parametrize("path,value", [
    (("command",), None), (("request_id",), ""), (("run_id",), None),
    (("chart_id",), ""), (("request_type",), "other"),
    (("subject_ref", "from"), "Sun"), (("subject_ref", "to"), "sun"),
    (("subject_ref", "type"), "square"), (("context",), None),
    (("context", "placements"), None), (("context", "aspects"), None),
    (("context", "configurations"), None), (("context", "aspects"), []),
    (("context", "placements", 0, "house"), 0),
    (("context", "placements", 0, "house"), True),
    (("context", "placements", 0, "sign"), "aries"),
    (("context", "placements", 0, "point"), "moon"),
    (("context", "placements", 1, "point"), "sun"),
    (("context", "aspects", 0, "orb"), -1.0),
    (("context", "aspects", 0, "orb"), float("nan")),
    (("context", "aspects", 0, "category"), "unknown"),
    (("context", "additional"), {"value": float("inf")}),
    (("context", "configurations", 0, "points", "apex"), "sun"),
    (("context", "configurations", 0, "aspects", 0, "type"), "trine"),
])
def test_invalid_start_is_a_typed_error(request_data, path, value):
    target = request_data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(InvalidRequestError) as error:
        parse_interpretation_command(request_data)
    assert error.value.code == "invalid_request"


@pytest.mark.parametrize("field", ["placements", "aspects", "configurations"])
def test_context_arrays_are_required(request_data, field):
    del request_data["context"][field]
    with pytest.raises(InvalidRequestError):
        parse_interpretation_command(request_data)


def test_required_nullable_house_and_no_prompt_override(request_data):
    del request_data["context"]["placements"][1]["house"]
    with pytest.raises(InvalidRequestError):
        parse_interpretation_command(request_data)
    request_data["context"]["placements"][1]["house"] = None
    request_data["prompt_id"] = "override"
    with pytest.raises(InvalidRequestError):
        parse_interpretation_command(request_data)


def test_duplicate_reversed_aspect_is_ambiguous(request_data):
    request_data["context"]["aspects"].append({
        "from": "jupiter", "to": "sun", "type": "trine", "orb": 2.0, "category": "working",
    })
    with pytest.raises(InvalidRequestError):
        parse_interpretation_command(request_data)


def test_cancel_is_separate_and_strict():
    data = {"command": "cancel", "target_request_id": "request-1", "run_id": "run-2"}
    assert isinstance(parse_interpretation_command(data), CancelInterpretation)
    for invalid in ({**data, "target_request_id": None}, {**data, "chart_id": "chart"}):
        with pytest.raises(InvalidRequestError):
            parse_interpretation_command(invalid)
    assert TypeAdapter(CancelResult).validate_python({"state": "not_active"}).state == "not_active"
    assert TypeAdapter(StartResult).validate_python({"state": "cancelled"}).state == "cancelled"


def test_ready_metadata_describes_saved_generation(request_data):
    identity = interpretation_identity(parse_interpretation_command(request_data))
    metadata = {
        "prompt_id": "aspect", "recipe_version": "v1", "model": "model-1",
        "generated_at": "2026-01-02T03:04:05Z",
        "tokens_in": None, "tokens_out": 0, "cost_usd": 0.0,
    }
    result = ReadyInterpretation(state="ready", identity=identity, text="Saved text", metadata=metadata)
    assert result.metadata.generated_at == datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert result.metadata.tokens_in is None
    assert result.metadata.tokens_out == 0
    for field, value in (("tokens_out", -1), ("tokens_in", True), ("cost_usd", -0.1),
                         ("generated_at", "2026-01-02T03:04:05"), ("model", "")):
        with pytest.raises(ValidationError):
            GenerationMetadata.model_validate({**metadata, field: value})
    missing = deepcopy(metadata)
    del missing["cost_usd"]
    with pytest.raises(ValidationError):
        GenerationMetadata.model_validate(missing)
