"""Run one saved workflow and keep its image batch in a project."""

import hashlib
import json
import os
import stat
import time
from collections.abc import Callable
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image
from pydantic import JsonValue

from steersman.comfyui import ComfyUI, Document, MediaFile, Result, Submission
from steersman.companion import (
    Companion,
    Output,
    ResultIdentity,
    SourceMedia,
    companion_path,
    parse_companion,
)
from steersman.exporter import Export as Export
from steersman.exporter import export_workflow
from steersman.form import Form, FormField, media_fields, read_form
from steersman.legacy import LegacyWorkflow
from steersman.model_files import preflight

type Exporter = Callable[[Document, Form | None, Document], Export]


def _check(field: FormField, value: JsonValue) -> None:
    allowed = {
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "text": (str,),
        "media": (str,),
    }
    if type(value) not in allowed[field.kind]:
        raise ValueError(f"Expected a {field.kind} value for field {field.key!r}")


def _seed(output: Output) -> int | None:
    seeds: set[int] = set()
    for node in output.prompt.values():
        for name, value in node.inputs.items():
            if name in {"seed", "noise_seed"}:
                if type(value) is not int or value < 0:
                    return None
                seeds.add(value)
    return seeds.pop() if len(seeds) == 1 else None


def _record(
    graph: Document, output: Output, identity: ResultIdentity | None = None
) -> bytes:
    extra = graph.get("extra", {})
    if not isinstance(extra, dict):
        raise ValueError("Expected a workflow extra object")
    if identity:
        extra = {**extra, "steersman_result": identity.model_dump()}
    data = json.dumps(
        {
            **graph,
            "extra": {**extra, "steersman_output": output.model_dump(warnings="error")},
        },
        allow_nan=False,
        indent=2,
    ).encode()
    parse_companion(data)
    return data


def resolve(
    workflow: Document, export: Exporter, overrides: Document
) -> tuple[Export, Output]:
    form = read_form(workflow)
    fields = form.fields if form else []
    if overrides.keys() - {field.key for field in fields}:
        raise ValueError("Only declared form fields can be overridden")
    for field in fields:
        if field.key in overrides:
            _check(field, overrides[field.key])

    result = export(workflow, deepcopy(form), overrides.copy())
    if read_form(result.workflow) != form:
        raise ValueError("Export changed the workflow form")
    output = Output.model_validate(
        dict(
            version=1,
            original_suffix=".png",
            batch_id=uuid4().hex,
            batch_size=1,
            batch_index=0,
            resolved_inputs={},
            seed=None,
            prompt=result.prompt,
            models=result.models,
            versions=result.versions,
            tags=[],
            favorite=False,
        )
    )
    for field in fields:
        node = output.prompt.get(str(field.node_id))
        if node is None or field.input not in node.inputs:
            raise ValueError(f"Export omitted the input for field {field.key!r}")
        value = node.inputs[field.input]
        _check(field, value)
        if field.key in overrides and overrides[field.key] != value:
            raise ValueError(f"Export changed the value for field {field.key!r}")
        output.resolved_inputs[field.key] = value
    output.seed = _seed(output)
    # Reject unusable companions before queueing, even for a seedless graph.
    _record(result.workflow, output)
    return result, output


def _wait(submission: Submission, polls: int) -> Result:
    for attempt in range(polls):
        if attempt:
            time.sleep(1)
        result = submission.result()
        if result is not None:
            return result
    raise TimeoutError(
        f"No history for ComfyUI prompt {submission.prompt_id}. "
        "Check the queue before submitting again."
    )


def _suffix(data: bytes, dimensions: tuple[int, int] | None = None) -> str:
    suffixes = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}
    with Image.open(BytesIO(data), formats=list(suffixes)) as image:
        # Match the viewer’s integrity check. Pillow needs a fresh decoder after verify.
        if dimensions and image.size != dimensions:
            raise ReplayMismatch("Image dimensions disagree with the saved request.")
        image.verify()
    with Image.open(BytesIO(data), formats=list(suffixes)) as image:
        image.load()
        if image.format not in suffixes:
            raise ValueError(f"Unsupported image format: {image.format}")
        return suffixes[image.format]


@dataclass(frozen=True)
class Source:
    data: bytes
    sha256: str
    name: str

    @classmethod
    def image(cls, data: bytes) -> "Source":
        digest = hashlib.sha256(data).hexdigest()
        name = f"steersman-{digest}{_suffix(data)}"
        return cls(data, digest, name)


def upload(
    client: ComfyUI,
    workflow: Document,
    output: Output,
    sources: dict[str, Source],
    *,
    paths: dict[str, str] | None = None,
) -> None:
    if not sources:
        return
    for key, source in sources.items():
        path = paths[key] if paths is not None else source.name
        output.sources[key] = SourceMedia(path=path, sha256=source.sha256)
    _record(workflow, output)
    for source in sources.values():
        client.upload_image(source.name, source.data)


