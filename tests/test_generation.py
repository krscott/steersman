import json
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, UnidentifiedImageError
from pydantic import JsonValue

from steersman.comfyui import ComfyUI, Document, ExecutionError
from steersman.companion import ModelReference, parse_companion
from steersman.form import Form
from steersman.generation import Export, generate
from steersman.project import discover

type Server = tuple[ComfyUI, list[tuple[str, int, bytes]]]
WORKFLOW = Path(__file__).parents[1] / "experiments/comfyui/workflow.json"
GET = "GET /comfy/userdata/workflows%2Fexample.json"
POST = ("POST /comfy/prompt", 200, b'{"prompt_id":"mine","node_errors":{}}')
HISTORY = "GET /comfy/history/mine"


@pytest.fixture
def expected_prompt() -> Document:
    prompt: Document = json.loads(
        Path(__file__).with_name("fixtures").joinpath("scaled.json").read_bytes()
    )
    return prompt


def image_bytes(fmt: str) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (160, 120), "red").save(buf, fmt)
    return buf.getvalue()


def history(*kinds: str) -> bytes:
    images = [dict(filename="same.png", type=kind) for kind in kinds]
    return json.dumps(
        {
            "mine": {
                "status": {"status_str": "success", "completed": True, "messages": []},
                "outputs": {"9": {"images": images}},
            }
        }
    ).encode()


def view(kind: str, data: bytes) -> tuple[str, int, bytes]:
    return (f"GET /comfy/view?filename=same.png&subfolder=&type={kind}", 200, data)


def test_saved_batch(server: Server, tmp_path: Path, expected_prompt: Document) -> None:
    client, script = server
    png, jpg = image_bytes("PNG"), image_bytes("JPEG")
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            POST,
            (HISTORY, 200, b"{}"),
            (HISTORY, 200, history("temp", "input", "output")),
            view("temp", png),
            view("output", jpg),
        ]
    )
    unrelated = tmp_path / "same.png"
    unrelated.write_bytes(b"keep")

    def export(graph: Document, form: Form | None, values: Document) -> Export:
        assert form is None and values == {}
        assert graph == json.loads(WORKFLOW.read_bytes())
        return Export(graph, expected_prompt, [], {"frontend": "1.62.3"})

    paths = generate(tmp_path, client, "example.json", export, polls=2)
    assert unrelated.read_bytes() == b"keep"
    assert [p.read_bytes() for p in paths] == [png, jpg]
    assert [p.suffix for p in paths] == [".png", ".jpg"]
    entries = discover(tmp_path)
    assert set(entries) == set(paths)
    for i, path in enumerate(paths):
        record = entries[path].companion
        output = record.extra.steersman_output
        assert entries[path].present and entries[path].preview
        assert output.batch_id == paths[0].parent.name
        assert (output.batch_index, output.batch_size) == (i, 2)
        assert output.seed is None and output.resolved_inputs == {}
        assert output.versions == {"frontend": "1.62.3"}
        assert output.model_dump()["prompt"] == expected_prompt
        assert (
            record.model_dump(mode="json")["nodes"]
            == json.loads(WORKFLOW.read_bytes())["nodes"]
        )


@pytest.mark.parametrize(
    ("seeds", "summary"),
    [
        ([0], 0),
        ([7, 7], 7),
        ([7, 8], None),
        ([7, ["1", 0]], None),
        ([-1], None),
        ([True], None),
    ],
)
def test_form(
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    seeds: list[JsonValue],
    summary: int | None,
) -> None:
    client, script = server
    graph: dict[str, Any] = json.loads(WORKFLOW.read_bytes())
    graph["nodes"][1]["widgets_values"][1] = 100
    graph["extra"]["steersman"] = {
        "version": 1,
        "fields": [
            dict(key="size", kind="integer", node_id=7, input="width"),
            dict(key="crop", kind="text", node_id=7, input="crop"),
        ],
    }
    script.extend(
        [
            (GET, 200, json.dumps(graph).encode()),
            POST,
            (HISTORY, 200, history("output")),
            view("output", image_bytes("PNG")),
        ]
    )
    models = [ModelReference(name="example", sources=["example/model"])]
    for i, seed in enumerate(seeds):
        expected_prompt[str(10 + i)] = {
            "class_type": "Example",
            "inputs": {"noise_seed" if i else "seed": seed, "model_name": "example"},
        }

    def export(saved: Document, form: Form | None, values: Document) -> Export:
        assert form and values == {"size": 160}
        resolved: Document = json.loads(WORKFLOW.read_bytes())
        resolved["extra"] = saved["extra"]
        return Export(resolved, expected_prompt, models, {})

    (path,) = generate(tmp_path, client, "example.json", export, {"size": 160})
    record = parse_companion(path.with_suffix(".json").read_bytes())
    output = record.extra.steersman_output
    assert record.nodes[1].model_dump()["widgets_values"][1] == 160
    assert output.seed == summary
    assert output.models == models
    assert output.resolved_inputs == {"size": 160, "crop": "center"}
    assert output.model_dump()["prompt"] == expected_prompt
    assert record.extra.model_dump()["steersman"] == graph["extra"]["steersman"]


