"""Read optional form metadata without rewriting the editable workflow."""

from collections import defaultdict
from typing import Literal, Self

# One Field overload has an untyped default argument.
from pydantic import Field  # pyright: ignore[reportUnknownVariableType]
from pydantic import (
    BaseModel,
    ConfigDict,
    model_validator,
)

from steersman.comfyui import Document
from steersman.companion import NodeId, Text


class FormField(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    key: Text
    kind: Literal["text", "integer", "number", "boolean"]
    node_id: NodeId
    input: Text


class Form(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    version: int = Field(ge=1, le=1)
    fields: list[FormField] = Field(min_length=1)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        keys: set[str] = set()
        targets: set[tuple[str, str]] = set()
        for field in self.fields:
            if field.key in keys:
                raise ValueError(f"Duplicate field key {field.key!r}")
            keys.add(field.key)
            target = (str(field.node_id), field.input)
            if target in targets:
                raise ValueError(f"Multiple fields target {target!r}")
            targets.add(target)
        return self


class _Input(BaseModel):
    name: str
    link: object = None


class _Node(BaseModel):
    id: NodeId
    inputs: list[_Input] = Field(default_factory=list[_Input])


class _Graph(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    nodes: list[_Node]


def read_form(workflow: Document) -> Form | None:
    """Return None for saved settings alone. Invalid annotations raise ValueError."""
    extra = workflow.get("extra")
    if not isinstance(extra, dict) or "steersman" not in extra:
        return None

    form = Form.model_validate(extra["steersman"])
    graph = _Graph.model_validate(workflow, strict=True)
    nodes: defaultdict[str, list[_Node]] = defaultdict(list)
    for node in graph.nodes:
        nodes[str(node.id)].append(node)

    for field in form.fields:
        target = str(field.node_id)
        matches = nodes[target]
        if len(matches) != 1:
            raise ValueError(
                f"Field {field.key!r} needs exactly one node {target!r}, found {len(matches)}"
            )
        for socket in matches[0].inputs:
            if socket.name == field.input and socket.link is not None:
                raise ValueError(
                    f"Field {field.key!r} targets linked input {field.input!r}"
                )
    return form
