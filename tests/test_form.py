import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from steersman.form import read_form


@pytest.fixture
def graph() -> dict[str, Any]:
    path = Path(__file__).parents[1] / "experiments/comfyui/workflow.json"
    return dict(json.loads(path.read_bytes()))


@pytest.fixture
def field() -> dict[str, Any]:
    return dict(key="size", kind="integer", node_id=7, input="width")


def test_saved_settings(graph: dict[str, Any]) -> None:
    graph["extra"]["extension"] = {"enabled": True}
    saved = deepcopy(graph)
    assert read_form(graph) is None
    assert graph == saved
    del graph["extra"]
    assert read_form(graph) is None


def test_named_widgets(graph: dict[str, Any], field: dict[str, Any]) -> None:
    fields = [field, dict(key="crop", kind="text", node_id="7", input="crop")]
    graph["extra"].update(extension=[1, None], steersman=dict(version=1, fields=fields))
    saved = deepcopy(graph)
    form = read_form(graph)
    assert form is not None
    assert form.model_dump(exclude_defaults=True) == graph["extra"]["steersman"]
    assert graph == saved


@pytest.mark.parametrize("bad", [None, {}, {"version": 1, "fields": []}])
def test_invalid_annotation(graph: dict[str, Any], bad: object) -> None:
    graph["extra"]["steersman"] = bad
    with pytest.raises(ValueError):
        read_form(graph)


@pytest.mark.parametrize(
    "changes, error",
    [
        (dict(key=" "), "key"),
        (dict(input=""), "input"),
        (dict(kind="int"), "kind"),
        (dict(node_id=True), "node_id"),
        (dict(node_id=8), "found 0"),
        (dict(input="image"), "linked input"),
        (dict(index=1), "index"),
    ],
)
def test_invalid_field(
    graph: dict[str, Any], field: dict[str, Any], changes: dict[str, object], error: str
) -> None:
    graph["extra"]["steersman"] = dict(version=1, fields=[field | changes])
    with pytest.raises(ValueError, match=error):
        read_form(graph)


@pytest.mark.parametrize("inputs", [("other", "image"), ("image", "other")])
def test_media_targets(graph: dict[str, Any], inputs: tuple[str, str]) -> None:
    graph["nodes"][0]["type"] = "LoadImage"
    fields = [dict(key=name, kind="media", node_id=2, input=name) for name in inputs]
    graph["extra"]["steersman"] = dict(version=1, fields=fields)
    with pytest.raises(ValueError, match="Media fields require"):
        read_form(graph)


def test_conflicts(graph: dict[str, Any], field: dict[str, Any]) -> None:
    fields = [field, field | dict(input="height")]
    graph["extra"]["steersman"] = dict(version=1, fields=fields)
    with pytest.raises(ValueError, match="Duplicate field key"):
        read_form(graph)
    fields[1] = field | dict(key="other", node_id="7")
    with pytest.raises(ValueError, match="Multiple fields"):
        read_form(graph)
    fields.pop()
    graph["nodes"].append({"id": "7"})
    with pytest.raises(ValueError, match="found 2"):
        read_form(graph)


@pytest.mark.parametrize("version", [True, 2, "1"])
def test_version(graph: dict[str, Any], field: dict[str, Any], version: object) -> None:
    graph["extra"]["steersman"] = dict(version=version, fields=[field])
    with pytest.raises(ValueError, match="version"):
        read_form(graph)


def test_errors_hide_saved_values(graph: dict[str, Any], field: dict[str, Any]) -> None:
    graph["extra"]["steersman"] = dict(version=1, fields=[field])
    graph["nodes"].append({"widgets_values": ["private prompt"]})
    with pytest.raises(ValueError, match="id") as error:
        read_form(graph)
    assert "private prompt" not in str(error.value)

    graph["nodes"].pop()
    field["kind"] = "private value"
    with pytest.raises(ValueError, match="kind") as error:
        read_form(graph)
    assert "private value" not in str(error.value)


def test_links_are_local_to_the_node(
    graph: dict[str, Any], field: dict[str, Any]
) -> None:
    graph["extra"]["steersman"] = dict(version=1, fields=[field])
    graph["nodes"][0]["inputs"] = [{"name": "width", "link": 0}]
    graph["nodes"][1]["inputs"].append({"name": "width", "link": None})
    assert read_form(graph) is not None
    field["node_id"] = 2
    with pytest.raises(ValueError, match="linked input"):
        read_form(graph)


@pytest.fixture
def sizes() -> list[dict[str, Any]]:
    return [
        dict(key="Width", kind="integer", node_id=7, input="width"),
        dict(key="Height", kind="integer", node_id=7, input="height"),
    ]


def test_presets(graph: dict[str, Any], sizes: list[dict[str, Any]]) -> None:
    preset = dict(key="Size", fields=["Width", "Height"], options=[[1024, 1024]])
    graph["extra"]["steersman"] = dict(version=1, fields=sizes, presets=[preset])
    form = read_form(graph)
    assert form is not None
    assert form.model_dump()["presets"] == [preset]


@pytest.mark.parametrize(
    "changes, error",
    [
        (dict(key="Width"), "Duplicate key"),
        (dict(fields=["Width", "Depth"]), "needs an integer field 'Depth'"),
        (dict(fields=["Width", "Width"]), "more than one preset"),
        (dict(options=[[1024]]), "one value per field"),
        (dict(options=[[1024, "tall"]]), "options"),
        (dict(options=[[1024, True]]), "options"),
        (dict(options=[[1, 2], [1, 2]]), "repeats an option"),
        (dict(options=[]), "options"),
    ],
)
def test_invalid_preset(
    graph: dict[str, Any],
    sizes: list[dict[str, Any]],
    changes: dict[str, object],
    error: str,
) -> None:
    preset = dict(key="Size", fields=["Width", "Height"], options=[[1024, 1024]])
    graph["extra"]["steersman"] = dict(
        version=1, fields=sizes, presets=[preset | changes]
    )
    with pytest.raises(ValueError, match=error):
        read_form(graph)


@pytest.mark.parametrize("kind", ["seed", "number", "text"])
def test_preset_requires_integers(
    graph: dict[str, Any], sizes: list[dict[str, Any]], kind: str
) -> None:
    sizes[1]["kind"] = kind
    preset = dict(key="Size", fields=["Width", "Height"], options=[[1, 2]])
    graph["extra"]["steersman"] = dict(version=1, fields=sizes, presets=[preset])
    with pytest.raises(ValueError, match="needs an integer field 'Height'"):
        read_form(graph)


@pytest.mark.parametrize(
    "other, error",
    [
        (dict(key="Size", fields=["Height"]), "Duplicate key"),
        (dict(key="Tall", fields=["Height"]), "more than one preset"),
    ],
)
def test_presets_conflict(
    graph: dict[str, Any],
    sizes: list[dict[str, Any]],
    other: dict[str, object],
    error: str,
) -> None:
    presets = [
        dict(key="Size", fields=["Width", "Height"], options=[[1024, 1024]]),
        other | dict(options=[[512]]),
    ]
    graph["extra"]["steersman"] = dict(version=1, fields=sizes, presets=presets)
    with pytest.raises(ValueError, match=error):
        read_form(graph)
