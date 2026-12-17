import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from steersman.project import discover


@pytest.fixture
def original(tmp_path: Path, snapshot: dict[str, Any]) -> Path:
    album = tmp_path / "album"
    album.mkdir()
    (album / "tree.2.json").write_text(json.dumps(snapshot))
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


def test_video_history(
    tmp_path: Path, snapshot: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    snapshot["extra"]["steersman_output"]["original_suffix"] = ".mp4"
    (tmp_path / "movie.json").write_text(json.dumps(snapshot))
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
