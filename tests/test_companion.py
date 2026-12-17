import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from steersman.companion import (
    Link,
    Workflow1,
    companion_path,
    parse_companion,
    serialize_companion,
)
from steersman.form import read_form


@pytest.fixture
def snapshot() -> dict[str, Any]:
    return {
        "version": 0.4,
        "last_node_id": 7,
        "last_link_id": 0,
        "nodes": [
            {
                "id": 7,
                "type": "CustomGenerator",
                "pos": [10, 20],
                "size": {"0": 100, "1": 80},
                "flags": {},
                "order": 0,
                "mode": 0,
                "properties": {},
                "widgets_values": [42, "🌲"],
            }
        ],
        "links": [],
        "extension": {"nested": [True, None, 1.5]},
        "extra": {
            "steersman": {
                "version": 1,
                "fields": [
                    {"key": "text", "kind": "text", "node_id": 7, "input": "text"}
                ],
            },
            "steersman_output": {
                "version": 1,
                "original_suffix": ".png",
                "batch_id": "run-a",
                "batch_size": 3,
                "batch_index": 1,
                "resolved_inputs": {"text": "🌲"},
                "seed": 42,
                "prompt": {
                    "7": {
                        "class_type": "CustomGenerator",
                        "inputs": {"seed": 42, "text": "🌲", "count": 3},
                        "_meta": {"title": "Generate"},
                    }
                },
                "models": [{"name": "forest", "sources": ["repo/forest"]}],
                "versions": {"comfyui": "0.3.0"},
                "tags": ["trees"],
                "favorite": True,
            },
        },
    }


def test_standalone_output(snapshot: dict[str, Any], tmp_path: Path) -> None:
    original = tmp_path / "forest.2.png"
    path = companion_path(original)
    assert path == tmp_path / "forest.2.json"
    record = parse_companion(json.dumps(snapshot))
    path.write_bytes(serialize_companion(record))
    assert json.loads(path.read_bytes()) == snapshot
    assert read_form(json.loads(path.read_bytes())) is not None

    restored = parse_companion(path.read_bytes()).extra.steersman_output
    assert path.with_suffix(restored.original_suffix) == original
    assert (restored.batch_id, restored.batch_index, restored.batch_size) == (
        "run-a",
        1,
        3,
    )
    assert restored.prompt["7"].inputs["seed"] == restored.seed == 42


def test_workflow_one_without_form_or_versions(snapshot: dict[str, Any]) -> None:
    del (
        snapshot["extra"]["steersman"],
        snapshot["extra"]["steersman_output"]["versions"],
    )
    del snapshot["last_node_id"], snapshot["last_link_id"], snapshot["links"]
    snapshot.update(
        version=1.0,
        state=dict(lastGroupId=0, lastNodeId=7, lastLinkId=0, lastRerouteId=0),
    )
    record = parse_companion(json.dumps(snapshot))
    assert isinstance(record, Workflow1)
    assert parse_companion(serialize_companion(record)) == record
    record.extra.steersman_output.versions["backend"] = "2"
    record.links.append(
        Link(
            id=1, origin_id=7, origin_slot="0", target_id=8, target_slot=0, type="IMAGE"
        )
    )
    assert parse_companion(serialize_companion(record)) == record


def test_invalid_edit(snapshot: dict[str, Any]) -> None:
    record = parse_companion(json.dumps(snapshot))
    record.extra.steersman_output.batch_index = 3
    with pytest.raises(ValidationError, match="batch_index"):
        serialize_companion(record)


def test_link_slots(snapshot: dict[str, Any]) -> None:
    snapshot["links"] = [[1, 7, 0, 8, "0", "IMAGE"]]
    assert (
        json.loads(serialize_companion(parse_companion(json.dumps(snapshot))))
        == snapshot
    )


@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("version", 2),
        ("version", True),
        ("batch_index", 3),
        ("batch_index", -1),
        ("batch_size", 0),
        ("batch_id", " "),
        ("original_suffix", "../file"),
        ("original_suffix", ".JSON"),
        ("prompt", {}),
        ("prompt", {"7": {"inputs": {}}}),
        ("seed", False),
        ("favorite", "true"),
        ("tags", [3]),
        ("models", [{"name": "x"}]),
        ("resolved_inputs", []),
        ("versions", {"backend": 1}),
    ],
)
def test_invalid_output(snapshot: dict[str, Any], key: str, bad: object) -> None:
    snapshot["extra"]["steersman_output"][key] = bad
    with pytest.raises(ValueError, match=key):
        parse_companion(json.dumps(snapshot))


@pytest.mark.parametrize("key", ["nodes", "links", "extra", "version"])
def test_missing_workflow_field(snapshot: dict[str, Any], key: str) -> None:
    del snapshot[key]
    with pytest.raises(ValueError, match=key):
        parse_companion(json.dumps(snapshot))


def test_nonfinite_extension(snapshot: dict[str, Any]) -> None:
    snapshot["extension"] = float("nan")
    with pytest.raises(ValueError, match="Non-finite"):
        parse_companion(json.dumps(snapshot))


def test_companion_cannot_replace_itself() -> None:
    with pytest.raises(ValueError, match="reserved"):
        companion_path(Path("forest.json"))


def test_seed_required(snapshot: dict[str, Any]) -> None:
    del snapshot["extra"]["steersman_output"]["seed"]
    with pytest.raises(ValueError, match="seed"):
        parse_companion(json.dumps(snapshot))
