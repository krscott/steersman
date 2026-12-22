import asyncio
import base64
import hashlib
import json
import os
import sys
from functools import partial
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image, UnidentifiedImageError
from pydantic import JsonValue

from steersman.__main__ import main
from steersman.comfyui import ComfyUI, Document, ExecutionError
from steersman.companion import ModelReference, PromptNode, parse_companion
from steersman.exporter import export_with_catalog, export_workflow
from steersman.form import Form, read_form
from steersman.generation import Export, generate, resolve
from steersman.lib import create_app
from steersman.model_files import ModelError, preflight
from steersman.project import discover
from steersman.upgrade import upgrade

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


def image_bytes(fmt: str, size: tuple[int, int] = (160, 120)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, "red").save(buf, fmt)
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


INFO = "GET /comfy/object_info"


@pytest.fixture
def catalog() -> dict[str, Any]:
    info: dict[str, Any] = json.loads(
        WORKFLOW.with_name("object_info.json").read_bytes()
    )
    for node in info.values():
        node["input_order"] = {"required": list(node["input"]["required"])}
    return info


@pytest.mark.parametrize("width", [None, 256])
def test_default_export(
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    catalog: dict[str, Any],
    width: int | None,
) -> None:
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["extra"] = {"frontendVersion": "1.2", "other": 42}
    overrides: Document = {}
    if width is not None:
        graph["version"] = 1
        graph["state"] = dict(
            lastGroupId=0, lastNodeId=9, lastLinkId=6, lastRerouteId=0
        )
        graph["links"] = [
            dict(
                zip(
                    (
                        "id",
                        "origin_id",
                        "origin_slot",
                        "target_id",
                        "target_slot",
                        "type",
                    ),
                    row,
                    strict=True,
                )
            )
            for row in graph["links"]
        ]
        graph["extra"]["steersman"] = dict(
            version=1,
            fields=[dict(key="size", kind="integer", node_id=7, input="width")],
        )
        overrides["size"] = width
        node: Any = expected_prompt["7"]
        node["inputs"]["width"] = width
    script.extend(
        [
            (GET, 200, json.dumps(graph).encode()),
            (INFO, 200, json.dumps(catalog).encode()),
            POST,
            (HISTORY, 200, history("output")),
            view("output", image_bytes("PNG")),
        ]
    )
    (path,) = generate(tmp_path, client, "example.json", overrides=overrides)
    record = json.loads(path.with_suffix(".json").read_bytes())
    assert record["nodes"][1]["widgets_values"] == ["area", width or 160, 120, "center"]
    assert record["extra"]["other"] == 42
    output = record["extra"]["steersman_output"]
    assert output["versions"] == {"comfy-cli": "1.32.0", "frontend": "1.2"}
    assert output["resolved_inputs"] == overrides


@pytest.mark.parametrize(
    "fault",
    [
        "order",
        "target",
        "kind",
        "node",
        "control",
        "group",
        "duplicate",
        "missing",
        "conflict",
        "case",
        "markers",
        "partial",
        "seed-markers",
        "alias",
    ],
)
def test_reject_export(
    server: Server,
    tmp_path: Path,
    catalog: dict[str, Any],
    fault: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    field = dict(
        key="size",
        kind="text" if fault == "kind" else "integer",
        node_id=7,
        input="missing" if fault == "target" else "width",
    )
    graph["extra"] = {"steersman": dict(version=1, fields=[field])}
    if fault == "order":
        del catalog["ImageScale"]["input_order"]
    if fault == "node":
        del catalog["EmptyImage"]
    if fault == "seed-markers":
        names = ["seed", "steps", "cfg"]
        graph["nodes"].append(
            dict(
                id=10,
                type="KSampler",
                inputs=[dict(name=n, widget=dict(name=n)) for n in names],
                widgets_values=[123, "fixed", 30, 7],
                pos=[0, 0],
                size=[120, 120],
                order=0,
                mode=0,
                flags={},
                properties={},
            )
        )
        settings = dict(
            seed=["INT", {"control_after_generate": True}],
            strength=["INT"],
            steps=["INT"],
            cfg=["FLOAT", {"default": 8}],
        )
        catalog["KSampler"] = dict(
            input=dict(required=settings),
            input_order=dict(required=list(settings)),
            output=[],
        )
    if fault == "control":
        graph["nodes"].append(
            dict(
                id=10,
                type="KSampler",
                widgets_values=[0, True, 20, 7.0, "private-value"],
            )
        )
        inputs = {
            "seed": ["INT", {"control_after_generate": True}],
            "steps": ["INT"],
            "cfg": ["FLOAT"],
            "sampler_name": ["STRING"],
        }
        catalog["KSampler"] = dict(
            input=dict(required=inputs),
            input_order=dict(required=list(inputs)),
            output=[],
        )
    if fault == "duplicate":
        graph["links"].append([6, 2, 0, 9, 0, "IMAGE"])
    if fault == "missing":
        graph["nodes"][1]["inputs"].append(dict(name="height", type="INT", link=7))
    if fault == "conflict":
        graph["nodes"][0]["widgets_values_form"] = dict(
            order=["height", "width", "batch_size", "color"]
        )
    if fault == "alias":
        graph["nodes"][0]["properties"]["Node name for S&R"] = "ImageScale"
    if fault in ("markers", "partial"):
        spec = catalog["EmptyImage"]
        order = spec["input_order"]["required"]
        graph["nodes"][0]["inputs"] = [dict(name=k, widget=dict(name=k)) for k in order]
        if fault == "partial":
            graph["nodes"][0]["inputs"] = graph["nodes"][0]["inputs"][::2]
        order.insert(2, "new")
        spec["input"]["required"]["new"] = ["INT", {"default": 32}]
    if fault == "case":
        catalog["ImageScale"]["input"]["required"]["crop"] = [["CENTER", "Center"]]
    if fault == "group":
        caplog.set_level("CRITICAL", logger="comfy_cli.workflow_to_api")
        graph["extra"]["groupNodes"] = {"private-value": {}}
    script.extend(
        [
            (GET, 200, json.dumps(graph).encode()),
            (INFO, 200, json.dumps(catalog).encode()),
        ]
    )
    with pytest.raises(ValueError) as error:
        generate(
            tmp_path,
            client,
            "example.json",
            overrides={"size": "private-value" if fault == "kind" else 256},
        )
    assert "private-value" not in str(error.value) + caplog.text
    if fault == "case":
        assert "Reselect the exact option" in str(error.value)


@pytest.mark.parametrize("switch_mode", [False, True])
def test_dynamic_export(
    switch_mode: bool,
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    client, script = server
    fields = [dict(key="seed", kind="integer", node_id=1, input="sampling_mode.seed")]
    graph: dict[str, Any] = dict(
        version=0.4,
        last_node_id=1,
        last_link_id=0,
        nodes=[
            dict(
                pos=[0, 0],
                size=[100, 100],
                order=0,
                mode=0,
                flags={},
                properties={},
                id=1,
                type="TextGenerate",
                widgets_values=["hello", "on", 0.7, 123],
            )
        ],
        links=[],
        extra=dict(steersman=dict(version=1, fields=fields)),
    )
    options: list[dict[str, Any]] = [
        dict(key="on", inputs=dict(required=dict(temperature=["FLOAT"], seed=["INT"])))
    ]
    inputs = dict(
        prompt=["STRING"],
        sampling_mode=["COMFY_DYNAMICCOMBO_V3", dict(options=options)],
    )
    info: dict[str, Any] = dict(
        TextGenerate=dict(
            input=dict(required=inputs),
            input_order=dict(required=list(inputs)),
            output=[],
            output_node=True,
        )
    )
    expected_prompt.clear()
    expected_prompt["1"] = {
        "class_type": "TextGenerate",
        "inputs": {
            "prompt": "hello",
            "sampling_mode": "on",
            "sampling_mode.temperature": 0.7,
            "sampling_mode.seed": 0,
        },
        "_meta": {"title": "TextGenerate"},
    }
    if not switch_mode:
        script.extend(
            [
                (GET, 200, json.dumps(graph).encode()),
                (INFO, 200, json.dumps(info).encode()),
                POST,
                (HISTORY, 200, history("output")),
                view("output", image_bytes("PNG")),
            ]
        )
        (path,) = generate(tmp_path, client, "example.json", overrides={"seed": 0})
        assert (
            json.loads(path.with_suffix(".json").read_bytes())["nodes"][0][
                "widgets_values"
            ][-1]
            == 0
        )
        return

    # Switching options rebuilds dependent widgets with their new defaults.
    fields.append(dict(key="mode", kind="text", node_id=1, input="sampling_mode"))
    options.append(
        dict(
            key="other",
            inputs=dict(
                required=dict(
                    temperature=["FLOAT", {"default": 0.7}],
                    seed=["INT", {"default": 42}],
                )
            ),
        )
    )
    expected: Any = expected_prompt["1"]
    expected["inputs"]["sampling_mode"] = "other"
    expected["inputs"]["sampling_mode.seed"] = 123
    script.extend(
        [(GET, 200, json.dumps(graph).encode()), (INFO, 200, json.dumps(info).encode())]
        * 2
        + [POST, (HISTORY, 200, history("output")), view("output", image_bytes("PNG"))]
    )
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path_factory.mktemp("static"))
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
        ) as app:
            form = (await app.get("/api/form?path=example.json")).json()
            assert form.pop("batch_size") is None and form.pop("batch_key") is None
            values = {field["key"]: field["value"] for field in form.pop("fields")}
            assert values == {"mode": "on", "seed": "123"}
            values["mode"] = "other"
            result = await app.post(
                "/api/generate",
                headers={"Origin": origin, "X-Steersman": "generate"},
                json=dict(**form, values=values),
            )
            assert result.status_code == 200, result.text

    asyncio.run(check())

    # In a named widget map the old selector's hidden children must not
    # override the new defaults when preserving unrelated extension keys.
    fields.pop(0)
    graph["nodes"][0]["widgets_values"] = {
        "prompt": "hello",
        "sampling_mode": "on",
        "sampling_mode.temperature": 0.3,
        "sampling_mode.seed": 123,
        "preview": {"keep": True},
    }
    _, output = resolve(graph, partial(export_with_catalog, info), {})
    graph["extra"]["steersman_output"] = output.model_dump()
    (tmp_path / "named.json").write_text(json.dumps(graph))
    script.extend([(INFO, 200, json.dumps(info).encode())] * 2)

    async def check_named() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
        ) as app:
            images = (await app.get("/api/project")).json()["images"]
            source = next(
                item["source"] for item in images if item["name"] == "named.png"
            )
            form = (await app.get("/api/form", params={"path": source})).json()
            assert form["fields"][0]["value"] == "on"
            result = await app.post(
                "/api/generate",
                headers={"Origin": origin, "X-Steersman": "generate"},
                json=dict(**form, values={"mode": "other"}),
            )
            assert result.status_code == 422 and "other saved inputs" in result.text

    asyncio.run(check_named())


