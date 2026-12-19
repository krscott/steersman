"""User-wide model history. Discovery never implies a content identity."""

import fcntl
import hashlib
import os
import re
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    StringConstraints,
    ValidationError,
    field_validator,
)

from steersman.comfyui import MODEL_FOLDER, ComfyUI

type Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
type Folder = Annotated[str, StringConstraints(pattern=MODEL_FOLDER)]
type Source = Annotated[
    str,
    StringConstraints(
        pattern=r"^https://(civitai\.com/api/download/models/[1-9][0-9]*|huggingface\.co/[\w-]+/[\w-][\w.-]*/resolve/[0-9a-f]{40}/([\w-][\w.-]*/)*[\w-][\w.-]*)$"
    ),
]


class _Record(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", hide_input_in_errors=True, frozen=True
    )


class ModelName(_Record):
    model_config = ConfigDict(revalidate_instances="always")
    folder: Folder
    name: str

    @field_validator("name")
    @classmethod
    def relative(cls, name: str) -> str:
        name.encode("utf-8")
        parts = name.replace("\\", "/").split("/")
        if (
            re.match(r"^[A-Za-z]:[/\\]", name)
            or any(part in ("", ".", "..") for part in parts)
            or "\0" in name
        ):
            raise ValueError("Expected a relative ComfyUI model name")
        return name


class Model(_Record):
    sha256: Digest
    names: tuple[ModelName, ...]
    sources: tuple[Source, ...] = ()


class _Registry(_Record):
    version: Literal[1]
    models: tuple[Model, ...]
    cache: dict[str, Digest] = {}


def discover(client: ComfyUI, folder: Folder) -> list[ModelName]:
    """List one native ComfyUI category without touching registry or weights."""
    names: list[ModelName] = []
    for name in client.model_names(folder):
        try:
            names.append(ModelName(folder=folder, name=name))
        except ValidationError:
            continue
    return names


def _path() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home() / ".local/share"
    return data / "steersman/models.json"


def _read(path: Path) -> _Registry:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return _Registry(version=1, models=())
    registry = _Registry.model_validate_json(data)
    hashes = {model.sha256 for model in registry.models}
    if len(hashes) != len(registry.models) or not hashes.issuperset(
        registry.cache.values()
    ):
        raise ValueError("Inconsistent model identities in models.json")
    return registry


def models() -> tuple[Model, ...]:
    """Return all known identities, including every candidate for ambiguous names."""
    return _read(_path()).models


def _revision(info: os.stat_result) -> str:
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Select a regular model file")
    return f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"


def register(name: ModelName, *, sha256: Digest, source: Source | None = None) -> Model:
    """Record an explicitly supplied identity even when no local file exists."""
    return _save(
        Model(
            sha256=sha256,
            names=(name,),
            sources=(source,) if source is not None else (),
        )
    )


def identify(name: ModelName, file: Path) -> Model:
    """Hash one selected file on demand, reusing unchanged file revisions."""
    name = ModelName.model_validate(name)
    info = file.stat()
    before = _revision(info)
    path = _path()
    locks = path.parent / "locks"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    locks.mkdir(mode=0o700, exist_ok=True)
    # Lock in our own data directory so other applications can use the weights.
    with (locks / f"{info.st_dev}-{info.st_ino}").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        digest = _read(path).cache.get(before)
        if digest is None:
            # A FIFO swapped in since stat must not block before fstat.
            with open(
                file,
                "rb",
                opener=lambda path, flags: os.open(path, flags | os.O_NONBLOCK),
            ) as stream:
                if _revision(os.fstat(stream.fileno())) != before:
                    raise ValueError("Model changed before hashing")
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if _revision(os.fstat(stream.fileno())) != before:
                    raise ValueError("Model changed while hashing")
        if _revision(file.stat()) != before:
            raise ValueError("Model path changed while identifying")
        return _save(Model(sha256=digest, names=(name,)), before)


def _save(model: Model, revision: str | None = None) -> Model:
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Serialize just the read/merge/replace, leaving large reads outside the lock.
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        registry = _read(path)
        entries = {entry.sha256: entry for entry in registry.models}
        if old := entries.get(model.sha256):
            model = Model(
                sha256=model.sha256,
                names=tuple(dict.fromkeys(old.names + model.names)),
                sources=tuple(dict.fromkeys(old.sources + model.sources)),
            )
        entries[model.sha256] = model
        cache = registry.cache.copy()
        if revision:
            cache[revision] = model.sha256
        updated = _Registry(version=1, models=tuple(entries.values()), cache=cache)
        if registry != updated:
            with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temp:
                temp.write(updated.model_dump_json(indent=2).encode())
                temp.flush()
                os.fsync(temp.fileno())
                Path(temp.name).replace(path)
        return model
