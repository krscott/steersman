import asyncio
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from PIL import Image

from steersman.comfyui import connect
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

        def replaced(directory: Path, *, review: bool = False) -> dict[Path, Entry]:
            return discover(directory, review=True) if review else snapshot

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