def test_model_override(server: Server, catalog: dict[str, Any]) -> None:
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["extra"] = dict(
        steersman=dict(
            version=1,
            fields=[dict(key="model", kind="text", node_id=10, input="ckpt_name")],
        )
    )
    graph["nodes"].append(
        dict(
            id=10,
            type="CheckpointLoaderSimple",
            widgets_values=["old.ckpt"],
            properties=dict(
                models=[
                    dict(name="old.ckpt", url="old"),
                    dict(name="new.ckpt", url="new"),
                    {},
                ]
            ),
        )
    )
    catalog["CheckpointLoaderSimple"] = dict(
        input=dict(required=dict(ckpt_name=[["old.ckpt", "new.ckpt"]])),
        input_order=dict(required=["ckpt_name"]),
        output=["MODEL"],
    )
    script.append((INFO, 200, json.dumps(catalog).encode()))
    result = export_workflow(client, graph, read_form(graph), {"model": "new.ckpt"})
    assert result.models == [ModelReference(name="new.ckpt", sources=["new"])]


@pytest.mark.parametrize("annotated", [False, True])
def test_generator(
    workflow_posts: list[bytes],
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    catalog: dict[str, Any],
    annotated: bool,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path_factory.mktemp("static"))
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["extra"]["other"] = 42
    saved = 2**63 + 1
    if annotated:
        graph["extra"]["steersman"] = dict(
            version=1,
            fields=[
                dict(key="size", kind="integer", node_id=7, input="width"),
                dict(key="Images", kind="integer", node_id=2, input="batch_size"),
            ],
        )
        graph["nodes"][1]["widgets_values"][1] = saved
        node: Any = expected_prompt["7"]
        node["inputs"]["width"] = saved + 2
        node = expected_prompt["2"]
        node["inputs"]["batch_size"] = 3
    workflow = (GET, 200, json.dumps(graph).encode())
    info = (INFO, 200, json.dumps(catalog).encode())
    catalog["EmptyImage"]["input_order"]["required"] = [
        "width",
        "batch_size",
        "height",
        "color",
    ]
    changed = (INFO, 200, json.dumps(catalog).encode())
    png = image_bytes("PNG")
    script.extend(
        [
            (
                "GET /comfy/userdata?dir=workflows&recurse=true",
                200,
                b'["example.json"]',
            ),
            workflow,
            info,
            workflow,
            changed,
            workflow,
            info,
            (POST[0], 400, b"private"),
            workflow,
            info,
            POST,
            (
                HISTORY,
                200,
                b'{"mine":{"status":{"status_str":"error","completed":false,"messages":["private"]},"outputs":{}}}',
            ),
            workflow,
            info,
            POST,
            (HISTORY, 200, history("output")),
            view("output", png),
            workflow,
            info,
            POST,
            (HISTORY, 200, history("output")),
            view("output", png),
            ("GET /comfy/userdata?dir=workflows&recurse=true", 503, b"private"),
        ]
    )
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
        ) as app:
            assert (await app.get("/api/workflows")).json() == ["example.json"]
            form = (await app.get("/api/form?path=example.json")).json()
            assert form.pop("batch_size") == "2"
            assert form.pop("batch_key") == ("Images" if annotated else None)
            assert form.pop("fields") == (
                [
                    dict(key="size", kind="integer", value=str(saved)),
                    dict(key="Images", kind="integer", value="2"),
                ]
                if annotated
                else []
            )
            job = dict(
                **form,
                values={"size": str(saved + 2), "Images": "3"} if annotated else {},
            )
            url = "/api/generate"
            assert (await app.post(url, json=job)).status_code == 403
            app.headers["X-Steersman"] = "generate"
            app.headers["Origin"] = "http://127.0.0.1:9999"
            assert (await app.post(url, json=job)).status_code == 403
            app.headers["Origin"] = origin
            assert (await app.post(url, json=job)).status_code == 409
            rejected = await app.post(url, json=job)
            assert rejected.status_code == 422 and "rejected" in rejected.text
            failed = await app.post(url, json=job)
            assert failed.status_code == 502 and "mine failed" in failed.text
            assert "private" not in rejected.text + failed.text
            response = await app.post(url, json=job)
            assert response.status_code == 200, response.text
            (item,) = response.json()
            assert (await app.get(item["original"])).content == png
            assert (await app.get(item["preview"])).status_code == 200
            (newest,) = (await app.post(url, json=job)).json()
            assert newest["name"] != item["name"]
            failure = await app.get("/api/workflows")
            assert failure.status_code == 502 and "private" not in failure.text
            assert (await app.get("/api/project")).json()["images"] == [newest, item]

            original = tmp_path / item["name"]
            metadata = original.with_suffix(".json")
            before = metadata.read_bytes()
            if annotated:
                original.unlink()
            listing = "GET /comfy/userdata?dir=workflows&recurse=true"
            graph["nodes"][0]["pos"] = [500, 600]
            candidate = json.dumps(graph).encode()
            graph["nodes"][0]["widgets_values"][0] += 1
            different = json.dumps(graph).encode()
            remapped = json.loads(candidate)
            remapped["extra"]["steersman"] = dict(
                version=1,
                fields=[dict(key="size", kind="integer", node_id=7, input="height")],
            )
            rewired = json.loads(candidate)
            rewired["links"][1][1] = 2
            rewired["nodes"][0]["outputs"][0]["links"].append(6)
            rewired["nodes"][1]["outputs"][0]["links"] = []
            prefix = "GET /comfy/userdata/workflows%2F"
            script.extend(
                [
                    changed,
                    info,
                    (
                        listing,
                        200,
                        b'["z.json","example.json","bad.json","a.json","c.json","d.json"]',
                    ),
                    info,
                    (prefix + "a.json", 200, different),
                    (prefix + "bad.json", 503, b"offline"),
                    (prefix + "c.json", 200, json.dumps(remapped).encode()),
                    (prefix + "d.json", 200, json.dumps(rewired).encode()),
                    (GET, 200, candidate),
                    info,
                    (prefix + "bad.json", 200, b"{}"),
                    info,
                    POST,
                    (HISTORY, 200, history("output")),
                    view("output", png),
                ]
            )
            params = {"path": item["source"]}
            stale = await app.get("/api/form", params=params)
            assert stale.status_code == 409
            # A failed listing leaves the snapshot usable.
            assert (await app.get("/api/form", params=params)).json()["matched"] is None
            await app.get("/api/workflows")
            copied = (await app.get("/api/form", params=params)).json()
            assert copied["matched"] == "example.json"
            # Valid comparisons are cached. A failed read is retried.
            assert (await app.get("/api/form", params=params)).json() == copied
            assert {f["key"]: f["value"] for f in copied["fields"]} == job["values"]
            job.update(path=item["source"], revision=copied["revision"])
            (other,) = (await app.post(url, json=job)).json()
            assert other["batch_id"] != item["batch_id"]
            assert original.exists() != annotated
            assert metadata.read_bytes() == before

            script.extend(
                [(listing, 200, b'["example.json"]'), info, (GET, 200, different)]
            )
            await app.get("/api/workflows")
            assert (await app.get("/api/form", params=params)).json()["matched"] is None

            assert (
                await app.post("/api/save", json=dict(job, name="test"))
            ).status_code == 403
            app.headers["X-Steersman"] = "save"
            save = "POST /comfy/userdata/workflows%2Ftest.json?overwrite=false"
            script.extend(
                [
                    info,
                    (save, 200, b'"workflows/test.json"'),
                    info,
                    (save, 409, b"private"),
                ]
            )
            if annotated:
                job["values"]["size"] = str(saved + 6)
            assert (
                await app.post("/api/save", json=dict(job, name="test"))
            ).json() == "test.json"
            stored = json.loads(workflow_posts[0])
            assert stored["extra"] == graph["extra"]
            if annotated:
                assert stored["nodes"][1]["widgets_values"][1] == saved + 6
            conflict = await app.post("/api/save", json=dict(job, name="test"))
            assert conflict.status_code == 409 and "private" not in conflict.text
            assert metadata.read_bytes() == before
            script.extend([info, (prefix + "test.json", 200, workflow_posts[0])])
            assert (await app.get("/api/form", params=params)).json()[
                "matched"
            ] == "test.json"
            metadata.write_bytes(before + b" ")
            assert (
                await app.post("/api/save", json=dict(job, name="test"))
            ).status_code == 409

    asyncio.run(check())


