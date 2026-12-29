"""Stable subject identity, independent of calculation and generation versions."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json

from exact_orb.calculation.keys import CalculationInput
from exact_orb.calculation.spec import ChartSpec

from .contracts import InterpretationIdentity, StartInterpretation


def _catalog_coordinate(value: float) -> float:
    rounded = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(rounded) if rounded else 0.0


def chart_id(calc_input: CalculationInput, spec: ChartSpec) -> str:
    """Identify supported source inputs and settings without an engine version.

    UTC seconds may reflect historical timezone offsets applied to minute-precision
    local input. Preserve them as supplied by the birth resolver.
    """
    if (spec.chart_kind == "cosmogram") != (calc_input.birth_time_domain_digest is not None):
        raise ValueError("chart kind and birth time domain must agree")
    longitude = _catalog_coordinate(calc_input.longitude)
    if longitude == 180.0:
        longitude = -180.0
    source = {
        "utc_datetime": calc_input.model_dump(mode="json")["utc_datetime"],
        "latitude": _catalog_coordinate(calc_input.latitude),
        "longitude": longitude,
        "birth_time_domain_digest": calc_input.birth_time_domain_digest,
    }
    settings = spec.model_dump(mode="json")
    if settings["near_interception_threshold"] == 0:
        settings["near_interception_threshold"] = 0.0
    payload = {"source": source, "spec": settings}
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode("ascii")
    return "eo:chart:v1:" + hashlib.sha256(encoded).hexdigest()


def interpretation_identity(request: StartInterpretation) -> InterpretationIdentity:
    """Project only the persistent key from a validated start command."""
    return InterpretationIdentity(
        chart_id=request.chart_id,
        request_type=request.request_type,
        subject_ref=request.subject_ref,
    )


def canonical_subject_ref(identity: InterpretationIdentity) -> str:
    """Serialize the subject component of the persistent composite key."""
    return json.dumps(
        identity.subject_ref.model_dump(mode="json", by_alias=True),
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    )
