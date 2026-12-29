"""Immutable in-process commands and results for selected natal aspects."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from math import isfinite
from types import MappingProxyType
from typing import Annotated, Any, Literal, Protocol, TypeAlias, overload

from pydantic import (
    BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError,
    field_serializer, field_validator, model_serializer, model_validator,
)

from .errors import InvalidRequestError

PointId: TypeAlias = Literal[
    "sun", "moon", "mercury", "venus", "mars", "jupiter", "saturn",
    "uranus", "neptune", "pluto", "chiron", "true_node", "south_node",
    "mean_apog", "selena", "pars_fortune", "asc", "mc", "vertex",
]
Sign: TypeAlias = Literal[
    "Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo", "Libra",
    "Scorpio", "Sagittarius", "Capricorn", "Aquarius", "Pisces",
]
AspectType: TypeAlias = Literal[
    "conjunction", "semisextile", "sextile", "square", "trine",
    "quincunx", "opposition",
]
AspectCategory: TypeAlias = Literal["exact", "working", "background"]
ConfigurationType: TypeAlias = Literal[
    "t_square", "yod", "bisextile", "grand_cross", "grand_trine", "trapeze",
]
RequestType: TypeAlias = Literal["natal_aspect"]
NonEmpty: TypeAlias = Annotated[str, Field(min_length=1)]


class ContractModel(BaseModel):
    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, allow_inf_nan=False,
        serialize_by_alias=True,
    )


class SubjectRef(ContractModel):
    from_id: PointId = Field(alias="from")
    to: PointId
    type: AspectType

    @model_validator(mode="after")
    def canonical_pair(self) -> SubjectRef:
        if self.from_id == self.to:
            raise ValueError("aspect endpoints must differ")
        if self.from_id > self.to:
            left, right = self.to, self.from_id
            object.__setattr__(self, "from_id", left)
            object.__setattr__(self, "to", right)
        return self


class Placement(ContractModel):
    point: PointId
    sign: Sign
    house: Annotated[int, Field(ge=1, le=12)] | None


class AspectFact(SubjectRef):
    orb: Annotated[float, Field(ge=0)]
    category: AspectCategory

    @property
    def reference(self) -> SubjectRef:
        return SubjectRef.model_validate({"from": self.from_id, "to": self.to, "type": self.type})


def _as_tuple(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


class ConfigurationFact(ContractModel):
    type: ConfigurationType
    points: Mapping[str, PointId]
    aspects: tuple[SubjectRef, ...]

    @field_validator("points", mode="after")
    @classmethod
    def freeze_points(cls, value: Mapping[str, PointId]) -> Mapping[str, PointId]:
        if not value or any(not role for role in value):
            raise ValueError("configuration roles must be nonempty")
        return MappingProxyType(dict(value))

    _tuple_aspects = field_validator("aspects", mode="before")(_as_tuple)

    @field_serializer("points")
    def serialize_points(self, value: Mapping[str, PointId]) -> dict[str, PointId]:
        return dict(value)

    @model_validator(mode="after")
    def check_roles(self) -> ConfigurationFact:
        points = set(self.points.values())
        if not self.aspects or any(
            edge.from_id not in points or edge.to not in points for edge in self.aspects
        ):
            raise ValueError("configuration edges must refer to its points")
        return self


def _freeze_json(value: Any) -> Any:
    if isinstance(value, float) and not isfinite(value):
        raise ValueError("context must contain finite JSON numbers")
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


class AspectContext(ContractModel):
    # Additional JSON facts belong to the caller and do not participate in identity.
    model_config = ConfigDict(extra="allow")
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)

    placements: tuple[Placement, ...]
    aspects: tuple[AspectFact, ...]
    configurations: tuple[ConfigurationFact, ...]

    _tuples = field_validator(
        "placements", "aspects", "configurations", mode="before",
    )(_as_tuple)

    @model_validator(mode="after")
    def check_references(self) -> AspectContext:
        points = [placement.point for placement in self.placements]
        if len(points) != len(set(points)):
            raise ValueError("duplicate placement")
        edges = {aspect.reference for aspect in self.aspects}
        if len(edges) != len(self.aspects):
            raise ValueError("duplicate aspect")
        if any(edge not in edges for figure in self.configurations for edge in figure.aspects):
            raise ValueError("configuration refers to an absent aspect")
        object.__setattr__(self, "__pydantic_extra__", _freeze_json(self.__pydantic_extra__))
        return self

    @model_serializer
    def serialize_context(self) -> dict[str, Any]:
        return {
            "placements": [item.model_dump(mode="json", by_alias=True) for item in self.placements],
            "aspects": [item.model_dump(mode="json", by_alias=True) for item in self.aspects],
            "configurations": [
                item.model_dump(mode="json", by_alias=True) for item in self.configurations
            ],
            **_thaw_json(self.__pydantic_extra__),
        }


class StartInterpretation(ContractModel):
    command: Literal["start"]
    request_id: NonEmpty
    request_type: RequestType
    chart_id: NonEmpty
    subject_ref: SubjectRef
    context: AspectContext
    run_id: NonEmpty

    @model_validator(mode="after")
    def check_subject(self) -> StartInterpretation:
        placements = {item.point for item in self.context.placements}
        if not {self.subject_ref.from_id, self.subject_ref.to} <= placements:
            raise ValueError("selected endpoints require placements")
        if not any(item.reference == self.subject_ref for item in self.context.aspects):
            raise ValueError("selected aspect is absent")
        return self


class CancelInterpretation(ContractModel):
    command: Literal["cancel"]
    target_request_id: NonEmpty
    run_id: NonEmpty


InterpretationCommand: TypeAlias = Annotated[
    StartInterpretation | CancelInterpretation, Field(discriminator="command"),
]
_command_adapter = TypeAdapter(InterpretationCommand)


def parse_interpretation_command(value: object) -> StartInterpretation | CancelInterpretation:
    """Validate a port input and translate shape errors to the port's error code."""
    try:
        return _command_adapter.validate_python(value)
    except ValidationError:
        raise InvalidRequestError("Invalid interpretation request") from None