@pytest.mark.parametrize("target", ["crop", "upscale_method"])
def test_seed_requires_int_widget(catalog: dict[str, Any], target: str) -> None:
    graph = json.loads(WORKFLOW.read_bytes())
    fields = [dict(key="Seed", kind="seed", node_id=7, input=target)]
    graph["extra"]["steersman"] = dict(version=1, fields=fields)
    with pytest.raises(ValueError, match="form target and kind"):
        export_with_catalog(catalog, graph, read_form(graph), {})


def test_form_presets(
    server: Server,
    tmp_path: Path,
    catalog: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path_factory.mktemp("static"))
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    fields = [
        dict(key=key, kind="integer", node_id=7, input=key.lower())
        for key in ("Width", "Height")
    ]
    preset = dict(key="Size", fields=["Width", "Height"], options=[[160, 120], [8, 8]])
    graph["extra"]["steersman"] = dict(version=1, fields=fields, presets=[preset])
    script.extend(
        [
            (GET, 200, json.dumps(graph).encode()),
            (INFO, 200, json.dumps(catalog).encode()),
        ]
    )

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url="http://127.0.0.1:1234",
        ) as app:
            form = (await app.get("/api/form?path=example.json")).json()
            assert form["presets"] == [
                dict(
                    key="Size",
                    fields=["Width", "Height"],
                    options=[["160", "120"], ["8", "8"]],
                )
            ]

    asyncio.run(check())


def test_seed_field(
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    catalog: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path_factory.mktemp("static"))
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["extra"]["steersman"] = dict(
        version=1, fields=[dict(key="Seed", kind="seed", node_id=2, input="color")]
    )
    node: Any = expected_prompt["2"]
    node["inputs"]["color"] = 7
    workflow = (GET, 200, json.dumps(graph).encode())
    info = (INFO, 200, json.dumps(catalog).encode())
    script.extend(
        [
            workflow,
            info,
            workflow,
            info,
            workflow,
            info,
            workflow,
            info,
            POST,
            (HISTORY, 200, history("output")),
            view("output", image_bytes("PNG")),
        ]
    )
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
            headers={"X-Steersman": "generate", "Origin": origin},
        ) as app:
            form = (await app.get("/api/form?path=example.json")).json()
            assert form["fields"] == [dict(key="Seed", kind="seed", value="16711680")]
            job = dict(path=form["path"], revision=form["revision"])
            for bad in ("x", " "):
                rejected = await app.post(
                    "/api/generate", json=dict(job, values={"Seed": bad})
                )
                assert rejected.status_code == 422 and "Seed (seed)" in rejected.text
            response = await app.post(
                "/api/generate", json=dict(job, values={"Seed": "7"})
            )
            assert response.status_code == 200, response.text
            (item,) = response.json()
            assert json.loads(item["inputs"]) == {"Seed": 7}

    asyncio.run(check())


@pytest.mark.parametrize("failure", ["timeout", "disconnect", 408, 502, 504])
def test_copy_stops_discovery_on_outage(
    failure: str | int,
    tmp_path: Path,
    catalog: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    graph = json.loads(WORKFLOW.read_bytes())
    _, output = resolve(graph, partial(export_with_catalog, catalog), {})
    graph["extra"]["steersman_output"] = output.model_dump()
    (tmp_path / "source.json").write_text(json.dumps(graph))
    reads: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/object_info":
            return httpx.Response(200, json=catalog)
        if request.url.path == "/userdata":
            return httpx.Response(200, json=["a.json", "b.json"])
        reads.append(request.url.path)
        if isinstance(failure, int):
            return httpx.Response(failure)
        if failure == "disconnect":
            raise httpx.RemoteProtocolError("disconnected")
        raise httpx.ReadTimeout("offline")

    async def check(client: ComfyUI) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url="http://127.0.0.1",
        ) as app:
            await app.get("/api/workflows")
            (item,) = (await app.get("/api/project")).json()["images"]
            response = await app.get("/api/form", params={"path": item["source"]})
            assert response.json()["matched"] is None
            assert reads == ["/userdata/workflows/a.json"]

    with httpx.Client(
        base_url="http://comfy.invalid", transport=httpx.MockTransport(respond)
    ) as client:
        asyncio.run(check(ComfyUI(client)))


def test_named_widget_copy(
    workflow_posts: list[bytes],
    server: Server,
    tmp_path: Path,
    catalog: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["nodes"][1]["widgets_values"] = dict(
        upscale_method="area",
        width=160,
        height=120,
        crop="center",
        custom="keep",
        videopreview={"keep": True},
    )
    graph["extra"]["steersman"] = dict(
        version=1,
        fields=[
            dict(key="size", kind="integer", node_id=7, input="width"),
            dict(key="batch", kind="integer", node_id=2, input="batch_size"),
        ],
    )
    _, output = resolve(graph, partial(export_with_catalog, catalog), {})
    graph["extra"]["steersman_output"] = output.model_dump()
    (tmp_path / "source.json").write_text(json.dumps(graph))
    info = INFO, 200, json.dumps(catalog).encode()
    script.append(info)
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
        ) as app:
            (item,) = (await app.get("/api/project")).json()["images"]
            form = (await app.get("/api/form", params={"path": item["source"]})).json()
            assert form["fields"][0]["value"] == "160"
            for name, size in [("same", "160"), ("edited", "170")]:
                script.extend(
                    [
                        info,
                        (
                            f"POST /comfy/userdata/workflows%2F{name}.json?overwrite=false",
                            200,
                            json.dumps(f"workflows/{name}.json").encode(),
                        ),
                    ]
                )
                result = await app.post(
                    "/api/save",
                    headers={"Origin": origin, "X-Steersman": "save"},
                    json=dict(**form, values={"size": size, "batch": "3"}, name=name),
                )
                assert result.status_code == 200, result.text
                stored = json.loads(workflow_posts[-1])
                assert stored["nodes"][1]["widgets_values"] == graph["nodes"][1][
                    "widgets_values"
                ] | {"width": int(size)}
                assert stored["nodes"][0]["widgets_values"][2] == 3

    asyncio.run(check())


def test_replay(
    server: Server,
    tmp_path: Path,
    expected_prompt: Document,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    client, script = server
    png, jpg = image_bytes("PNG"), image_bytes("JPEG")
    batch = (HISTORY, 200, history("temp", "output"))
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            POST,
            batch,
            view("temp", jpg),
            view("output", png),
        ]
    )
    first, target = generate(
        tmp_path,
        client,
        "example.json",
        lambda graph, form, values: Export(graph, expected_prompt, [], {}),
    )
    companion = target.with_suffix(".json")
    record = json.loads(companion.read_bytes())
    record["extra"]["steersman_output"].update(tags=["keep"], favorite=True)
    record["extra"]["steersman"] = {"invalid": "unused"}
    companion.write_text(json.dumps(record))
    discover(tmp_path)
    target.unlink()
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    # The server has no saved workflow or catalog after restart.
    script.extend(
        [
            POST,
            (HISTORY, 200, history("output")),
            POST,
            (HISTORY, 200, batch[2].replace(b'"9"', b'"10"')),
            POST,
            batch,
            view("output", jpg),
            POST,
            batch,
            view("output", png[:-12]),
            POST,
            batch,
            view("output", png + b"changed"),
        ]
    )
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
        ) as app:
            sibling, item = (await app.get("/api/project")).json()["images"]
            url = item["replay"]
            assert not item["original"] and item["preview"]
            assert (await app.post(url)).status_code == 403
            app.headers.update(
                {"Origin": "http://example.org", "X-Steersman": "replay"}
            )
            assert (await app.post(url)).status_code == 403
            app.headers["Origin"] = origin
            prompt = record["extra"]["steersman_output"]["prompt"]
            prompt["2"]["inputs"]["batch_size"] = 2.0
            companion.write_text(json.dumps(record))
            assert (await app.post(url)).status_code == 409
            companion.write_bytes(before[companion])
            target.symlink_to(first)
            assert (await app.post(url)).status_code == 409
            target.unlink()
            for reason in ["Expected 2", "producing node", "Expected .png"]:
                error = await app.post(url)
                assert error.status_code == 409 and reason in error.text
                assert not target.exists()
            assert (await app.post(url)).status_code == 502
            assert not target.exists()
            restored = (await app.post(url)).json()
            assert target.stat().st_mode == first.stat().st_mode
            assert restored["changed"] and restored["replay"] is None
            assert restored["tags"] == ["keep"] and restored["favorite"]
            assert (await app.get(restored["original"])).content == png + b"changed"
            assert (await app.get("/api/project")).json()["images"] == [
                sibling,
                restored,
            ]
            assert (await app.post(url)).status_code == 409

    asyncio.run(check())
    assert {
        path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    } == before | {target: png + b"changed"}


