import hashlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from steersman.registry import ModelName, identify, models, register

NAME = ModelName(folder="loras", name="example/model.safetensors")
SOURCE = "https://civitai.com/api/download/models/123"


@pytest.fixture(autouse=True)
def registry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    return tmp_path / "steersman/models.json"


def test_history(
    tmp_path: Path, registry: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert models() == () and not registry.exists()
    file = tmp_path / "private"
    file.write_bytes(b"one")
    first = identify(NAME, file)
    assert first.sha256 == hashlib.sha256(b"one").hexdigest()
    assert first.sources == ()
    alias = ModelName(folder="checkpoints", name="other")
    register(alias, sha256=first.sha256, source=SOURCE)
    known = register(alias, sha256=first.sha256, source=SOURCE)
    assert known.names == (NAME, alias)
    assert known.sources == (SOURCE,)
    file.write_bytes(b"two")
    second = identify(NAME, file)
    assert second.sha256 == hashlib.sha256(b"two").hexdigest()
    assert second.sources == ()
    file.unlink()
    monkeypatch.chdir(tmp_path)
    assert models() == (known, second)
    assert "private" not in registry.read_text()


def test_cached(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "weights"
    file.write_bytes(b"abc")
    model = identify(NAME, file)
    monkeypatch.setattr(hashlib, "file_digest", None)
    assert identify(NAME, file) == model


def test_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "weights"
    file.write_bytes(b"abc")

    def replace(*args: object) -> object:
        file.write_bytes(b"changed")
        return hashlib.sha256(b"abc")

    monkeypatch.setattr(hashlib, "file_digest", replace)
    with pytest.raises(ValueError, match="changed"):
        identify(NAME, file)
    assert not models()


def test_concurrent() -> None:
    def add(i: int) -> None:
        register(NAME, sha256="a" * 64, source=SOURCE + str(i))

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(add, range(8)))
    (model,) = models()
    assert len(model.sources) == 8


@pytest.mark.parametrize(
    "source",
    [SOURCE + "?token=secret", "https://secret@example.org", "file:///secret", ""],
)
def test_invalid(registry: Path, source: str) -> None:
    with pytest.raises(ValueError) as error:
        register(NAME, sha256="a" * 64, source=source)
    assert "secret" not in str(error.value)
    with pytest.raises(ValueError):
        register(NAME, sha256="short")
    assert not registry.exists()


def test_corrupt(registry: Path) -> None:
    registry.parent.mkdir()
    registry.write_text('{"version":2}')
    with pytest.raises(ValueError):
        register(NAME, sha256="a" * 64)
    assert registry.read_text() == '{"version":2}'


def test_concurrent_identification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "weights"
    file.write_bytes(b"abc")
    calls = 0

    def digest(*args: object) -> object:
        nonlocal calls
        calls += 1
        return hashlib.sha256(b"abc")

    monkeypatch.setattr(hashlib, "file_digest", digest)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(identify, [NAME] * 8, [file] * 8))
    assert calls == 1
    assert len(set(results)) == 1


def test_revalidate_name(registry: Path) -> None:
    invalid = NAME.model_copy(update={"name": "/private"})
    with pytest.raises(ValueError):
        register(invalid, sha256="a" * 64)
    assert not registry.exists()


def test_invalid_name_before_io(tmp_path: Path) -> None:
    invalid = NAME.model_copy(update={"name": "bad\udc80"})
    with pytest.raises(ValueError):
        identify(invalid, tmp_path / "absent")


def test_reject_fifo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    file = tmp_path / "weights"
    file.touch()
    original = os.open

    def swap(path: str, flags: int) -> int:
        assert flags & os.O_NONBLOCK
        file.unlink()
        os.mkfifo(file)
        return original(path, flags)

    monkeypatch.setattr(os, "open", swap)
    with pytest.raises(ValueError, match="regular"):
        identify(NAME, file)
    assert not models()