@pytest.mark.parametrize("values", [{"unknown": 1}, {"size": True}, {"size": 200}, {}])
def test_invalid_mapping(
    server: Server, tmp_path: Path, expected_prompt: Document, values: Document
) -> None:
    client, script = server
    graph: dict[str, Any] = json.loads(WORKFLOW.read_bytes())
    graph["extra"]["steersman"] = {
        "version": 1,
        "fields": [
            dict(
                key="size",
                kind="integer",
                node_id=7,
                input="width" if values else "image",
            )
        ],
    }
    script.append((GET, 200, json.dumps(graph).encode()))
    with pytest.raises(ValueError):
        generate(
            tmp_path,
            client,
            "example.json",
            lambda g, f, v: Export(g, expected_prompt, [], {}),
            values,
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (b"{}", TimeoutError),
        (history(), ValueError),
        (
            history("output", "temp").replace(b"same.png", b"batch/saved.png", 1),
            ValueError,
        ),
        (
            b'{"mine":{"status":{"status_str":"error","completed":false,"messages":["private"]},"outputs":{}}}',
            ExecutionError,
        ),
    ],
)
def test_no_retry(
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    response: bytes,
    error: type[Exception],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, script = server
    script.extend([(GET, 200, WORKFLOW.read_bytes()), POST, (HISTORY, 200, response)])
    with pytest.raises(error) as failure:
        generate(
            tmp_path,
            client,
            "example.json",
            lambda g, f, v: Export(g, expected_prompt, [], {}),
            polls=1,
        )
    assert "private" not in str(failure.value) + caplog.text
    assert not list(tmp_path.iterdir())


def test_partial_batch(
    server: Server, tmp_path: Path, expected_prompt: Document
) -> None:
    client, script = server
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            POST,
            (HISTORY, 200, history("output", "temp")),
            view("output", image_bytes("PNG")),
            view("temp", b"invalid"),
        ]
    )
    with pytest.raises(UnidentifiedImageError):
        generate(
            tmp_path,
            client,
            "example.json",
            lambda g, f, v: Export(g, expected_prompt, [], {}),
        )
    (entry,) = discover(tmp_path).values()
    output = entry.companion.extra.steersman_output
    assert entry.present
    assert (output.batch_index, output.batch_size) == (0, 2)


def test_partial_acceptance(
    server: Server, tmp_path: Path, expected_prompt: Document
) -> None:
    client, script = server
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            (
                "POST /comfy/prompt",
                200,
                b'{"prompt_id":"mine","node_errors":{"9":"private"}}',
            ),
        ]
    )
    with pytest.raises(RuntimeError, match="mine") as error:
        generate(
            tmp_path,
            client,
            "example.json",
            lambda g, f, v: Export(g, expected_prompt, [], {}),
        )
    assert "private" not in str(error.value)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("order", [("9", "7"), ("7", "9")])
def test_stable_positions(
    server: Server, tmp_path: Path, expected_prompt: Document, order: tuple[str, str]
) -> None:
    client, script = server
    response = json.loads(history())
    kinds = {"9": "temp", "7": "output"}
    response["mine"]["outputs"] = {
        key: {"images": ["custom", {"filename": "same.png", "type": kinds[key]}]}
        for key in order
    }
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            POST,
            (HISTORY, 200, json.dumps(response).encode()),
            view("output", image_bytes("PNG")),
            view("temp", image_bytes("JPEG")),
        ]
    )
    paths = generate(
        tmp_path,
        client,
        "example.json",
        lambda g, f, v: Export(g, expected_prompt, [], {}),
    )
    assert [p.suffix for p in paths] == [".png", ".jpg"]