def media_workflow(catalog: dict[str, Any]) -> dict[str, Any]:
    graph: dict[str, Any] = json.loads(WORKFLOW.read_bytes())
    node = graph["nodes"][0]
    node.update(type="LoadImage", widgets_values=["gone.png", "image"])
    graph["extra"] = dict(
        steersman=dict(
            version=1,
            fields=[dict(key="photo", kind="media", node_id=2, input="image")],
        )
    )
    catalog["LoadImage"] = dict(
        input=dict(required=dict(image=[["other.png"], {"image_upload": True}])),
        input_order=dict(required=["image"]),
        output=["IMAGE", "MASK"],
    )
    return graph


@pytest.mark.parametrize(
    "spec",
    [
        [["gone.png"]],
        [["gone.png"], {}],
        [["NEW.PNG"], {"image_upload": True}],
        [[], {"image_upload": True}],
        ["COMBO", {"image_upload": True}],
        ["COMBO", {"image_upload": True, "options": None}],
        ["COMBO"],
    ],
)
def test_media_export(catalog: dict[str, Any], spec: list[Any]) -> None:
    graph = media_workflow(catalog)
    catalog["LoadImage"]["input"]["required"]["image"] = spec
    if len(spec) == 1 or not spec[1].get("image_upload"):
        graph["nodes"][0]["widgets_values"] = ["gone.png"]
    _, output = resolve(
        graph, partial(export_with_catalog, catalog), {"photo": "new.png"}
    )
    assert output.resolved_inputs == {"photo": "new.png"}


@pytest.mark.parametrize(
    "spec",
    [
        [[], {"image_upload": True}],
        [["z.png"], {"image_upload": True}],
        ["COMBO", {"image_upload": True, "options": ["z.png"], "default": "z.png"}],
    ],
)
@pytest.mark.parametrize(
    "loader,widgets",
    [("LoadImage", []), ("LoadImage", {"upload": "image"}), ("LoadImageMask", [])],
)
def test_no_invented_image_default(
    catalog: dict[str, Any], spec: list[Any], loader: str, widgets: object
) -> None:
    graph = media_workflow(catalog)
    catalog["LoadImage"]["input"]["required"]["image"] = spec
    catalog[loader] = catalog["LoadImage"]
    graph["nodes"].extend(
        [
            dict(
                graph["nodes"][0],
                type=loader,
                id=10,
                widgets_values=widgets,
                outputs=[dict(name="IMAGE", type="IMAGE", links=[7])],
            ),
            dict(
                graph["nodes"][2],
                id=11,
                inputs=[dict(name="images", type="IMAGE", link=7)],
            ),
        ]
    )
    graph["links"].append([7, 10, 0, 11, 0, "IMAGE"])
    export = partial(export_with_catalog, catalog)
    with pytest.raises(ValueError):
        resolve(graph, export, {"photo": "new.png"})
    graph["nodes"][3]["inputs"] = [dict(name="image", type="COMBO", link=8)]
    graph["nodes"].append(
        dict(
            graph["nodes"][0],
            id=12,
            type="PrimitiveNode",
            mode=4,
            widgets_values=["explicit.png"],
            outputs=[dict(name="COMBO", type="COMBO", links=[8])],
        )
    )
    graph["links"].append([8, 12, 0, 10, 0, "COMBO"])
    with pytest.raises(ValueError):
        resolve(graph, export, {"photo": "new.png"})
    graph["nodes"][-1]["mode"] = 0
    _, output = resolve(graph, export, {"photo": "new.png"})
    assert output.prompt["10"].inputs["image"] == "explicit.png"
    graph["nodes"][-1]["widgets_values"] = [" "]
    with pytest.raises(ValueError):
        resolve(graph, export, {"photo": "new.png"})


def test_source_images(
    tmp_path: Path, catalog: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    graph = media_workflow(catalog)
    graph["extra"]["steersman"]["fields"].append(
        dict(key="width", kind="integer", node_id=7, input="width")
    )
    graph["nodes"][1]["widgets_values"] = dict(
        upscale_method="area", width=160, height=120, crop="center", extension="keep"
    )
    graph["nodes"][0]["widgets_values"] = {
        "image": "gone.png",
        "upload": "image",
        "extension": "keep",
    }
    png = image_bytes("PNG")
    digest = hashlib.sha256(png).hexdigest()
    name = f"steersman-{digest}.png"
    posts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            posts.append(path)
        match path:
            case "/userdata/workflows/example.json":
                return httpx.Response(200, json=graph)
            case "/userdata":
                return httpx.Response(200, json=["example.json"])
            case "/object_info":
                return httpx.Response(200, json=catalog)
            case "/upload/image":
                assert png in request.content
                assert f'name="image"; filename="{name}"'.encode() in request.content
                return httpx.Response(
                    200,
                    json=dict(
                        name=name if len(posts) > 1 else "unexpected.png",
                        type="input",
                        subfolder="",
                    ),
                )
            case "/prompt":
                assert (
                    json.loads(request.content)["prompt"]["2"]["inputs"]["image"]
                    == name
                )
                return httpx.Response(200, content=POST[2])
            case "/history/mine":
                return httpx.Response(200, content=history("output"))
            case "/view":
                return httpx.Response(200, content=png)
            case _:
                raise AssertionError(path)

    async def check(client: ComfyUI) -> None:
        origin = "http://127.0.0.1"
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
            headers={"Origin": origin, "X-Steersman": "generate"},
        ) as app:
            compatible = await app.get("/api/compatible?kind=media")
            assert compatible.json() == {"example.json": ["photo"]}
            form = (await app.get("/api/form?path=example.json")).json()
            job = dict(
                path=form["path"],
                revision=form["revision"],
                values={"photo": str(tmp_path / "private.png"), "width": "160"},
            )
            assert (await app.post("/api/generate", json=job)).status_code == 422
            mpo = BytesIO()
            Image.new("RGB", (3, 3)).save(
                mpo, "MPO", save_all=True, append_images=[Image.new("RGB", (3, 3))]
            )
            job["uploads"] = {"photo": base64.b64encode(mpo.getvalue()).decode()}
            assert (await app.post("/api/generate", json=job)).status_code == 422
            assert not posts
            job["uploads"] = {"photo": base64.b64encode(png).decode()}
            assert (await app.post("/api/generate", json=job)).status_code == 502
            assert posts == ["/upload/image"]
            response = await app.post("/api/generate", json=job)
            assert response.status_code == 200, response.text
            item = response.json()[0]
            copied = (
                await app.get("/api/form", params={"path": item["source"]})
            ).json()
            assert copied["sources"] == {"photo": {"path": name, "sha256": digest}}
            assert copied["fields"][0]["value"] == name
            save = await app.post(
                "/api/save",
                headers={"X-Steersman": "save"},
                json={
                    **copied,
                    "values": {"photo": "private/path.png", "width": "160"},
                    "name": "Copy",
                },
            )
            assert save.status_code == 422
            job.pop("uploads")
            job["project_inputs"] = {"photo": item["source"]}
            result = await app.post("/api/generate", json=job)
            assert result.status_code == 200, result.text
            (child,) = result.json()
            assert child["dependencies"] == [item["name"]]
            path = tmp_path / child["name"]
            assert len(list(path.parent.iterdir())) == 2
            source = parse_companion(
                path.with_suffix(".json").read_bytes()
            ).extra.steersman_output.sources["photo"]
            assert source.path == "../" + item["name"] and source.sha256 == digest
            assert posts == [
                "/upload/image",
                "/upload/image",
                "/prompt",
                "/upload/image",
                "/prompt",
            ]

    with httpx.Client(
        base_url="http://example.test", transport=httpx.MockTransport(handler)
    ) as http:
        client = ComfyUI(http)
        asyncio.run(check(client))
        original = next(
            path for path in discover(tmp_path) if (path.parent / name).exists()
        )
        source = original.parent / name
        assert source.read_bytes() == png
        undecodable = tmp_path / "bad\udce9.png"
        undecodable.write_bytes(png)
        with pytest.raises(ValueError):
            generate(tmp_path, client, "example.json", sources={"photo": undecodable})
        assert posts == [
            "/upload/image",
            "/upload/image",
            "/prompt",
            "/upload/image",
            "/prompt",
        ]
        (other,) = generate(tmp_path, client, "example.json", sources={"photo": source})
        for path in (original, other):
            assert json.loads(path.with_suffix(".json").read_bytes())["nodes"][0][
                "widgets_values"
            ] == {"image": name, "upload": "image", "extension": "keep"}
            output = parse_companion(
                path.with_suffix(".json").read_bytes()
            ).extra.steersman_output
            assert output.resolved_inputs == {"photo": name, "width": 160}
            assert output.prompt["7"].inputs["extension"] == "keep"
            assert (
                json.loads(path.with_suffix(".json").read_bytes())["nodes"][1][
                    "widgets_values"
                ]
                == graph["nodes"][1]["widgets_values"]
            )
            assert output.sources["photo"].sha256 == digest
            assert not Path(output.sources["photo"].path).is_absolute()
            assert (path.parent / output.sources["photo"].path).resolve() == source


