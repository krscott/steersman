"""Review and remove explicitly selected outputs in a trusted project."""

import errno
import hashlib
import os
import secrets
import stat
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from steersman.companion import companion_path
from steersman.project import TRASH, discover, revision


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


def parent_fd(stack: ExitStack, path: Path, *, create_under: Path | None = None) -> int:
    parent = None
    for i, part in enumerate(path.parts[:-1]):
        if create_under and i >= len(create_under.parts):
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
        parent = os.open(
            part,
            getattr(os, "O_PATH", 0) | os.O_DIRECTORY | os.O_NOFOLLOW,
            dir_fd=parent,
        )
        stack.callback(os.close, parent)
    assert parent is not None
    return parent


def verify(parent: int, path: Path, expected: os.stat_result | None) -> None:
    try:
        current = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        if expected is None:
            return
        raise
    if (
        expected is None
        or not stat.S_ISREG(current.st_mode)
        or revision(current) != revision(expected)
    ):
        raise ValueError


@dataclass(frozen=True)
class Trashed:
    folder: Path
    target: Target
    inputs: set[Path]

    def stored(self, root: Path, path: Path) -> Path:
        return self.folder / path.relative_to(root)

    def purge(self, root: Path) -> None:
        files = [
            (self.stored(root, path), info)
            for path, info in self.target.files().items()
            if info
        ]
        for path, info in files:
            with ExitStack() as stack:
                verify(parent_fd(stack, path), path, info)
        for path, info in files:
            with ExitStack() as stack:
                parent = parent_fd(stack, path)
                verify(parent, path, info)
                os.unlink(path.name, dir_fd=parent)
        self.cleanup(root)

    def cleanup(self, root: Path) -> None:
        directories = {self.folder}
        for path in self.target.files():
            directory = self.stored(root, path).parent
            while directory != self.folder:
                directories.add(directory)
                directory = directory.parent
        for directory in sorted(directories, reverse=True):
            with ExitStack() as stack, suppress(OSError):
                os.rmdir(directory.name, dir_fd=parent_fd(stack, directory))

    def move(self, root: Path, *, undo: bool = False) -> Target:
        # Stage every name without replacement before removing any source.
        # A failed move leaves the files recoverable at one or both locations.
        paths = self.target.files()
        staged: dict[Path, os.stat_result] = {}
        with ExitStack() as stack:
            transfers: list[tuple[Path, int, int, os.stat_result]] = []
            for path, info in paths.items():
                stored = self.stored(root, path)
                live = parent_fd(stack, path)
                verify(live, path, None if undo else info)
                if info is None:
                    continue
                hidden = parent_fd(stack, stored, create_under=None if undo else root)
                verify(hidden, stored, info if undo else None)
                src, dst = (hidden, live) if undo else (live, hidden)
                transfers.append((path, src, dst, info))
            for path, src, dst, info in transfers:
                verify(src, path, info)
                os.link(
                    path.name,
                    path.name,
                    src_dir_fd=src,
                    dst_dir_fd=dst,
                    follow_symlinks=False,
                )
                linked = os.stat(path.name, dir_fd=dst, follow_symlinks=False)
                if not os.path.samestat(linked, info) or linked.st_nlink != 2:
                    raise ValueError
                staged[path] = linked
            for path, src, dst, info in transfers:
                verify(src, path, staged[path])
                verify(dst, path, staged[path])
                os.unlink(path.name, dir_fd=src)
                current = os.stat(path.name, dir_fd=dst, follow_symlinks=False)
                if not os.path.samestat(current, info) or current.st_nlink != 1:
                    raise ValueError
                staged[path] = current
        target = self.target
        return Target(
            target.path,
            target.revision,
            staged[companion_path(target.path)],
            staged.get(target.path),
            (target.preview[0], staged[target.preview[0]]) if target.preview else None,
        )


def review(
    root: Path, targets: list[Target], trash: list[Trashed]
) -> tuple[Review, list[Trashed]]:
    def label(path: Path) -> str:
        return str(path.relative_to(root)).encode().decode()

    try:
        index = discover(root, mode="dependencies")
    except ValueError as error:
        raise HTTPException(409, str(error)) from None
    inputs: dict[Path, set[Path]] = {}
    consumers: dict[Path, set[Path]] = {}
    for path, entry in index.items():
        inputs[path] = {
            source.local_path(path)
            for source in entry.companion.extra.steersman_output.sources.values()
        }
    for item in trash:
        inputs.setdefault(item.target.path, set()).update(item.inputs)
    for path, paths in inputs.items():
        for local in paths:
            consumers.setdefault(local, set()).add(path)

    selected = {target.path for target in targets}
    outputs: list[Removal] = []
    for target in targets:
        if index[target.path].companion_digest.hex() != target.revision:
            raise ValueError
        files = target.files()
        for path, expected in files.items():
            with ExitStack() as stack:
                verify(parent_fd(stack, path), path, expected)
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
    return Review(outputs=outputs, confirmation=digest), [
        Trashed(root / TRASH / secrets.token_hex(16), target, inputs[target.path])
        for target in targets
    ]
