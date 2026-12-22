"""Read optional form metadata without rewriting the editable workflow."""

from collections import Counter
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
    kind: Literal["text", "integer", "seed", "number", "boolean", "media"]
    node_id: NodeId
    input: Text


class Preset(BaseModel):
    """Combinations of integer field values that the Generator offers as one choice."""

    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    key: Text
    fields: list[Text] = Field(min_length=1)
    options: list[list[int]] = Field(min_length=1)


class Form(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)

    version: int = Field(ge=1, le=1)
    fields: list[FormField] = Field(min_length=1)
    presets: list[Preset] = Field(default_factory=list[Preset])

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        keys: set[str] = set()
        targets: set[tuple[str, str]] = set()
        for field in self.fields:
            if field.kind == "media" and field.input != "image":
                raise ValueError("Media fields require LoadImage.image")
            if field.key in keys:
                raise ValueError(f"Duplicate field key {field.key!r}")
            keys.add(field.key)
            target = (str(field.node_id), field.input)
            if target in targets:
                raise ValueError(f"Multiple fields target {target!r}")
            targets.add(target)
        by_key = {field.key: field for field in self.fields}
        grouped: set[str] = set()
        for preset in self.presets:
            if preset.key in keys:
                raise ValueError(f"Duplicate key {preset.key!r}")
            keys.add(preset.key)
            if len(set(preset.fields)) != len(preset.fields):
                raise ValueError(f"Preset {preset.key!r} repeats a field")
            for key in preset.fields:
                member = by_key.get(key)
                if member is None or member.kind != "integer":
                    raise ValueError(
                        f"Preset {preset.key!r} needs an integer field {key!r}"
                    )
                if key in grouped:
                    raise ValueError(f"Field {key!r} is in more than one preset")
                grouped.add(key)
            if any(len(option) != len(preset.fields) for option in preset.options):
                raise ValueError(f"Preset {preset.key!r} needs one value per field")
            if len({tuple(option) for option in preset.options}) != len(preset.options):
                raise ValueError(f"Preset {preset.key!r} repeats an option")
        return self


def media_fields(form: Form | None) -> list[FormField]:
    return [f for f in form.fields if f.kind == "media"] if form else []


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
    counts: Counter[str] = Counter()
    linked: set[tuple[str, str]] = set()
    for node in graph.nodes:
        node_id = str(node.id)
        counts[node_id] += 1
        for socket in node.inputs:
            if socket.link is not None:
                linked.add((node_id, socket.name))

    for field in form.fields:
        target = str(field.node_id)
        if counts[target] != 1:
            raise ValueError(
                f"Field {field.key!r} needs exactly one node {target!r}, found {counts[target]}"
            )
        if (target, field.input) in linked:
            raise ValueError(
                f"Field {field.key!r} targets linked input {field.input!r}"
            )
    return form