@pytest.mark.parametrize("pinned_step", [None, 0, 1, 2])
def test_recursive_replay(
    pinned_step: int | None,
    tmp_path: Path,
    catalog: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    graph = media_workflow(catalog)
    png = image_bytes("PNG")
    external = tmp_path / "source.png"
    external.write_bytes(png)
    uploads: list[str] = []
    submissions: list[str] = []
    result = png

    def handler(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/userdata/workflows/example.json":
                return httpx.Response(200, json=graph)
            case "/object_info":
                return httpx.Response(200, json=catalog)
            case "/upload/image":
                name = request.content.split(b'filename="')[1].split(b'"')[0].decode()
                uploads.append(name)
                return httpx.Response(
                    200, json=dict(name=name, type="input", subfolder="")
                )
            case "/prompt":
                submissions.append(uploads[-1])
                assert (
                    json.loads(request.content)["prompt"]["2"]["inputs"]["image"]
                    == uploads[-1]
                )
                return httpx.Response(200, content=POST[2])
            case "/history/mine":
                return httpx.Response(200, content=history("output"))
            case "/view":
                return httpx.Response(200, content=result)
            case _:
                raise AssertionError(request.url)

    async def check(client: ComfyUI) -> None:
        nonlocal result
        paths = [external]
        for _ in range(3):
            paths.extend(
                generate(project, client, "example.json", sources={"photo": paths[-1]})
            )
        _, first, middle, target = paths
        uploads.clear()
        submissions.clear()
        if pinned_step is not None:
            pinned = paths[1 + pinned_step].with_suffix(".json")
            saved = json.loads(pinned.read_bytes())
            output = saved["extra"]["steersman_output"]
            output["model_pins"] = [
                dict(
                    model=dict(folder="checkpoints", name="test.safetensors"),
                    sha256="a" * 64,
                )
            ]
            output["prompt"]["15"] = dict(
                class_type="CheckpointLoaderSimple",
                inputs=dict(ckpt_name="test.safetensors"),
            )
            output["prompt"]["17"] = dict(
                class_type="Sink", inputs=dict(model=["15", 0])
            )
            pinned.write_text(json.dumps(saved))
        for path in paths[1:]:
            path.unlink()
        companion = first.with_suffix(".json")
        record = json.loads(companion.read_bytes())
        source = record["extra"]["steersman_output"]["sources"]["photo"]
        origin = "http://127.0.0.1"
        monkeypatch.chdir(tmp_path)
        (project / "nested").mkdir()
        Path("alias").symlink_to(project / "nested", target_is_directory=True)
        for dependency in (target, external):
            source["path"] = str(dependency)
            companion.write_text(json.dumps(record))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(Path("alias/.."), client)),
                base_url=origin,
                headers={"Origin": origin, "X-Steersman": "replay"},
            ) as app:
                images = (await app.get("/api/project")).json()["images"]
                url = next(
                    i["replay"]
                    for i in images
                    if i["name"] == str(target.relative_to(project))
                )
                response = await app.post(url)
                if dependency == target:
                    assert response.status_code == 409 and "cycle" in response.text
                    continue
                assert response.status_code == 428
                approved = response.json()["detail"]
                assert [a["path"] for a in approved] == list(map(str, paths[:-1]))
                if pinned_step is not None:
                    assert not uploads and not submissions
                    blocked = await app.post(url, json=approved)
                    assert blocked.status_code == 409 and "--models-dir" in blocked.text
                    assert len(uploads) == len(submissions) == pinned_step
                    assert [p.exists() for p in paths[1:]] == [
                        i < pinned_step for i in range(3)
                    ]
                    return
                external.unlink()
                assert (await app.post(url, json=approved)).status_code == 409
                external.symlink_to(companion)
                assert (await app.post(url, json=approved)).status_code == 409
                external.unlink()
                external.write_bytes(png + b"edit")
                warning = await app.post(url, json=approved)
                assert warning.status_code == 428 and not uploads
                approved.extend(warning.json()["detail"])
                external.write_bytes(png + b"other")
                warning = await app.post(url, json=approved)
                assert warning.status_code == 428 and not uploads
                approved.extend(warning.json()["detail"])
                result = png + b"regenerated"
                warning = await app.post(url, json=approved)
                assert warning.status_code == 428 and len(uploads) == 1
                assert first.read_bytes() == result and not middle.exists()
                approved.extend(warning.json()["detail"])
                result = png
                response = await app.post(url, json=approved)
                assert response.status_code == 200, response.text
                assert (
                    len(uploads) == 3
                    and middle.read_bytes() == target.read_bytes() == png
                )
                assert (
                    uploads[1]
                    == f"steersman-{hashlib.sha256(first.read_bytes()).hexdigest()}.png"
                )
                assert all(
                    i["original"]
                    for i in (await app.get("/api/project")).json()["images"]
                )

    with httpx.Client(
        base_url="http://example.test", transport=httpx.MockTransport(handler)
    ) as http:
        asyncio.run(check(ComfyUI(http)))


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Linux model tree")
def test_model_preflight(
    server: Server,
    expected_prompt: Document,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    client, script = server
    expected_prompt["17"] = {"class_type": "Sink", "inputs": {"model": ["15", 0]}}
    expected_prompt["18"] = {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": "unused"},
    }
    expected_prompt["15"] = {
        "class_type": "CheckpointLoaderSimple",
        "inputs": {"ckpt_name": "test.safetensors"},
    }
    expected_prompt["16"] = {"class_type": "Custom", "inputs": {"ckpt_name": "ignored"}}

    def export(saved: Document, form: Form | None, values: Document) -> Export:
        return Export(saved, expected_prompt, [], {})

    graph = (GET, 200, WORKFLOW.read_bytes())
    listing = "GET /comfy/models/checkpoints"
    found = (listing, 200, b'["test.safetensors"]')
    info = (INFO, 200, b'{"Sink":{"output_node":true}}')
    script.extend([graph, info, (listing, 200, b"[]")])
    with pytest.raises(ModelError, match="Missing.*test.safetensors"):
        generate(tmp_path, client, "example.json", export)
    file = tmp_path / "checkpoints/test.safetensors"
    file.parent.mkdir()
    file.write_bytes(b"one")
    script.extend(
        [
            graph,
            info,
            found,
            POST,
            (HISTORY, 200, history("output")),
            view("output", image_bytes("PNG")),
        ]
    )
    (original,) = generate(
        tmp_path, client, "example.json", export, models_dir=tmp_path
    )
    output = parse_companion(
        original.with_suffix(".json").read_bytes()
    ).extra.steersman_output
    assert [pin.sha256 for pin in output.model_pins] == [
        hashlib.sha256(b"one").hexdigest()
    ]
    with pytest.raises(ModelError, match="models-dir"):
        preflight(client, output, None, replay=True)
    script.append((INFO, 200, b"{}"))
    with pytest.raises(ModelError, match="output nodes"):
        preflight(client, output, tmp_path, replay=True)
    output.prompt["17"].inputs["vae"] = ["19", 0]
    vae = PromptNode(class_type="VAELoader", inputs={"vae_name": "color.safetensors"})
    output.prompt["19"] = vae
    listing_vae = ("GET /comfy/models/vae", 200, b'["color.safetensors"]')
    checks = [info, listing_vae, found]
    # A companion from before VAE pinning still verifies its checkpoint.
    script.extend(checks * 2)
    preflight(client, output, tmp_path, replay=True)
    file.write_bytes(b"two")
    with pytest.raises(ModelError, match="Wrong model"):
        preflight(client, output, tmp_path, replay=True)
    output.model_pins = []
    script.extend(checks * 3)
    preflight(client, output, None, replay=False)
    assert not output.model_pins
    weights = tmp_path / "vae/color.safetensors"
    weights.parent.mkdir()
    weights.write_bytes(b"color")
    preflight(client, output, tmp_path, replay=False)
    assert {pin.model.folder: pin.sha256 for pin in output.model_pins} == {
        "vae": hashlib.sha256(b"color").hexdigest(),
        "checkpoints": hashlib.sha256(b"two").hexdigest(),
    }
    weights.write_bytes(b"changed")
    with pytest.raises(ModelError, match="Wrong model at vae/color"):
        preflight(client, output, tmp_path, replay=True)
    output.model_pins = []
    for name in ("pixel_space", "taesdxl", "taehv.safetensors"):
        vae.inputs["vae_name"] = name
        script.extend([info, found])
        preflight(client, output, None, replay=True)


@pytest.mark.parametrize(
    "options", [[], ["other.safetensors"], ["MISSING.safetensors"], "COMBO"]
)
def test_missing_checkpoint_export(
    server: Server, tmp_path: Path, catalog: dict[str, Any], options: list[str] | str
) -> None:
    client, script = server
    graph = json.loads(WORKFLOW.read_bytes())
    graph["nodes"].extend(
        [
            dict(
                id=10,
                type="CheckpointLoaderSimple",
                widgets_values=["missing.safetensors"],
                properties={},
                outputs=[dict(name="MODEL", type="MODEL", links=[7])],
            ),
            dict(
                id=11,
                type="Sink",
                inputs=[dict(name="model", type="MODEL", link=7)],
                properties={},
            ),
        ]
    )
    for node in graph["nodes"][-2:]:
        node.update(pos=[0, 0], size=[100, 100], flags={}, order=node["id"], mode=0)
    graph["links"].append([7, 10, 0, 11, 0, "MODEL"])
    catalog["CheckpointLoaderSimple"] = dict(
        input=dict(
            required=dict(
                ckpt_name=(
                    [options, {"options": ["other"]}]
                    if options == "COMBO"
                    else [options]
                )
            )
        ),
        input_order=dict(required=["ckpt_name"]),
        output=["MODEL"],
    )
    catalog["GLIGENLoader"] = {"input": {"optional": {}}, "output": []}
    catalog["Sink"] = dict(
        input=dict(required=dict(model=["MODEL"])),
        input_order=dict(required=["model"]),
        output=[],
        output_node=True,
    )
    script.extend(
        [
            (GET, 200, json.dumps(graph).encode()),
            (INFO, 200, json.dumps(catalog).encode()),
            ("GET /comfy/models/checkpoints", 200, b'["other.safetensors"]'),
        ]
    )
    with pytest.raises(ModelError, match="Missing.*checkpoints/missing.safetensors"):
        generate(tmp_path, client, "example.json")


def legacy_graph(*, checkpoint: bool = False) -> dict[str, Any]:
    caption = "  A blue kite\nabove a pier.  "
    latent = dict(width=512, height=512, batch_size=3)

    def node(kind: str, **inputs: object) -> dict[str, Any]:
        return dict(class_type=kind, inputs=inputs)

    prompt = {
        "3": node(
            "KSampler",
            seed=42,
            steps=4,
            cfg=1,
            sampler_name="euler",
            scheduler="simple",
            denoise=1,
            model=["4", 0],
            positive=["6", 0],
            negative=["7", 0],
            latent_image=["5", 0],
        ),
        "4": node("UNETLoader", unet_name="sky.safetensors", weight_dtype="default"),
        "5": node("EmptyFlux2LatentImage", **latent),
        "6": node("CLIPTextEncode", text=caption, clip=["10", 0]),
        "7": node("CLIPTextEncode", text="", clip=["10", 0]),
        "8": node("VAEDecode", samples=["3", 0], vae=["11", 0]),
        "9": node("SaveImage", images=["8", 0], filename_prefix="kite"),
        "10": node(
            "CLIPLoader", clip_name="words.safetensors", type="flux", device="default"
        ),
        "11": node("VAELoader", vae_name="color.safetensors"),
    }
    generation: dict[str, Any] = dict(
        schema_version=1,
        request=dict(
            model="flux3-klein", positive="kite", negative="", seed=42, **latent
        ),
        model_files=[
            "diffusion_models/sky.safetensors",
            "text_encoders/words.safetensors",
            "vae/color.safetensors",
        ],
        prompt_id="synthetic",
        batch_index=2,
        expanded_prompt=caption,
        api_prompt=prompt,
        submitted_api_prompt={"13": node("TextGenerate", prompt="kite")},
        submitted_workflow={"id": "synthetic-workflow"},
    )
    if checkpoint:
        generation["request"]["model"] = "sdxl-base"
        generation.update(
            batch_id="12345678123412341234123456789abc",
            expanded_prompt=None,
            model_files=["checkpoints/cloud.safetensors"],
        )
        prompt["4"] = node("CheckpointLoaderSimple", ckpt_name="cloud.safetensors")
        prompt["5"] = node("EmptyLatentImage", **latent)
        prompt["6"] = node("CLIPTextEncode", text="kite", clip=["4", 1])
        prompt["7"] = node("CLIPTextEncode", text="", clip=["4", 1])
        prompt["8"] = node("VAEDecode", samples=["3", 0], vae=["4", 2])
        del prompt["10"], prompt["11"]
    links: list[list[Any]] = []
    nodes: list[dict[str, Any]] = []
    for key, step in prompt.items():
        sockets: list[dict[str, Any]] = []
        widgets: list[Any] = []
        for name, value in step["inputs"].items():
            if isinstance(value, list):
                assert isinstance(value[0], str)
                link = len(links) + 1
                kind = {
                    "model": "MODEL",
                    "clip": "CLIP",
                    "vae": "VAE",
                    "images": "IMAGE",
                    "samples": "LATENT",
                    "latent_image": "LATENT",
                }.get(name, "CONDITIONING")
                links.append(
                    [link, int(value[0]), value[1], int(key), len(sockets), kind]
                )
                sockets.append(dict(name=name, type=kind, link=link))
            else:
                widgets.append(value)
                if name == "seed":
                    widgets.append("fixed")
        nodes.append(
            dict(
                id=int(key),
                type=step["class_type"],
                inputs=sockets,
                widgets_values=widgets,
                pos=[0, 0],
                size=[50, 50],
                flags={},
                order=0,
                mode=0,
                properties={},
            )
        )
    return dict(
        version=0.4,
        last_node_id=11,
        last_link_id=len(links),
        links=links,
        nodes=nodes,
        extra=dict(generation=generation),
    )


def legacy_catalog() -> dict[str, Any]:
    catalog: dict[str, Any] = {}

    def add(kind: str, outputs: list[str], **fields: Any) -> None:
        required = {key: [v] if isinstance(v, str) else v for key, v in fields.items()}
        catalog[kind] = dict(
            name=kind,
            input=dict(required=required),
            input_order=dict(required=list(required)),
            output=outputs,
            output_name=outputs,
            output_is_list=[False] * len(outputs),
            output_node=not outputs,
            python_module="nodes",
        )

    add(
        "KSampler",
        ["LATENT"],
        model="MODEL",
        seed=["INT", {"control_after_generate": True}],
        steps="INT",
        cfg="FLOAT",
        sampler_name=[["euler"]],
        scheduler=[["simple"]],
        positive="CONDITIONING",
        negative="CONDITIONING",
        latent_image="LATENT",
        denoise="FLOAT",
    )
    add(
        "EmptyFlux2LatentImage", ["LATENT"], width="INT", height="INT", batch_size="INT"
    )
    add("EmptyLatentImage", ["LATENT"], width="INT", height="INT", batch_size="INT")
    add(
        "CheckpointLoaderSimple",
        ["MODEL", "CLIP", "VAE"],
        ckpt_name=[["cloud.safetensors"]],
    )
    add("CLIPTextEncode", ["CONDITIONING"], text="STRING", clip="CLIP")
    add(
        "UNETLoader",
        ["MODEL"],
        unet_name=[["sky.safetensors"]],
        weight_dtype=[["default"]],
    )
    add(
        "CLIPLoader",
        ["CLIP"],
        clip_name=[["words.safetensors"]],
        type=[["flux"]],
        device=[["default"]],
    )
    add("VAELoader", ["VAE"], vae_name=[["color.safetensors"]])
    add("VAEDecode", ["IMAGE"], samples="LATENT", vae="VAE")
    add("SaveImage", [], images="IMAGE", filename_prefix="STRING")
    return catalog


@pytest.mark.parametrize("checkpoint", [False, True])
def test_upgrade(
    checkpoint: bool,
    tmp_path: Path,
    server: Server,
    expected_prompt: Document,
    workflow_posts: list[bytes],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    client, script = server
    root = tmp_path / "nested"
    root.mkdir()
    graph = legacy_graph(checkpoint=checkpoint)
    g = graph["extra"]["generation"]
    expected_prompt.clear()
    expected_prompt.update(g["api_prompt"])
    png = image_bytes("PNG", (512, 512))
    first = root / "first.png"
    first.write_bytes(png)
    third = root / "third.png"
    for i, path in [(0, first), (2, third)]:
        g["batch_index"] = i
        path.with_suffix(".json").write_text(json.dumps(graph) + "\n")
    before = {p: p.read_bytes() for p in root.iterdir()}
    assert not discover(tmp_path)
    args = ["steersman", str(tmp_path), "--upgrade"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    token = capsys.readouterr().out.split()[-1]
    assert {p: p.read_bytes() for p in root.iterdir()} == before
    monkeypatch.setattr(sys, "argv", args + ["--apply", token])
    main()
    assert first.read_bytes() == png and not third.exists()
    for p in (first, third):
        assert p.with_suffix(".json.bak").read_bytes() == before[p.with_suffix(".json")]
    index = discover(tmp_path, mode="gc")
    result = index[first].companion.extra.steersman_result
    assert result and result.sha256 == hashlib.sha256(png).hexdigest()
    assert index[third].companion.extra.steersman_result is None
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", args)
    main()
    assert "0 companions" in capsys.readouterr().out
    info = (INFO, 200, json.dumps(legacy_catalog()).encode())
    script.extend(
        [
            info,
            info,
            (
                "POST /comfy/userdata/workflows%2Ftest.json?overwrite=false",
                200,
                b'"workflows/test.json"',
            ),
            info,
            *(
                [("GET /comfy/models/checkpoints", 200, b'["cloud.safetensors"]')]
                if checkpoint
                else [
                    ("GET /comfy/models/vae", 200, b'["color.safetensors"]'),
                    ("GET /comfy/models/text_encoders", 200, b'["words.safetensors"]'),
                    ("GET /comfy/models/diffusion_models", 200, b'["sky.safetensors"]'),
                ]
            ),
            POST,
            (
                HISTORY,
                200,
                history("output", "output", "output").replace(
                    b"same.png", b"other.png", 2
                ),
            ),
            view("output", png),
        ]
    )
    origin = "http://127.0.0.1:1234"

    async def check() -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
            headers={"Origin": origin},
        ) as app:
            a, b = (await app.get("/api/project")).json()["images"]
            assert b["batch_position"] == b["batch_size"] == "3"
            assert a["seed"] == "42"
            app.headers["X-Steersman"] = "metadata"
            assert (
                await app.post(
                    "/api/metadata/" + a["source"],
                    json=dict(revision=a["revision"], tags=["kite"], favorite=True),
                )
            ).status_code == 200
            form = await app.get("/api/form", params={"path": a["source"]})
            assert form.status_code == 200, form.text
            copied = form.json()
            values = {f["key"]: f["value"] for f in copied["fields"]}
            if checkpoint:
                assert values["positive"] == "kite" and g["batch_id"] == b["batch_id"]
            else:
                assert values["expanded_prompt"] == g["expanded_prompt"]
            values["seed"] = "43"
            app.headers["X-Steersman"] = "save"
            saved = await app.post(
                "/api/save",
                json=dict(
                    path=a["source"],
                    revision=copied["revision"],
                    values=values,
                    name="test",
                ),
            )
            assert saved.status_code == 200, saved.text
            assert "generation" not in json.loads(workflow_posts[0])["extra"]
            assert json.loads(workflow_posts[0])["nodes"][0]["widgets_values"][0] == 43
            app.headers["X-Steersman"] = "replay"
            assert (await app.post(b["replay"])).status_code == 200

    asyncio.run(check())
    assert third.read_bytes() == png and first.read_bytes() == png


def test_upgrade_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    graph = legacy_graph()
    raw = json.dumps(graph).encode()
    (tmp_path / "subgraphs.json").write_text(json.dumps(dict(graph, definitions={})))
    for name in ["blocked", "linked", "damaged", "valid", "ambiguous"]:
        (tmp_path / f"{name}.json").write_bytes(raw)
    (tmp_path / "ambiguous.PNG").write_bytes(image_bytes("PNG", (512, 512)))
    for key, value in [
        ("widgets_values_form", ["seed"]),
        ("properties", {"Node name for S&R": "SaveImage"}),
    ]:
        altered = legacy_graph()
        altered["nodes"][0][key] = value
        (tmp_path / f"{key}.json").write_text(json.dumps(altered))
    altered = legacy_graph()
    altered["nodes"][0]["inputs"][0]["widget"] = {"name": "model"}
    (tmp_path / "widget.json").write_text(json.dumps(altered))
    altered = legacy_graph()
    altered["extra"]["generation"]["api_prompt"]["3"]["_meta"] = {
        "private": "private-value"
    }
    (tmp_path / "extension.json").write_text(json.dumps(altered))
    (tmp_path / "blocked.json.bak").write_bytes(b"keep")
    (tmp_path / "linked.png").symlink_to(tmp_path / "missing.png")
    (tmp_path / "alias.json").symlink_to(tmp_path / "valid.json")
    (tmp_path / "damaged.png").write_bytes(b"bad")
    (tmp_path / "other.json").write_text("{}")
    (tmp_path / "broken.json").write_text('{"unclosed"')
    graph["extra"]["generation"]["expanded_prompt"] = "private-value"
    (tmp_path / "conflict.json").write_text(json.dumps(graph))
    for name in [".steersman-previews", ".steersman-trash"]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "hidden.json").write_bytes(raw)
    args = ["steersman", str(tmp_path), "--upgrade"]
    monkeypatch.setattr(sys, "argv", args)
    main()
    report = capsys.readouterr().out
    assert "1 companion selected" in report and "private-value" not in report
    token = report.split()[-1]
    target = tmp_path / "valid.json"
    target.write_bytes(raw + b" ")
    monkeypatch.setattr(sys, "argv", args + ["--apply", token])
    with pytest.raises(SystemExit):
        main()
    assert (
        target.read_bytes() == raw + b" " and not (tmp_path / "valid.json.bak").exists()
    )
    assert (tmp_path / "blocked.json.bak").read_bytes() == b"keep"


def test_upgrade_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    raw = json.dumps(legacy_graph()).encode()
    for name in ["a.json", "b.json"]:
        (tmp_path / name).write_bytes(raw)
    upgrade(tmp_path, None)
    token = capsys.readouterr().out.split()[-1]
    replace = os.replace

    def fail(src: str, dst: str, **kwargs: Any) -> None:
        if dst == "b.json":
            raise OSError
        replace(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(ValueError, match="Stopped"):
        upgrade(tmp_path, token)
    parse_companion((tmp_path / "a.json").read_bytes())
    assert (tmp_path / "b.json").read_bytes() == raw
    assert all(
        (tmp_path / name).read_bytes() == raw for name in ["a.json.bak", "b.json.bak"]
    )
    assert not list(tmp_path.glob("*.tmp"))
    upgrade(tmp_path, None)
    assert "0 companions" in capsys.readouterr().out


@pytest.mark.parametrize("standalone", [False, True])
def test_generated_caption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    graph: dict[str, Any] = dict(
        version=0.4,
        last_node_id=9,
        last_link_id=2,
        nodes=[],
        links=[[1, 3, 0, 5, 0, "STRING"], [2, 3, 0, 9, 0, "STRING"]],
        extra=dict(
            steersman=dict(
                version=1,
                fields=[dict(key="idea", kind="text", node_id=3, input="prompt")],
            )
        ),
    )
    catalog: dict[str, Any] = {}
    for key, kind, name, link in [
        (3, "TextGenerate", "prompt", 0),
        (5, "PreviewAny", "source", 1),
        (9, "Render", "text", 2),
    ]:
        graph["nodes"].append(
            dict(
                id=key,
                type=kind,
                pos=[0, 0],
                size=[100, 100],
                flags={},
                order=link,
                mode=0,
                properties={},
                inputs=[dict(name=name, type="STRING", link=link)] if link else [],
                outputs=(
                    [] if link else [dict(name="STRING", type="STRING", links=[1, 2])]
                ),
                widgets_values=[] if link else ["default"],
            )
        )
        catalog[kind] = dict(
            input=dict(
                required={
                    name: ["STRING", dict(forceInput=True)] if link else ["STRING"]
                }
            ),
            input_order=dict(required=[name]),
            output=[] if link else ["STRING"],
            output_node=bool(link),
        )
    if standalone:
        graph["links"].pop()
        graph["nodes"].pop()
        graph["nodes"][0]["outputs"][0]["links"].pop()
    caption = "  snow ☃\r\nsecond line\t "
    png = image_bytes("PNG")
    prompts: list[dict[str, Any]] = []
    saved: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        match request.url.path:
            case "/object_info":
                return httpx.Response(200, json=catalog)
            case "/userdata/workflows/example.json":
                return httpx.Response(200, json=graph)
            case "/userdata/workflows/test.json":
                saved.append(json.loads(request.content))
                return httpx.Response(200, json="workflows/test.json")
            case "/prompt":
                prompts.append(json.loads(request.content)["prompt"])
                return httpx.Response(200, content=POST[2])
            case "/history/mine":
                result = json.loads(history("output", "output"))
                if standalone:
                    result["mine"]["outputs"] = {}
                if standalone or len(prompts) == 1:
                    result["mine"]["outputs"].update(
                        {"5": {"text": [caption]}, "8": {"text": ["unrelated"]}}
                    )
                return httpx.Response(200, json=result)
            case "/view":
                return httpx.Response(200, content=png)
            case _:
                raise AssertionError(request.url)

    origin = "http://127.0.0.1:1234"

    async def check(client: ComfyUI) -> None:
        results = generate(
            tmp_path, client, "example.json", overrides={"idea": "winter"}
        )
        if standalone:
            (original,) = results
            assert (
                original.suffix == ".txt" and original.read_bytes() == caption.encode()
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
                base_url=origin,
                headers={"Origin": origin},
            ) as app:
                (item,) = (await app.get("/api/project")).json()["images"]
                response = await app.get(item["original"])
                assert item["kind"] == "text" and response.text == caption
                assert response.headers["content-type"].startswith("text/plain")
                form = (await app.get("/api/form?path=example.json")).json()
                job = dict(
                    path=form["path"],
                    revision=form["revision"],
                    values={"idea": caption},
                    project_inputs={"idea": item["source"]},
                )
                generated = await app.post(
                    "/api/generate", headers={"X-Steersman": "generate"}, json=job
                )
                assert generated.status_code == 200, generated.text
                (child,) = generated.json()
                assert child["dependencies"] == [item["name"]]
                target = tmp_path / child["name"]
                assert len(list(target.parent.iterdir())) == 2
                target.unlink()
                original.write_bytes(b"changed")
                assert (
                    await app.post(
                        "/api/generate", headers={"X-Steersman": "generate"}, json=job
                    )
                ).status_code == 409
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
                base_url=origin,
                headers={"Origin": origin, "X-Steersman": "replay"},
            ) as app:
                url = next(
                    i["replay"]
                    for i in (await app.get("/api/project")).json()["images"]
                    if i["replay"]
                )
                review = await app.post(url)
                assert review.status_code == 428
                changed = await app.post(url, json=review.json()["detail"])
                assert changed.status_code == 428
                replay = await app.post(
                    url, json=review.json()["detail"] + changed.json()["detail"]
                )
                assert replay.status_code == 200, replay.text
                assert prompts[-1]["3"]["inputs"]["prompt"] == "changed"
                assert target.read_bytes() == caption.encode()
            return
        first, target = results
        # A project text input may feed a generator removed from the frozen prompt.
        source = tmp_path / "idea.txt"
        source.write_bytes(b"winter")
        metadata = target.with_suffix(".json")
        record = json.loads(metadata.read_bytes())
        record["extra"]["steersman_output"]["sources"] = {
            "idea": dict(
                path="../idea.txt",
                sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
        }
        metadata.write_text(json.dumps(record))
        for path in (first, target):
            output = parse_companion(
                path.with_suffix(".json").read_bytes()
            ).extra.steersman_output
            assert output.resolved_inputs == {"idea": "winter"}
            assert output.model_dump()["text_capture"] == {
                "submitted_prompt": prompts[0],
                "generated_text": {"3": caption},
            }
            assert output.prompt.keys() == {"9"}
            assert output.prompt["9"].inputs == {"text": caption}
        target.unlink()
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, client)),
            base_url=origin,
            headers={"Origin": origin},
        ) as app:
            _, item = (await app.get("/api/project")).json()["images"]
            headers = {"X-Steersman": "replay"}
            review = await app.post(item["replay"], headers=headers)
            assert review.status_code == 428
            replay = await app.post(
                item["replay"], headers=headers, json=review.json()["detail"]
            )
            assert replay.status_code == 200, replay.text
            assert (
                target.read_bytes() == png
                and prompts[1] == output.model_dump()["prompt"]
            )
            form = (await app.get("/api/form", params={"path": item["source"]})).json()
            assert form["fields"][0]["value"] == "winter"
            save = await app.post(
                "/api/save",
                headers={"X-Steersman": "save"},
                json=dict(
                    path=item["source"],
                    revision=form["revision"],
                    values={"idea": "spring"},
                    name="test",
                ),
            )
            assert save.status_code == 200, save.text
            assert saved[0]["nodes"][0]["widgets_values"] == ["spring"]
            assert saved[0]["links"] == graph["links"] and len(prompts) == 2

    with httpx.Client(
        transport=httpx.MockTransport(respond), base_url="http://example.test"
    ) as http:
        asyncio.run(check(ComfyUI(http)))


