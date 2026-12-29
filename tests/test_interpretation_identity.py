"""Stable chart and subject keys for the interpretation port."""

from datetime import datetime, timezone

import pytest

from exact_orb.calculation import CalculationInput, ChartSpec, calculation_key
from exact_orb.interpretation import (
    canonical_subject_ref, chart_id, interpretation_identity, parse_interpretation_command,
)


def source(**changes):
    return CalculationInput.model_validate({
        "utc_datetime": datetime(1880, 1, 2, 8, 15, 28, tzinfo=timezone.utc),
        "latitude": 55.75, "longitude": 37.62, "birth_time_domain_digest": None,
        **changes,
    })


def spec(**changes):
    return ChartSpec.model_validate({"chart_kind": "natal", **changes})


def start(chart, pair=("sun", "jupiter"), aspect="trine", **changes):
    left, right = pair
    subject = {"from": left, "to": right, "type": aspect}
    return parse_interpretation_command({
        "command": "start", "request_id": "request", "run_id": "run",
        "request_type": "natal_aspect", "chart_id": chart, "subject_ref": subject,
        "context": {
            "placements": [{"point": left, "sign": "Aries", "house": 1},
                           {"point": right, "sign": "Leo", "house": 5}],
            "aspects": [{**subject, "orb": 1.0, "category": "working"}],
            "configurations": [], **changes,
        },
    })


def test_pair_type_chart_and_context_identity():
    chart = chart_id(source(), spec())
    first = interpretation_identity(start(chart))
    reversed_pair = interpretation_identity(start(chart, ("jupiter", "sun"), note=["extra"]))
    assert first == reversed_pair
    assert canonical_subject_ref(first) == '{"from":"jupiter","to":"sun","type":"trine"}'
    assert first != interpretation_identity(start(chart, aspect="square"))
    assert first != interpretation_identity(start(chart, ("moon", "jupiter")))
    assert first != interpretation_identity(start(chart_id(source(latitude=55.76), spec())))
    assert set(first.model_dump()) == {"chart_id", "request_type", "subject_ref"}


def test_engine_version_is_only_in_calculation_key():
    inputs, settings = source(), spec()
    assert calculation_key(inputs, settings, "engine-1") != calculation_key(inputs, settings, "engine-2")
    assert chart_id(inputs, settings) == chart_id(source(), spec())
    assert chart_id(inputs, settings) != calculation_key(inputs, settings, "engine-1")


def test_supported_precision_and_historical_utc_seconds():
    base = chart_id(source(), spec())
    assert base == chart_id(source(latitude=55.7501, longitude=37.6201), spec())
    assert base != chart_id(source(latitude=55.76), spec())
    assert base != chart_id(source(longitude=37.63), spec())
    # Historical offsets can leave seconds in UTC even for minute-precision local input.
    assert base != chart_id(source(utc_datetime=datetime(1880, 1, 2, 8, 15, 0,
                                                         tzinfo=timezone.utc)), spec())
    assert base != chart_id(source(utc_datetime=datetime(1880, 1, 2, 8, 16, 28,
                                                         tzinfo=timezone.utc)), spec())
    assert chart_id(source(longitude=180), spec()) == chart_id(source(longitude=-180), spec())


def test_spec_settings_participate_and_normalize():
    base = chart_id(source(), spec())
    assert base == chart_id(source(), spec(house_system="p", include=[
        "strength", "rulers", "positions", "houses", "aspects", "configurations",
    ]))
    assert base != chart_id(source(), spec(rulership="modern"))
    assert base != chart_id(source(), spec(near_interception_threshold=2.0))
    assert base != chart_id(source(), spec(include=["houses", "positions", "aspects"]))


def test_chart_kind_requires_matching_time_domain():
    with pytest.raises(ValueError):
        chart_id(source(), spec(chart_kind="cosmogram"))
    with pytest.raises(ValueError):
        chart_id(source(birth_time_domain_digest="a" * 64), spec())
    cosmogram = spec(chart_kind="cosmogram")
    assert chart_id(source(birth_time_domain_digest="a" * 64), cosmogram) != chart_id(
        source(birth_time_domain_digest="b" * 64), cosmogram,
    )
