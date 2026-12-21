import asyncio
import hashlib
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from PIL import Image

from steersman.__main__ import main
from steersman.comfyui import connect
from steersman.generation import Source
from steersman.lib import create_app
from steersman.project import Entry, discover


def _companion(suffix: str) -> str:
    return json.dumps(
        {
            "version": 0.4,
            "last_node_id": 1,
            "last_link_id": 0,
            "nodes": [
                dict(
                    id=1,
                    type="Generate",
                    pos=[0, 0],
                    size=[1, 1],
                    flags={},
                    order=0,
                    mode=0,
                    properties={},
                )
            ],
            "links": [],
            "extra": {
                "steersman_output": dict(
                    version=1,
                    original_suffix=suffix,
                    batch_id="a",
                    batch_size=1,
                    batch_index=0,
                    resolved_inputs={},
                    seed=42,
                    prompt={"1": {"class_type": "Generate", "inputs": {}}},
                    models=[],
                    tags=["trees"],
                    favorite=False,
                )
            },
        }
    )


@pytest.fixture
def original(tmp_path: Path) -> Path:
    album = tmp_path / "album"
    album.mkdir()
    (album / "tree.2.json").write_text(_companion(".png"))
    return album / "tree.2.png"


def test_restart(tmp_path: Path, original: Path) -> None:
    Image.new("RGB", (1200, 600), "green").save(original)
    entry = discover(tmp_path)[original]
    assert entry.present and entry.preview
    with Image.open(entry.preview) as preview:
        assert preview.size == (512, 256)
    original.unlink()
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from pathlib import Path
import sys
from steersman.project import discover
root, original, preview = map(Path, sys.argv[1:])
entry = discover(root)[original]
assert not entry.present and entry.preview == preview and preview.is_file()
assert entry.companion.extra.steersman_output.tags == ['trees']
""",
            tmp_path,
            original,
            entry.preview,
        ],
        check=True,
    )
    Image.new("RGB", (10, 20)).save(original)
    os.utime(entry.preview, (1, 2))
    assert discover(tmp_path)[original].present
    with Image.open(entry.preview) as restored:
        assert restored.size == (10, 20)
    original.with_suffix(".json").unlink()
    assert discover(tmp_path) == {}


def test_mixed_directory(tmp_path: Path, original: Path) -> None:
    (tmp_path / "invalid.json").write_bytes(b"\xff")
    (tmp_path / "other.json").write_text("{}")
    os.mkfifo(tmp_path / "pipe.json")
    (tmp_path / "loop").symlink_to(tmp_path)
    (tmp_path / "link.json").symlink_to(original.with_suffix(".json"))
    original.with_suffix(".jpg").touch()
    original.symlink_to(original.with_suffix(".jpg"))
    index = discover(tmp_path)
    assert list(index) == [original]
    assert not index[original].present and index[original].preview is None
    assert not (tmp_path / ".steersman-previews").exists()


def test_independent_previews(tmp_path: Path, original: Path) -> None:
    other = tmp_path / original.name
    other.with_suffix(".json").write_bytes(original.with_suffix(".json").read_bytes())
    original.write_bytes(b"broken")
    Image.new("RGB", (20, 10)).save(other)
    index = discover(tmp_path)
    assert index[original].present and index[original].preview is None
    other_preview = index[other].preview
    assert other_preview
    Image.new("RGB", (10, 20)).save(original)
    preview = discover(tmp_path)[original].preview
    assert preview and preview != index[other].preview
    preview.unlink()
    preview.symlink_to(other_preview)
    assert discover(tmp_path)[original].preview is None
    assert preview.is_symlink()


def test_cache_symlink(tmp_path: Path, original: Path) -> None:
    Image.new("RGB", (20, 10)).save(original)
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / ".steersman-previews").symlink_to(target)
    assert discover(tmp_path)[original].preview is None
    assert not list(target.iterdir())


def test_recover_preview(tmp_path: Path, original: Path) -> None:
    Image.new("RGB", (100, 100), "red").save(original)
    preview = discover(tmp_path)[original].preview
    assert preview
    data = preview.read_bytes()
    preview.write_bytes(data[: data.index(b"IDAT") + 8])
    assert discover(tmp_path)[original].preview == preview
    assert preview.read_bytes() == data

    original.write_bytes(b"broken")
    assert discover(tmp_path)[original].preview == preview
    assert preview.read_bytes() == data
    preview.write_bytes(b"foreign")
    Image.new("RGB", (100, 100)).save(original)
    assert discover(tmp_path)[original].preview is None
    assert preview.read_bytes() == b"foreign"


def test_video_history(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    (tmp_path / "movie.json").write_text(_companion(".mp4"))
    movie = tmp_path / "movie.mp4"
    movie.touch()
    entry = discover(tmp_path)[movie]
    assert entry.present and entry.preview is None
    assert not caplog.records


def test_depth_preview(tmp_path: Path, original: Path) -> None:
    Image.new("I;16", (2048, 1024), 32896).save(original)
    preview = discover(tmp_path)[original].preview
    assert preview
    with Image.open(preview) as gray:
        assert gray.size == (512, 256)
        assert gray.getpixel((0, 0)) == (128, 128, 128, 255)


def test_skipped_json_logs_only_path_and_reason(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "unrelated.json"
    path.write_text('{"version": 1, "token": "private-value"}')
    with caplog.at_level(logging.DEBUG, logger="steersman.project"):
        assert discover(tmp_path) == {}
    assert caplog.messages == [f"Skipping {path}: ValidationError"]


def test_gallery(
    tmp_path: Path,
    original: Path,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path_factory.mktemp("static"))
    companion = original.with_suffix(".json")
    record = json.loads(companion.read_text())
    record["extra"]["steersman_output"].update(
        batch_id="a · 1 of 3", batch_index=1, batch_size=3
    )
    record["extra"]["steersman_output"]["resolved_inputs"] = {"path": "🌲\udcff"}
    companion.write_text(json.dumps(record))
    Image.new("RGB", (800, 600)).save(original)
    unrelated = tmp_path / "private.png"
    Image.new("RGB", (10, 10)).save(unrelated)
    (tmp_path / "private.json").write_text("private")
    (tmp_path / "video.json").write_text(_companion(".mp4"))

    def client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(tmp_path, comfy)),
            base_url="http://127.0.0.1",
        )

    async def check() -> None:
        async with client() as app:
            (item,) = (await app.get("/api/project")).json()["images"]
            assert item["name"] == "album/tree.2.png"
            assert item["batch_id"] == "a · 1 of 3"
            assert item["batch_position"] == "2" and item["batch_size"] == "3"
            assert json.loads(item["inputs"]) == {"path": "🌲\udcff"}
            assert item["seed"] == "42" and item["tags"] == ["trees"]
            assert (await app.get(item["original"])).content == original.read_bytes()
            preview = await app.get(item["preview"])
            assert preview.headers["content-type"] == "image/png"
            for path in [
                "/private.png",
                "/api/images/private.png",
                "/album/tree.2.json",
            ]:
                assert (await app.get(path)).status_code == 404
            original.unlink()
            original.symlink_to(unrelated)
            assert (await app.get(item["original"])).status_code == 404
        async with client() as restarted:
            (missing,) = (await restarted.get("/api/project")).json()["images"]
            assert missing["original"] is None
            assert (await restarted.get(missing["preview"])).content == preview.content
        original.unlink()
        original.write_text("<html>private</html>")
        async with client() as broken:
            (record,) = (await broken.get("/api/project")).json()["images"]
            assert (await broken.get(record["original"])).status_code == 404

    with connect() as comfy:
        asyncio.run(check())


def test_gallery_metadata(
    tmp_path: Path, original: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    path = original.with_suffix(".json")
    graph = json.loads(path.read_bytes())
    graph["extra"]["extension"] = {
        "favorite": False,
        "tags": ["untouched"],
        "id": 2**63 + 1,
    }
    path.write_text(json.dumps(graph))
    path.chmod(0o640)
    origin = "http://127.0.0.1"

    async def check() -> None:
        with connect(origin) as client:
            transport = httpx.ASGITransport(app=create_app(tmp_path, client))
            async with httpx.AsyncClient(transport=transport, base_url=origin) as app:
                (item,) = (await app.get("/api/project")).json()["images"]
                url = "/api/metadata/" + item["source"]
                edit = dict(
                    revision=item["revision"], tags=["night, sky"], favorite=True
                )
                assert (await app.post(url, json=edit)).status_code == 403
                app.headers.update({"Origin": origin, "X-Steersman": "metadata"})
                assert (
                    await app.post("/api/metadata/unknown", json=edit)
                ).status_code == 409
                invalid_edits: list[dict[str, object]] = [
                    dict(tags=[" "]),
                    dict(favorite=1),
                    dict(seed=4),
                ]
                for invalid in invalid_edits:
                    assert (await app.post(url, json=edit | invalid)).status_code == 422
                result = (await app.post(url, json=edit)).json()
                assert result["favorite"] and result["tags"] == edit["tags"]
                assert (await app.get("/api/project")).json()["images"] == [result]
                assert (await app.post(url, json=edit)).status_code == 409
                graph["extra"]["steersman_output"].update(
                    tags=edit["tags"], favorite=True
                )
                assert json.loads(path.read_bytes()) == graph
                assert path.stat().st_mode & 0o777 == 0o640
                assert not original.exists()
                assert discover(tmp_path)[
                    original
                ].companion.extra.steersman_output.favorite
                edit.update(revision=result["revision"], favorite=False)
                outside = tmp_path / "other.json"
                path.rename(outside)
                path.symlink_to(outside)
                assert (await app.post(url, json=edit)).status_code == 409
                assert path.is_symlink()
                path.unlink()
                path.write_text("{}")
                assert (await app.post(url, json=edit)).status_code == 409
                assert path.read_text() == "{}"

    asyncio.run(check())


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "media",
        "history",
        "preview",
        "symlink",
        "directory",
        "dependency",
        "double-slash",
        "permissions",
        "hardlinks",
        "preview-backup",
        "registration",
        "invalid-json",
        "missing",
    ],
)
def test_delete(
    tmp_path: Path, original: Path, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    Image.new("RGB", (8, 8)).save(original)
    missing = tmp_path / "a.png"
    missing.write_bytes(original.read_bytes())
    missing.with_suffix(".json").write_text(_companion(".png"))
    preview = discover(tmp_path)[original].preview
    assert preview
    missing.unlink()
    if change == "hardlinks":
        missing.hardlink_to(original)
    elif change == "preview-backup":
        (tmp_path / "backup.png").hardlink_to(preview)
    unrelated = tmp_path / "input.png"
    unrelated.write_bytes(original.read_bytes())

    def consumer(name: str, source: str) -> None:
        graph = json.loads(_companion(".png"))
        graph["extra"]["steersman_output"]["sources"] = dict(
            photo=dict(path=source, sha256="0" * 64)
        )
        (tmp_path / name).write_text(json.dumps(graph))

    consumer("child.json", "album/tree.2.png")
    consumer("grandchild.json", "child.png")
    consumer("other.json", "../album/tree.2.png")
    consumer("thumb.json", str(preview.relative_to(tmp_path)))
    if change == "registration":
        snapshot = discover(tmp_path)
        preview.write_bytes(b"unrelated")

        def replaced(directory: Path) -> dict[Path, Entry]:
            return snapshot

        monkeypatch.setattr("steersman.lib.discover", replaced)
    origin = "http://127.0.0.1"

    async def check() -> None:
        with connect(origin) as client:
            transport = httpx.ASGITransport(app=create_app(tmp_path, client))
            async with httpx.AsyncClient(transport=transport, base_url=origin) as app:
                items = (await app.get("/api/project")).json()["images"]
                selected = [
                    {k: item[k] for k in ("source", "revision", "original")}
                    for item in items[:2]
                ]
                url = "/api/delete"
                body = dict(selected=selected)
                assert (await app.post(url, json=body)).status_code == 403
                app.headers.update({"Origin": origin, "X-Steersman": "delete"})
                assert (
                    await app.post(url, json=dict(selected=selected * 2))
                ).status_code == 409
                if change == "invalid-json":
                    (tmp_path / "notes.json").write_text("{")
                    failure = await app.post(url, json=body)
                    assert failure.status_code == 409
                    assert "notes.json" in failure.json()["detail"]
                    return
                response = await app.post(url, json=body)
                if change == "registration":
                    assert response.status_code == 409
                    assert preview.read_bytes() == b"unrelated"
                    return
                if change == "preview-backup":
                    assert response.status_code == 409
                    detail = response.json()["detail"]
                    assert preview.name in detail and "album/tree.2.png" in detail
                    assert preview.exists() and original.exists()
                    return
                if change == "hardlinks":
                    assert response.status_code == 409
                    assert "a.png" in response.json()["detail"]
                    assert (
                        await app.post(url, json=dict(selected=selected[:1]))
                    ).status_code == 409
                    assert original.exists() and missing.exists()
                    return
                review = response.json()
                first, second = review["outputs"]
                assert first["name"] == "a.png" and len(first["files"]) == 2
                assert second["downstream"] == [
                    "child.png",
                    "grandchild.png",
                    "thumb.png",
                ]
                assert len(second["files"]) == 3
                assert missing.with_suffix(".json").exists() and original.exists()
                if change == "media":
                    original.write_bytes(b"replacement")
                elif change == "history":
                    original.with_suffix(".json").write_text(_companion(".png"))
                elif change == "preview":
                    preview.write_bytes(b"replacement")
                elif change == "symlink":
                    original.unlink()
                    original.symlink_to(unrelated)
                elif change == "directory":
                    moved = original.parent.rename(tmp_path / "moved")
                    original.parent.symlink_to(moved)
                elif change == "dependency":
                    consumer("new.json", "a.png")
                elif change == "double-slash":
                    consumer("new.json", "/" + str(original))
                    updated = (await app.post(url, json=body)).json()
                    assert "new.png" in updated["outputs"][1]["downstream"]
                elif change == "permissions":
                    preview.parent.chmod(0o555)
                    if os.access(preview.parent, os.W_OK):
                        pytest.skip("Process can write to read-only directories")
                elif change == "missing":
                    missing.write_bytes(b"replacement")
                try:
                    response = await app.post(
                        url, json=dict(**body, confirmation=review["confirmation"])
                    )
                finally:
                    if change == "permissions":
                        preview.parent.chmod(0o755)
                assert unrelated.read_bytes().startswith(b"\x89PNG")
                remaining = (await app.get("/api/project")).json()["images"]
                if change != "none":
                    assert response.status_code == 409
                    assert remaining == items
                    assert original.exists() and missing.with_suffix(".json").exists()
                    return
                assert response.status_code == 200
                assert remaining == items[2:]
                assert all(
                    not (tmp_path / file).exists()
                    for output in review["outputs"]
                    for file in output["files"]
                )
                assert (await app.get(items[1]["original"])).status_code == 404
                assert {path.name for path in discover(tmp_path)} == {
                    "child.png",
                    "grandchild.png",
                    "other.png",
                    "thumb.png",
                }

    asyncio.run(check())


def _tracked(
    root: Path, name: str, *, favorite: bool = False, source: Path | None = None
) -> Path:
    path = root / f"{name}.png"
    Image.new("RGB", (12, 12), "red" if source else "green").save(path)
    data = json.loads(_companion(".png"))
    extra = data["extra"]
    output = extra["steersman_output"]
    output.update(batch_id=name, favorite=favorite)
    extra["steersman_result"] = dict(
        node="1", index=0, sha256=hashlib.sha256(path.read_bytes()).hexdigest()
    )
    if source:
        image = Source.image(source.read_bytes())
        output["sources"] = dict(photo=dict(path=source.name, sha256=image.sha256))
        output["resolved_inputs"] = dict(photo=image.name)
        output["prompt"]["2"] = dict(
            class_type="LoadImage", inputs=dict(image=image.name)
        )
        output["prompt"]["1"]["inputs"] = dict(image=["2", 0])
        data["nodes"].append(dict(data["nodes"][0], id=2, type="LoadImage"))
        extra["steersman"] = dict(
            version=1,
            fields=[dict(key="photo", kind="media", node_id=2, input="image")],
        )
    path.with_suffix(".json").write_text(json.dumps(data))
    return path


@pytest.fixture
def gc_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[..., str]:
    def run(*args: str) -> str:
        monkeypatch.setattr(sys, "argv", ["steersman", str(tmp_path), "--gc", *args])
        main()
        return capsys.readouterr().out

    return run


def test_gc_budget(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    oldest = _tracked(tmp_path, "oldest")
    old = _tracked(tmp_path, "old")
    recent = _tracked(tmp_path, "recent")
    favorite = _tracked(tmp_path, "favorite", favorite=True)
    unrelated = tmp_path / "other.png"
    unrelated.write_bytes(oldest.read_bytes())
    for i, path in enumerate([oldest, old, favorite]):
        os.utime(path, (i, i))
    args = ("--older-than-days", "1", "--budget-bytes", str(old.stat().st_size * 3))
    assert "--apply" not in gc_cli(*args)
    assert not (tmp_path / ".steersman-previews").exists()
    discover(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    report = gc_cli(*args)
    assert (
        "too recent" in report and "within budget" in report and "(favorite)" in report
    )
    assert oldest.exists()
    gc_cli(*args, "--apply", report.split("--apply ")[1].split()[0])
    assert not oldest.exists() and recent.exists()
    del before[oldest]
    assert all(p.read_bytes() == data for p, data in before.items())
    assert discover(tmp_path)[oldest].preview


@pytest.mark.parametrize(
    "change",
    [
        "favorite",
        "image",
        "preview",
        "link",
        "hardlink",
        "directory",
        "companion",
        "dependency",
    ],
)
def test_gc_stale(tmp_path: Path, gc_cli: Callable[..., str], change: str) -> None:
    album = tmp_path / "album"
    album.mkdir()
    path = _tracked(album, "tree")
    preview = discover(tmp_path)[path].preview
    assert preview
    args = ("--budget-bytes", "0")
    token = gc_cli(*args).split("--apply ")[1].split()[0]
    metadata = path.with_suffix(".json")
    other = tmp_path / "other.png"
    other.write_bytes(path.read_bytes())
    if change == "favorite":
        metadata.write_text(
            metadata.read_text().replace('"favorite": false', '"favorite": true')
        )
    elif change == "image":
        path.write_bytes(b"replacement")
    elif change == "preview":
        preview.write_bytes(b"broken")
    elif change == "hardlink":
        (album / "alias").hardlink_to(path)
    elif change == "directory":
        album.rename(tmp_path / "moved")
        album.symlink_to(tmp_path / "moved")
    elif change == "companion":
        metadata.rename(album / "saved")
        metadata.symlink_to(album / "saved")
    elif change == "dependency":
        _tracked(album, "consumer", source=path)
    else:
        path.unlink()
        path.symlink_to(other)
    with pytest.raises(SystemExit):
        gc_cli(*args, "--apply", token)
    assert path.exists() and other.exists()


def test_gc_sources(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    source = _tracked(tmp_path, "source")
    path = _tracked(tmp_path, "consumer", source=source)
    discover(tmp_path)
    args = ("--budget-bytes", "0")
    report = gc_cli(*args)
    assert "source media" in report and "Budget unreachable" in report
    token = report.split("--apply ")[1].split()[0]
    source.rename(tmp_path / "backup")
    assert "--apply" not in gc_cli(*args)
    (tmp_path / "backup").rename(source)
    gc_cli(*args, "--apply", token)
    assert source.exists() and not path.exists()


def test_gc_model_identity(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    path = _tracked(tmp_path, "tree")
    model = tmp_path / "checkpoints" / "test.safetensors"
    model.parent.mkdir()
    model.write_bytes(b"synthetic")
    metadata = path.with_suffix(".json")
    data = json.loads(metadata.read_bytes())
    output = data["extra"]["steersman_output"]
    output["prompt"]["2"] = dict(
        class_type="CheckpointLoaderSimple", inputs=dict(ckpt_name=model.name)
    )
    output["prompt"]["1"]["inputs"] = dict(model=["2", 0])
    output["models"] = [dict(name=model.name, sources=[])]
    metadata.write_text(json.dumps(data))
    discover(tmp_path)
    args = ("--budget-bytes", "0", "--models-dir", str(tmp_path))
    assert "--apply" not in gc_cli(*args)
    output["model_pins"] = [
        dict(
            model=dict(folder="checkpoints", name=model.name),
            sha256=hashlib.sha256(model.read_bytes()).hexdigest(),
        )
    ]
    metadata.write_text(json.dumps(data))
    assert "--apply" not in gc_cli("--budget-bytes", "0")
    simple = output["prompt"]["2"]
    output["prompt"]["2"] = dict(
        class_type="CheckpointLoader",
        inputs=dict(ckpt_name=model.name, config_name="absent.yaml"),
    )
    original = metadata.read_bytes()
    metadata.write_text(json.dumps(data))
    assert "--apply" not in gc_cli(*args)
    output["prompt"]["2"] = simple
    output["prompt"]["3"] = dict(
        class_type="VAELoader", inputs=dict(vae_name=model.name)
    )
    output["prompt"]["1"]["inputs"]["vae"] = ["3", 0]
    metadata.write_text(json.dumps(data))
    assert "--apply" not in gc_cli(*args)
    vae = tmp_path / "vae" / model.name
    vae.parent.mkdir()
    vae.write_bytes(model.read_bytes())
    output["model_pins"].append(
        dict(
            model=dict(folder="vae", name=vae.name),
            sha256=output["model_pins"][0]["sha256"],
        )
    )
    metadata.write_text(json.dumps(data))
    assert "--apply" in gc_cli(*args)
    vae.write_bytes(b"changed")
    assert "--apply" not in gc_cli(*args)
    metadata.write_bytes(original)
    token = gc_cli(*args).split("--apply ")[1].split()[0]
    model.write_bytes(b"changed")
    with pytest.raises(SystemExit):
        gc_cli(*args, "--apply", token)
    assert path.exists()


@pytest.mark.parametrize("duplicate", [True, False])
def test_gc_ambiguous_metadata(
    tmp_path: Path, gc_cli: Callable[..., str], duplicate: bool
) -> None:
    source = _tracked(tmp_path, "source")
    consumer = _tracked(tmp_path, "consumer", source=source)
    discover(tmp_path)
    metadata = consumer.with_suffix(".json")
    bad = metadata.read_text().replace(
        '"favorite": false',
        '"favorite": true, "favorite": false' if duplicate else '"favorite": 1',
    )
    metadata.write_text(bad)
    with pytest.raises(SystemExit):
        gc_cli("--budget-bytes", "0")
    assert source.exists() and consumer.exists()


def test_gc_batch_positions(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    first = _tracked(tmp_path, "first")
    second = _tracked(tmp_path, "second")
    for i, path in enumerate([first, second]):
        metadata = path.with_suffix(".json")
        data = json.loads(metadata.read_bytes())
        prompt = data["extra"]["steersman_output"]["prompt"]
        prompt["2"] = dict(class_type="EmptyImage", inputs={})
        prompt["1"]["inputs"]["images"] = ["2", 0]
        data["extra"]["steersman_output"].update(
            batch_size=2, batch_id="batch", batch_index=i
        )
        metadata.write_text(json.dumps(data))
    discover(tmp_path)
    assert "--apply" not in gc_cli("--budget-bytes", "0")
    data = json.loads(second.with_suffix(".json").read_bytes())
    data["extra"]["steersman_result"]["index"] = 1
    second.with_suffix(".json").write_text(json.dumps(data))
    assert "2 Originals" in gc_cli("--budget-bytes", "0")
    link = data["extra"]["steersman_output"]["prompt"]["1"]["inputs"]["images"]
    link[1] = False
    second.with_suffix(".json").write_text(json.dumps(data))
    assert "--apply" not in gc_cli("--budget-bytes", "0")
    link[1] = 0
    data["extra"]["steersman_output"]["model_pins"] = [
        dict(model=dict(folder="checkpoints", name="a"), sha256="0" * 64)
    ]
    second.with_suffix(".json").write_text(json.dumps(data))
    assert "--apply" not in gc_cli("--budget-bytes", "0")


@pytest.mark.parametrize(
    "problem",
    [
        "missing",
        "cycle",
        "latent",
        "stale",
        "truncated",
        "moved",
        "malformed",
        "unicode",
    ],
)
def test_gc_uncertain_recovery(
    tmp_path: Path, gc_cli: Callable[..., str], problem: str
) -> None:
    path = _tracked(tmp_path, "original")
    metadata = path.with_suffix(".json")
    discover(tmp_path)
    (tmp_path / "notes.json").write_text('{"note":"steersman_output"}')
    if problem == "truncated":
        (tmp_path / "lost.json").write_bytes(metadata.read_bytes()[:60])
        with pytest.raises(SystemExit):
            gc_cli("--budget-bytes", "0")
        return
    if problem == "moved":
        consumer = _tracked(tmp_path, "consumer", source=path)
        album = tmp_path / "album"
        album.mkdir()
        consumer.with_suffix(".json").rename(album / "consumer.json")
    elif problem == "stale":
        info = path.stat()
        path.write_bytes(path.read_bytes())
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    else:
        data = json.loads(metadata.read_bytes())
        node = data["extra"]["steersman_output"]["prompt"]["1"]
        if problem == "unicode":
            node["inputs"]["text"] = chr(0xD800)
        elif problem == "malformed":
            node["inputs"]["images"] = ["2"]
        elif problem == "latent":
            node.update(class_type="LoadLatent", inputs=dict(latent="file.latent"))
        else:
            node["inputs"]["images"] = ["1" if problem == "cycle" else "2", 0]
        metadata.write_text(json.dumps(data))
    assert "--apply" not in gc_cli("--budget-bytes", "0")


def test_gc_loader_cannot_produce_result(
    tmp_path: Path, gc_cli: Callable[..., str]
) -> None:
    source = _tracked(tmp_path, "source")
    path = _tracked(tmp_path, "consumer", source=source)
    metadata = path.with_suffix(".json")
    data = json.loads(metadata.read_bytes())
    data["extra"]["steersman_result"]["node"] = "2"
    metadata.write_text(json.dumps(data))
    discover(tmp_path)
    assert "--apply" not in gc_cli("--budget-bytes", "0")


def test_gc_conflicting_upload(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    source = _tracked(tmp_path, "source")
    path = _tracked(tmp_path, "consumer", source=source)
    replacement = tmp_path / "new.png"
    Image.new("RGB", (5, 5)).save(replacement)
    metadata = path.with_suffix(".json")
    data = json.loads(metadata.read_bytes())
    data["extra"]["steersman_output"]["sources"]["photo"] = dict(
        path=replacement.name, sha256=Source.image(replacement.read_bytes()).sha256
    )
    metadata.write_text(json.dumps(data))
    discover(tmp_path)
    report = gc_cli("--budget-bytes", "0")
    assert (
        "source media" in report
        and "conflicting prompt" in report
        and "--apply" not in report
    )


@pytest.mark.parametrize(
    "kind,text",
    [("DiffusersLoader", "directory"), ("CLIPTextEncode", "embedding:example")],
)
def test_gc_unknown_models(
    tmp_path: Path, gc_cli: Callable[..., str], kind: str, text: str
) -> None:
    path = _tracked(tmp_path, "consumer")
    metadata = path.with_suffix(".json")
    data = json.loads(metadata.read_bytes())
    data["extra"]["steersman_output"]["prompt"]["2"] = dict(
        class_type=kind, inputs=dict(text=text)
    )
    metadata.write_text(json.dumps(data))
    discover(tmp_path)
    assert "--apply" not in gc_cli("--budget-bytes", "0")


@pytest.mark.parametrize(
    "case",
    ["undo", "purge", "changed", "symlink", "collision", "trash-link", "interrupted"],
)
def test_trash(
    tmp_path: Path,
    case: str,
    gc_cli: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("steersman.lib.STATIC", tmp_path)
    root = tmp_path
    original = _tracked(root, "source", favorite=True)
    child = _tracked(root, "child", source=original)
    discover(root)
    child.unlink()
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    trash = root / ".steersman-trash"
    other = root / "backup"
    other.mkdir()
    if case == "trash-link":
        trash.symlink_to(other)
    leftover = trash / "other-session" / "old.json"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("{}")
    origin = "http://127.0.0.1"

    async def check() -> None:
        with connect(origin) as client:
            app = create_app(root, client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=origin,
                headers={"origin": origin, "x-steersman": "delete"},
            ) as api:
                async with app.router.lifespan_context(app):
                    items = (await api.get("/api/project")).json()["images"]
                    missing, source = [
                        dict(
                            selected=[
                                {
                                    key: item[key]
                                    for key in ("source", "revision", "original")
                                }
                            ]
                        )
                        for item in items
                    ]
                    if case == "undo":
                        both = missing["selected"] + source["selected"]
                        warning = await api.post(
                            "/api/delete", json=dict(selected=both)
                        )
                        assert warning.json()["outputs"][1]["downstream"] == [
                            "child.png"
                        ]
                        assert original.exists() and child.with_suffix(".json").exists()
                    first = await api.post("/api/delete", json=missing)
                    if case == "trash-link":
                        assert first.status_code == 409
                        assert set(other.iterdir()) == {other / "other-session"}
                        return
                    assert first.status_code == 200
                    (removed,) = first.json()
                    assert (
                        removed["missing"] and removed["source"] == items[0]["source"]
                    )
                    if case == "collision":
                        child.with_suffix(".json").write_text(_companion(".png"))
                    review = (await api.post("/api/delete", json=source)).json()
                    assert review["outputs"][0]["downstream"] == ["child.png"]
                    assert original.exists()
                    if case == "collision":
                        child.with_suffix(".json").unlink()
                    response = await api.post(
                        "/api/delete",
                        json=dict(**source, confirmation=review["confirmation"]),
                    )
                    assert response.status_code == 200
                    snapshot = (await api.get("/api/project")).json()
                    assert (
                        not snapshot["images"] and snapshot["trash"] == response.json()
                    )
                    assert not discover(root)
                    assert not discover(root, mode="gc")
                    assert "source.png" not in gc_cli("--budget-bytes", "0")
                    entry = snapshot["trash"][1]
                    folder = trash / entry["token"]
                    stored = folder / original.name
                    assert stored.read_bytes() == before[original]
                    if case == "purge":
                        (folder / "private").write_text("untouched")
                    elif case == "changed":
                        stored.write_bytes(b"replacement")
                    elif case == "symlink":
                        moved = folder.rename(other / "moved")
                        folder.symlink_to(moved)
                    elif case == "interrupted":
                        restarted = create_app(root, client)
                        async with restarted.router.lifespan_context(restarted):
                            assert stored.exists()
                        assert stored.exists()
                    else:
                        api.headers["x-steersman"] = "undo"
                        undo = "/api/undo/" + entry["token"]
                        if case == "collision":
                            original.write_bytes(b"replacement")
                            assert (await api.post(undo)).status_code == 409
                            assert (
                                original.read_bytes() == b"replacement"
                                and stored.exists()
                            )
                            original.unlink()
                        assert (await api.post(undo)).status_code == 200
                        stale = await api.post(undo)
                        assert stale.status_code == 404
                        assert "no longer in Trash" in stale.json()["detail"]
                        assert (
                            await api.post("/api/undo/" + removed["token"])
                        ).status_code == 200
                        assert (await api.get("/api/project")).json()["images"] == items
                        assert (await api.get(items[1]["original"])).content == before[
                            original
                        ]
                        assert all(p.read_bytes() == data for p, data in before.items())
                if case == "changed":
                    assert stored.read_bytes() == b"replacement"
                    assert stored.with_suffix(".json").exists()
                elif case == "symlink":
                    assert stored.read_bytes() == before[original]
                elif case == "purge":
                    assert list(folder.iterdir()) == [folder / "private"]
                else:
                    assert not folder.exists()
                assert leftover.read_text() == "{}"

    asyncio.run(check())


def test_nested_trash(tmp_path: Path, gc_cli: Callable[..., str]) -> None:
    folder = tmp_path / "album" / ".steersman-trash" / "old-session"
    folder.mkdir(parents=True)
    stored = _tracked(folder, "hidden")
    visible = _tracked(tmp_path, "visible")
    assert set(discover(tmp_path)) == {visible}
    assert set(discover(tmp_path, mode="dependencies")) == {visible}
    assert "hidden.png" not in gc_cli("--budget-bytes", "0")
    with pytest.raises(ValueError, match="outside Trash"):
        discover(folder)
    assert stored.exists()