@pytest.mark.parametrize("text", [None, [], ["   "], ["a", "b"], "a", [7]])
def test_caption_failure_before_batch(
    server: Server, tmp_path: Path, expected_prompt: Document, text: JsonValue
) -> None:
    client, script = server
    expected_prompt["12"] = dict(class_type="TextGenerate", inputs={})
    expected_prompt["13"] = dict(class_type="PreviewAny", inputs={"source": ["12", 0]})
    expected_prompt["14"] = dict(class_type="Encode", inputs={"text": ["12", 0]})
    result = json.loads(history("output"))
    result["mine"]["outputs"]["13"] = {"text": text}
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            POST,
            (HISTORY, 200, json.dumps(result).encode()),
        ]
    )
    with pytest.raises(ValueError, match="one nonblank text"):
        generate(
            tmp_path,
            client,
            "example.json",
            lambda graph, form, values: Export(graph, expected_prompt, [], {}),
        )
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("count", [0, 2])
def test_caption_requires_unique_preview(
    server: Server, tmp_path: Path, expected_prompt: Document, count: int
) -> None:
    client, script = server
    expected_prompt["12"] = dict(class_type="TextGenerate", inputs={})
    expected_prompt["14"] = dict(class_type="Encode", inputs={"text": ["12", 0]})
    for index in range(count):
        expected_prompt[str(15 + index)] = dict(
            class_type="PreviewAny", inputs={"source": ["12", 0]}
        )
    script.append((GET, 200, WORKFLOW.read_bytes()))
    with pytest.raises(ValueError, match="one PreviewAny"):
        generate(
            tmp_path,
            client,
            "example.json",
            lambda graph, form, values: Export(graph, expected_prompt, [], {}),
        )


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Linux model tree")
def test_chained_captions_partial_batch(
    server: Server,
    expected_prompt: Document,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    client, script = server
    expected_prompt.update(
        {
            "10": dict(class_type="TextGenerate", inputs={"clip": ["20", 0]}),
            "11": dict(class_type="PreviewAny", inputs={"source": ["10", 0]}),
            "12": dict(class_type="TextGenerate", inputs={"prompt": ["10", 0]}),
            "13": dict(class_type="PreviewAny", inputs={"source": ["12", 0]}),
            "9": dict(
                class_type="Render", inputs={"text": ["12", 0], "clip": ["21", 0]}
            ),
            "14": dict(class_type="TextGenerate", inputs={}),
            "15": dict(class_type="Encode", inputs={"text": ["14", 0]}),
            "20": dict(
                class_type="CLIPLoader", inputs={"clip_name": "caption.safetensors"}
            ),
            "21": dict(
                class_type="CLIPLoader", inputs={"clip_name": "render.safetensors"}
            ),
        }
    )
    folder = tmp_path / "text_encoders"
    folder.mkdir()
    for name in ("render", "caption"):
        (folder / f"{name}.safetensors").write_bytes(name.encode())
    result = json.loads(history("output", "output"))
    result["mine"]["outputs"].update(
        {"11": {"text": [" first "]}, "13": {"text": [" second "]}}
    )
    sinks = {"Render", "PreviewAny"}
    listing = "GET /comfy/models/text_encoders"
    script.extend(
        [
            (GET, 200, WORKFLOW.read_bytes()),
            (listing, 200, b'["caption.safetensors","render.safetensors"]'),
            POST,
            (HISTORY, 200, json.dumps(result).encode()),
            view("output", image_bytes("PNG")),
            view("output", b"invalid"),
        ]
    )
    with pytest.raises(UnidentifiedImageError):
        generate(
            tmp_path,
            client,
            "example.json",
            lambda graph, form, values: Export(graph, expected_prompt, [], {}, sinks),
            models_dir=tmp_path,
        )
    (entry,) = discover(tmp_path).values()
    output = entry.companion.extra.steersman_output
    assert (output.batch_index, output.batch_size) == (0, 2)
    assert output.text_capture and output.text_capture.generated_text == {
        "10": " first ",
        "12": " second ",
    }
    assert output.prompt["9"].inputs["text"] == " second "
    assert [pin.model.name for pin in output.model_pins] == ["render.safetensors"]
    script.append((listing, 200, b'["render.safetensors"]'))
    preflight(client, output, tmp_path, replay=True, sinks=sinks)
