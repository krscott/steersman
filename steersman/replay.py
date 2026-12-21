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
    text: bool = False


@dataclass
class Step:
    record: Companion
    inputs: dict[str, Approval]
    targets: dict[str, tuple[str, str]]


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
        targets: dict[str, tuple[str, str]] = {}
        if output.sources:
            try:
                str(path).encode("utf-8")
                form = read_form(record.model_dump(by_alias=True))
                if not form or any(
                    f.key not in output.sources for f in media_fields(form)
                ):
                    raise ValueError
                for field in form.fields:
                    if field.key not in output.sources:
                        continue
                    node = str(field.node_id)
                    if (
                        node not in output.prompt
                        and output.text_capture
                        and node in output.text_capture.generated_text
                    ):
                        prompt = output.text_capture.submitted_prompt[node]
                    else:
                        prompt = output.prompt[node]
                    if (
                        field.kind not in ("media", "text")
                        or (field.kind == "media" and prompt.class_type != "LoadImage")
                        or not isinstance(prompt.inputs.get(field.input), str)
                        or prompt.inputs[field.input]
                        != output.resolved_inputs.get(field.key)
                    ):
                        raise ValueError
                    source = output.sources[field.key]
                    local = source.local_path(path)
                    restore = local in known and not local.exists()
                    if restore:
                        visit(local)
                    targets[field.key] = node, field.input
                    inputs[field.key] = Approval(
                        text=field.kind == "text",
                        consumer=str(path),
                        field=field.key,
                        path=str(local),
                        expected=source.sha256,
                        restore=restore,
                    )
                if inputs.keys() != output.sources.keys():
                    raise ValueError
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
        steps[path] = Step(record, inputs, targets)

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
        flags = getattr(os, "O_PATH", 0) | os.O_DIRECTORY | os.O_NOFOLLOW
        parent = os.open(path.anchor, flags)
        stack.callback(os.close, parent)
        for part in path.parts[1:-1]:
            parent = os.open(
                part,
                flags,
                dir_fd=parent,
            )
            stack.callback(os.close, parent)
        yield parent


def read_source(
    path: Path, *, text: bool = False, expected: os.stat_result | None = None
) -> Source:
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
                data = stream.read()
                current = os.fstat(fd)
                if expected and (
                    not os.path.samestat(expected, current)
                    or expected.st_ctime_ns != current.st_ctime_ns
                ):
                    raise ValueError
                return Source.text(data) if text else Source.image(data)
    except Exception:
        raise HTTPException(
            409,
            f"Cannot use {path}. Restore readable UTF-8 text, PNG, JPEG, GIF or WebP without symlinks, or restart to rescan project companions.",
        ) from None


def authorized_source(approval: Approval, accepted: set[Approval]) -> Source:
    source = read_source(Path(approval.path), text=approval.text)
    if source.sha256 != approval.expected:
        override = approval.model_copy(update=dict(actual=source.sha256, restore=False))
        if override not in accepted:
            raise HTTPException(428, [override.model_dump()])
    return source
