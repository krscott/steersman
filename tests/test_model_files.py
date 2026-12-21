import hashlib
from pathlib import Path

import httpx
import pytest

from steersman.model_files import ModelError, download
from steersman.registry import ModelName, register

SOURCE = "https://civitai.com/api/download/models/123"
MODEL = ModelName(folder="loras", name="sub/example.safetensors")
DIGEST = hashlib.sha256(b"weights").hexdigest()


@pytest.fixture
def target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    register(MODEL, sha256=DIGEST, source=SOURCE)
    file = tmp_path / MODEL.folder / MODEL.name
    file.parent.mkdir(parents=True)
    return file


@pytest.mark.parametrize("case", ["success", "wrong", "race", "redirect", "disconnect"])
@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="Linux model tree")
def test_download(
    tmp_path: Path, target: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    def respond(
        transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        assert str(request.url) == SOURCE
        assert not target.exists()
        if case == "redirect":
            return httpx.Response(
                302, headers={"Location": "https://example.org/weights"}
            )
        if case == "disconnect":
            raise httpx.ReadError("lost connection")
        if case == "race":
            target.write_bytes(b"user")
        return httpx.Response(200, content=b"other" if case == "wrong" else b"weights")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", respond)
    if case == "success":
        download(tmp_path, MODEL, DIGEST, SOURCE)
        assert target.read_bytes() == b"weights"
        with pytest.raises(ModelError, match="exists"):
            download(tmp_path, MODEL, DIGEST, SOURCE)
    elif case == "race":
        with pytest.raises(FileExistsError):
            download(tmp_path, MODEL, DIGEST, SOURCE)
        assert target.read_bytes() == b"user"
    else:
        with pytest.raises(httpx.ReadError if case == "disconnect" else ModelError):
            download(tmp_path, MODEL, DIGEST, SOURCE)
        assert not target.exists()
    assert not list(target.parent.glob("*.tmp"))


def test_authorization(
    tmp_path: Path, target: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def reject(
        transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        pytest.fail("unexpected network request")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reject)
    with pytest.raises(ModelError, match="Register"):
        download(tmp_path, MODEL, DIGEST, SOURCE + "4")
    with pytest.raises(ModelError, match="Register"):
        download(tmp_path, MODEL, "0" * 64, SOURCE)
    for name in (".safetensors", ".git/test.safetensors"):
        with pytest.raises(ModelError, match="supported"):
            download(tmp_path, ModelName(folder="loras", name=name), DIGEST, SOURCE)
    with pytest.raises(ModelError, match="supported"):
        download(
            tmp_path, ModelName(folder="vae", name="taehv.safetensors"), DIGEST, SOURCE
        )
    with pytest.raises(ModelError, match="Register"):
        download(
            tmp_path,
            ModelName(folder="vae", name="sub/taehv.safetensors"),
            DIGEST,
            SOURCE,
        )
    custom = ModelName(folder="custom_nodes", name=MODEL.name)
    register(custom, sha256=DIGEST, source=SOURCE)
    with pytest.raises(ModelError, match="supported"):
        download(tmp_path, custom, DIGEST, SOURCE)
    if not Path("/proc/self/fd").is_dir():
        with pytest.raises(ModelError, match="Linux"):
            download(tmp_path, MODEL, DIGEST, SOURCE)
        return
    target.parent.rename(tmp_path / "other")
    target.parent.symlink_to(tmp_path / "other")
    with pytest.raises(OSError):
        download(tmp_path, MODEL, DIGEST, SOURCE)
