"""Review and remove explicitly selected outputs in a trusted project."""

import errno
import hashlib
import os
import stat
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from steersman.companion import companion_path
from steersman.project import discover


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    source: str
    revision: str
    original: str | None


class DeleteRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    selected: list[Selection]
    confirmation: str | None = None


class Removal(BaseModel):
    name: str
    files: list[str]
    downstream: list[str]


class Review(BaseModel):
    outputs: list[Removal]
    confirmation: str


@dataclass(frozen=True)
class Target:
    path: Path
    revision: str
    metadata: os.stat_result
    original: os.stat_result | None
    preview: tuple[Path, os.stat_result] | None

    def files(self) -> dict[Path, os.stat_result | None]:
        # Keep history until the media and preview have been removed.
        files = {self.path: self.original}
        if self.preview:
            files.update([self.preview])
        files[companion_path(self.path)] = self.metadata
        return files


def check(path: Path, expected: os.stat_result | None, *, remove: bool = False) -> None:
    with ExitStack() as stack:
        parent = None
        for part in path.parts[:-1]:
            parent = os.open(
                part,
                getattr(os, "O_PATH", 0) | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent,
            )
            stack.callback(os.close, parent)
        try:
            current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            if expected is None:
                return
            raise
        if (
            expected is None
            or not stat.S_ISREG(current.st_mode)
            or not os.path.samestat(current, expected)
            or current.st_ctime_ns != expected.st_ctime_ns
        ):
            raise ValueError
        if remove:
            os.unlink(path.name, dir_fd=parent)


def review(root: Path, targets: list[Target]) -> Review:
    def label(path: Path) -> str:
        return str(path.relative_to(root)).encode().decode()

    index = discover(root, read_only=True)
    consumers: dict[Path, set[Path]] = {}
    for path, entry in index.items():
        for source in entry.companion.extra.steersman_output.sources.values():
            local = source.local_path(path)
            consumers.setdefault(local, set()).add(path)

    selected = {target.path for target in targets}
    outputs: list[Removal] = []
    for target in targets:
        if index[target.path].companion_digest.hex() != target.revision:
            raise ValueError
        files = target.files()
        for path, expected in files.items():
            check(path, expected)
            if expected is None:
                continue
            if not os.access(path.parent, os.W_OK | os.X_OK):
                raise PermissionError(
                    errno.EACCES, "Directory not writable", path.parent
                )
            # Removing one hard link invalidates the other gallery URLs.
            if expected.st_nlink != 1:
                raise HTTPException(
                    409,
                    f"Cannot delete {label(path)!r} because it has other hard links. Deselect {label(target.path)!r} and try again.",
                )
        seen: set[Path] = set()
        pending = list(files)
        while pending:
            for consumer in consumers.get(pending.pop(), ()):
                if consumer not in seen:
                    seen.add(consumer)
                    pending.append(consumer)
        outputs.append(
            Removal(
                name=label(target.path),
                files=[label(path) for path, expected in files.items() if expected],
                downstream=sorted(label(path) for path in seen - selected),
            )
        )
    digest = hashlib.sha256(repr((targets, outputs)).encode()).hexdigest()
    return Review(outputs=outputs, confirmation=digest)
