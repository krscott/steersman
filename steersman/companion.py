"""One editable ComfyUI workflow per output, with a versioned replay record."""

import json
import math
import os
from pathlib import Path
from typing import Annotated, Self

import pydantic

# One overload of Field has an untyped default argument.
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    model_validator,
)

from steersman.registry import Digest, ModelName


def _media_suffix(suffix: str) -> str:
    if suffix.lower() == ".json":
        raise ValueError("The .json suffix is reserved for companions")
    return suffix


def companion_path(original: Path) -> Path:
    _media_suffix(original.suffix)
    return original.with_suffix(".json")


Text = Annotated[str, Field(pattern=r"\S")]
type Object = dict[str, pydantic.JsonValue]


class _Record(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", allow_inf_nan=False, hide_input_in_errors=True
    )


class ModelPin(_Record):
    model: ModelName
    sha256: Digest


class ModelReference(_Record):
    name: Text
    sources: list[Text]


class _Extensible(_Record):
    model_config = ConfigDict(extra="allow")


class PromptNode(_Extensible):
    class_type: Text
    inputs: Object


class SourceMedia(_Record):
    path: Text
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    def local_path(self, consumer: Path) -> Path:
        # Match Linux path lookup, including //, without following symlinks.
        absolute = os.path.abspath(consumer.parent / self.path)
        return Path("/") / absolute.lstrip("/")


class TextCapture(_Record):
    submitted_prompt: dict[Text, PromptNode] = Field(min_length=1)
    generated_text: dict[Text, Text] = Field(min_length=1)


class Output(_Record):
    version: int = Field(ge=1, le=1)
    original_suffix: Annotated[str, AfterValidator(_media_suffix)] = Field(
        pattern=r"^\.[a-zA-Z0-9]+$"
    )
    batch_id: Text
    batch_size: int = Field(gt=0)
    batch_index: int = Field(ge=0)
    resolved_inputs: Object
    sources: dict[Text, SourceMedia] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )
    seed: Annotated[int, Field(ge=0)] | None
    prompt: dict[Text, PromptNode] = Field(min_length=1)
    text_capture: TextCapture | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    models: list[ModelReference]
    model_pins: list[ModelPin] = Field(
        default_factory=list[ModelPin], exclude_if=lambda pins: not pins
    )
    versions: dict[Text, Text] = Field(default_factory=dict)
    tags: list[Text]
    favorite: bool

    @model_validator(mode="after")
    def check_index(self) -> Self:
        if self.batch_index >= self.batch_size:
            raise ValueError("batch_index must be less than batch_size")
        return self


class ResultIdentity(_Record):
    node: str
    index: int = Field(ge=0)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class Extra(_Extensible):
    steersman_result: ResultIdentity | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    steersman_output: Output


type Number = int | float
type NodeId = int | Text
type Slot = int | Annotated[str, Field(pattern=r"^[0-9]+$")]
type LinkType = str | list[str] | Number


class _Coordinates(_Extensible):
    x: Number = Field(alias="0")
    y: Number = Field(alias="1")
    model_config = ConfigDict(serialize_by_alias=True)


type Vector = Annotated[tuple[Number, Number], Field(strict=False)] | _Coordinates


class Node(_Extensible):
    id: NodeId
    type: Text
    pos: Vector
    size: Vector
    flags: Object
    order: Number
    mode: Number
    properties: Object


class _Workflow(_Extensible):
    nodes: list[Node] = Field(min_length=1)
    extra: Extra


class Workflow04(_Workflow):
    version: float = Field(ge=0.4, le=0.4)
    last_node_id: NodeId
    last_link_id: int
    links: list[
        Annotated[tuple[int, NodeId, Slot, NodeId, Slot, LinkType], Field(strict=False)]
    ]


class GraphState(_Extensible):
    lastGroupId: int
    lastNodeId: int
    lastLinkId: int
    lastRerouteId: int


class Link(_Extensible):
    id: int
    origin_id: NodeId
    origin_slot: Slot
    target_id: NodeId
    target_slot: Slot
    type: LinkType


class Workflow1(_Workflow):
    version: Number = Field(ge=1, le=1)
    state: GraphState
    links: list[Link] = Field(default_factory=list[Link])


type Companion = Workflow04 | Workflow1


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite JSON number: {token}")
    return value


def unique_object(
    pairs: list[tuple[str, pydantic.JsonValue]],
) -> dict[str, pydantic.JsonValue]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON keys")
    return obj


def decode_json(
    data: str | bytes, *, reject_duplicates: bool = False
) -> pydantic.JsonValue:
    obj: pydantic.JsonValue = json.loads(
        data,
        parse_float=_finite,
        parse_constant=_finite,
        object_pairs_hook=unique_object if reject_duplicates else None,
    )
    return obj


def parse_companion(data: str | bytes) -> Companion:
    return validate_companion(decode_json(data))


def validate_companion(obj: object) -> Companion:
    match obj:
        case {"version": 0.4}:
            return Workflow04.model_validate(obj)
        case {"version": 1}:
            return Workflow1.model_validate(obj)
        case _:
            raise ValueError("Expected a ComfyUI workflow with version 0.4 or 1")


def serialize_companion(record: Companion) -> bytes:
    # Nested collections can change after validation, even on frozen models.
    data = json.dumps(
        record.model_dump(by_alias=True, warnings="error"), allow_nan=False, indent=2
    ).encode()
    parse_companion(data)
    return data
