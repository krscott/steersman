"""One editable ComfyUI workflow per output, with a versioned replay record."""

import json
import math
from pathlib import Path
from typing import Annotated, Self

import pydantic
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import (  # The default argument in one Pydantic overload is untyped.
    BaseModel,
    ConfigDict,
    TypeAdapter,
    model_validator,
)


def companion_path(original: Path) -> Path:
    return original.with_suffix(".json")


Text = Annotated[str, Field(pattern=r"\S")]
type Object = dict[str, pydantic.JsonValue]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class ModelReference(_Record):
    name: Text
    sources: list[Text]


class _Extensible(_Record):
    model_config = ConfigDict(extra="allow")


class PromptNode(_Extensible):
    class_type: Text
    inputs: Object


class Output(_Record):
    version: int = Field(ge=1, le=1)
    original_suffix: str = Field(pattern=r"^\.[a-zA-Z0-9]+$")
    batch_id: Text
    batch_size: int = Field(gt=0)
    batch_index: int = Field(ge=0)
    resolved_inputs: Object
    seed: int = Field(ge=0)
    prompt: dict[Text, PromptNode] = Field(min_length=1)
    models: list[ModelReference]
    versions: dict[Text, Text] = Field(default_factory=dict)
    tags: list[Text]
    favorite: bool

    @model_validator(mode="after")
    def check_index(self) -> Self:
        if self.batch_index >= self.batch_size:
            raise ValueError("batch_index must be less than batch_size")
        return self


class Extra(_Extensible):
    steersman_output: Output


type Number = int | float
type NodeId = int | Text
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
        Annotated[tuple[int, NodeId, int, NodeId, int, LinkType], Field(strict=False)]
    ]


class GraphState(_Extensible):
    lastGroupId: int
    lastNodeId: int
    lastLinkId: int
    lastRerouteId: int


class Link(_Extensible):
    id: int
    origin_id: NodeId
    origin_slot: int
    target_id: NodeId
    target_slot: int
    type: LinkType


class Workflow1(_Workflow):
    version: int = Field(ge=1, le=1)
    state: GraphState
    links: list[Link] = Field(default_factory=list[Link])


type Companion = Workflow04 | Workflow1
_adapter: TypeAdapter[Companion] = TypeAdapter(Workflow04 | Workflow1)


def _finite(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Non-finite JSON number: {token}")
    return value


def parse_companion(data: str | bytes) -> Companion:
    return _adapter.validate_python(
        json.loads(data, parse_float=_finite, parse_constant=_finite)
    )


def serialize_companion(record: Companion) -> bytes:
    return _adapter.dump_json(record, exclude_unset=True)
