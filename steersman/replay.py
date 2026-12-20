"""Resolve missing project originals and authorize source uploads for Replay."""

import os
import stat
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from steersman.companion import Companion
from steersman.form import media_fields, read_form
from steersman.generation import Source


class Approval(BaseModel, frozen=True):
    consumer: str
    field: str
    path: str
    expected: str
    actual: str | None = None
    restore: bool = False


@dataclass
class Step:
    record: Companion
    inputs: dict[str, Approval]


def plan(
    target: Path, load: Callable[[Path], Companion], known: set[Path]
) -> dict[Path, Step]:
    steps: dict[Path, Step] = {}
    visiting: set[Path] = set()

    def visit(path: Path) -> None:
        if path in steps:
            return
        if path in visiting:
            raise HTTPException(
                409, f"Replay cycle at {path}. Check companion source paths."
            )
        visiting.add(path)
        record = load(path)
        output = record.extra.steersman_output
        inputs: dict[str, Approval] = {}
        if output.sources:
            try:
                str(path).encode("utf-8")
                fields = media_fields(read_form(record.model_dump(by_alias=True)))
                if {f.key for f in fields} != output.sources.keys():
                    raise ValueError
                for field in fields:
                    node = str(field.node_id)
                    prompt = output.prompt[node]
                    if (
                        prompt.class_type != "LoadImage"
                        or not isinstance(prompt.inputs.get("image"), str)
                        or prompt.inputs["image"]
                        != output.resolved_inputs.get(field.key)
                    ):
                        raise ValueError
                    source = output.sources[field.key]
                    local = Path(os.path.abspath(path.parent / source.path))
                    restore = local in known and not local.exists()
                    if restore:
                        visit(local)
                    inputs[node] = Approval(
                        consumer=str(path),
                        field=field.key,
                        path=str(local),
                        expected=source.sha256,
                        restore=restore,
                    )
            except UnicodeError:
                raise HTTPException(
                    409, "Rename project paths to valid UTF-8 and restart to rescan."
                ) from None
            except (KeyError, ValueError, OSError):
                raise HTTPException(
                    409,
                    f"Check the media fields, paths and LoadImage inputs in {path.with_suffix('.json')}.",
                ) from None
        visiting.remove(path)
        steps[path] = Step(record, inputs)

    try:
        visit(target)
    except RecursionError:
        raise HTTPException(
            409, "Dependency chain too deep. Restore upstream originals first."
        ) from None
    return steps


@contextmanager
def open_parent(path: Path) -> Generator[int]:
    """Pin the parent of an absolute path without following symlinks."""
    with ExitStack() as stack:
        parent = os.open(path.anchor, os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, parent)
        for part in path.parts[1:-1]:
            parent = os.open(
                part,
                getattr(os, "O_PATH", 0) | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=parent,
            )
            stack.callback(os.close, parent)
        yield parent


def read_image(path: Path) -> Source:
    # Anchor each component to an open directory so a symlink swap cannot redirect a read.
    try:
        with open_parent(path) as parent, ExitStack() as stack:
            fd = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            stack.callback(os.close, fd)
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError
            with os.fdopen(fd, "rb", closefd=False) as stream:
                return Source.image(stream.read())
    except Exception:
        raise HTTPException(
            409,
            f"Cannot use {path}. Restore a readable PNG, JPEG, GIF or WebP without symlinks, or restart to rescan project companions.",
        ) from None


def authorized_image(approval: Approval, accepted: set[Approval]) -> Source:
    source = read_image(Path(approval.path))
    if source.sha256 != approval.expected:
        override = approval.model_copy(update=dict(actual=source.sha256, restore=False))
        if override not in accepted:
            raise HTTPException(428, [override.model_dump()])
    return source