class InterpretationIdentity(ContractModel):
    chart_id: NonEmpty
    request_type: RequestType
    subject_ref: SubjectRef


class GenerationMetadata(ContractModel):
    prompt_id: NonEmpty
    recipe_version: NonEmpty
    model: NonEmpty
    generated_at: Annotated[datetime, Field(strict=False)]
    tokens_in: Annotated[int, Field(ge=0)] | None
    tokens_out: Annotated[int, Field(ge=0)] | None
    cost_usd: Annotated[float, Field(ge=0)] | None

    @field_validator("generated_at", mode="before")
    @classmethod
    def utc_timestamp(cls, value: object) -> datetime:
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("generated_at must be a UTC timestamp") from exc
        if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
            raise ValueError("generated_at must be a UTC timestamp")
        return value.astimezone(timezone.utc)


class ReadyInterpretation(ContractModel):
    state: Literal["ready"]
    identity: InterpretationIdentity
    text: NonEmpty
    metadata: GenerationMetadata


class CancelledInterpretation(ContractModel):
    state: Literal["cancelled"]


class InactiveInterpretation(ContractModel):
    state: Literal["not_active"]


StartResult: TypeAlias = Annotated[
    ReadyInterpretation | CancelledInterpretation, Field(discriminator="state"),
]
CancelResult: TypeAlias = Annotated[
    CancelledInterpretation | InactiveInterpretation, Field(discriminator="state"),
]


class InterpretationPort(Protocol):
    """One in-process port for starting and cancelling a caller's request."""

    @overload
    async def execute(
        self, command: StartInterpretation,
    ) -> ReadyInterpretation | CancelledInterpretation: ...

    @overload
    async def execute(
        self, command: CancelInterpretation,
    ) -> CancelledInterpretation | InactiveInterpretation: ...