def generate(
    project: Path,
    client: ComfyUI,
    workflow: str,
    export: Exporter | None = None,
    overrides: Document | None = None,
    *,
    models_dir: Path | None = None,
    polls: int = 600,
    sources: dict[str, Path] | None = None,
) -> list[Path]:
    """Submit once. A timeout does not cancel the job or imply it failed."""
    if polls < 1:
        raise ValueError("At least one history poll is required")
    if not stat.S_ISDIR(project.lstat().st_mode):
        raise NotADirectoryError(project)
    if export is None:
        export = partial(export_workflow, client)
    graph = client.workflow(workflow)
    form = read_form(graph)
    media = {f.key for f in media_fields(form)}
    if set(sources or {}) != media or media.intersection(overrides or {}):
        raise ValueError("Choose a source file for each media field")
    paths = {k: p.resolve(strict=True) for k, p in (sources or {}).items()}
    selected = {k: Source.image(p.read_bytes()) for k, p in paths.items()}
    values: Document = dict(overrides or {})
    values.update({key: source.name for key, source in selected.items()})
    resolved, output = resolve(graph, export, values)
    recorded: dict[str, str] = {}
    for key, path in paths.items():
        try:
            relative = os.path.relpath(path, project.resolve() / output.batch_id)
        except ValueError:  # Different drives
            relative = str(path)
        recorded[key] = relative
    preflight(client, output, models_dir, replay=False, sinks=resolved.sinks)
    upload(client, resolved.workflow, output, selected, paths=recorded)
    return save_batch(
        project, client.submit(resolved.prompt), resolved.workflow, output, polls=polls
    )


def save_batch(
    project: Path,
    submission: Submission,
    workflow: Document,
    output: Output,
    *,
    copies: dict[str, bytes] | None = None,
    polls: int = 600,
) -> list[Path]:
    files = _files(_completed(submission, polls))
    directory = project / output.batch_id
    originals: list[Path] = []
    output.batch_size = len(files)
    for index, (file, position) in enumerate(files):
        data = file.download()
        output.original_suffix = _suffix(data)
        output.batch_index = index
        original = directory / f"{index}{output.original_suffix}"
        identity = ResultIdentity(
            node=file.node_id, index=position, sha256=hashlib.sha256(data).hexdigest()
        )
        record = _record(workflow, output, identity)
        with ExitStack() as rollback:
            writes = {original: data, companion_path(original): record}
            if index == 0:
                directory.mkdir()
                rollback.callback(directory.rmdir)
                writes = {
                    directory / name: content
                    for name, content in (copies or {}).items()
                } | writes
            for path, content in writes.items():
                with path.open("xb") as stream:
                    rollback.callback(path.unlink)
                    stream.write(content)
            rollback.pop_all()
        originals.append(original)
    return originals


def _completed(submission: Submission, polls: int) -> Result:
    if submission.node_errors:
        raise RuntimeError(
            f"ComfyUI accepted prompt {submission.prompt_id} with node errors. "
            "Check the queue and rejected outputs before submitting again."
        )
    result = _wait(submission, polls)
    if result.invalid_image_refs:
        raise ValueError(
            "ComfyUI returned an invalid output or temporary image reference"
        )
    return result


def _files(result: Result) -> list[tuple[MediaFile, int]]:
    files = [file for file in result.files if file.ref.type != "input"]
    # Execution order varies across branches. Keep each node's own image order.
    files.sort(key=lambda file: file.node_id)
    if not files:
        raise ValueError("ComfyUI returned no output or temporary image files")

    positions: dict[str, int] = {}
    ordered: list[tuple[MediaFile, int]] = []
    for file in files:
        position = positions.get(file.node_id, 0)
        ordered.append((file, position))
        positions[file.node_id] = position + 1
    return ordered


class ReplayMismatch(ValueError):
    pass


def replay_image(submission: Submission, record: Companion) -> bytes:
    output = record.extra.steersman_output
    identity = record.extra.steersman_result
    result = _completed(submission, 600)
    if isinstance(record, LegacyWorkflow):
        images = result.outputs.get("9", {}).get("images")
        if (
            not isinstance(images, list)
            or len(images) != output.batch_size
            or len({(f.ref.subfolder, f.ref.filename) for f in result.files})
            != output.batch_size
            or any(f.node_id != "9" or f.ref.type != "output" for f in result.files)
        ):
            raise ReplayMismatch("Expected the saved image batch from node 9.")
    files = _files(result)
    if len(files) != output.batch_size:
        raise ReplayMismatch(
            f"Expected {output.batch_size} images, received {len(files)}."
        )
    file, position = files[output.batch_index]
    if identity and (file.node_id, position) != (identity.node, identity.index):
        raise ReplayMismatch("The producing node or image position changed.")
    data = file.download()
    suffix = output.original_suffix.lower()
    dimensions = record.dimensions if isinstance(record, LegacyWorkflow) else None
    if _suffix(data, dimensions) != (".jpg" if suffix == ".jpeg" else suffix):
        raise ReplayMismatch(f"Expected {suffix} image data.")
    return data
