import base64
import hashlib
import json
import logging
import math
import os
import secrets
import stat
from collections.abc import AsyncGenerator, Generator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from dataclasses import replace
from decimal import Decimal
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Lock
from typing import Literal

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, ConfigDict, JsonValue

from steersman import deletion
from steersman.comfyui import (
    ComfyUI,
    Document,
    ExecutionError,
    InvalidWorkflowName,
    Submission,
)
from steersman.companion import (
    Companion,
    Output,
    SourceMedia,
    Text,
    companion_path,
    parse_companion,
    unique_object,
)
from steersman.exporter import export_with_catalog
from steersman.form import media_fields, read_form
from steersman.generation import (
    CaptureError,
    Export,
    ReplayMismatch,
    Source,
    replay_output,
    resolve,
    save_batch,
    text_previews,
    upload,
)
from steersman.model_files import ModelError, preflight
from steersman.project import IMAGE_SUFFIXES, Entry, discover
from steersman.replay import Approval, authorized_source, plan, read_source

STATIC = Path(__file__).with_name("static")


class Metadata(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    revision: str
    tags: list[Text]
    favorite: bool


class GalleryImage(Metadata):
    name: str
    kind: Literal["text", "media"]
    dependencies: list[str]
    original: str | None
    preview: str | None
    batch_id: str
    batch_position: str
    batch_size: str
    seed: str | None
    inputs: str
    models: list[str]
    source: str
    replay: str | None = None
    verified_position: bool = False
    changed: bool | None = False


class TrashItem(BaseModel):
    token: str
    source: str
    name: str
    missing: bool


class Project(BaseModel):
    trash: list[TrashItem]
    name: str
    images: list[GalleryImage]


def _seed(value: int | None) -> str | None:
    return str(value) if value is not None else None


def _label(path: Path) -> str:
    return os.fsencode(path).decode("utf-8", "replace")


def _open(path: str, flags: int) -> int:
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


class Field(BaseModel):
    key: str
    kind: str
    value: str


class WorkflowForm(BaseModel):
    path: str
    revision: str
    fields: list[Field]
    batch_size: str | None = None
    batch_key: str | None = None
    matched: str | None = None
    sources: dict[str, SourceMedia] = {}


class Job(BaseModel):
    path: str
    revision: str
    values: dict[str, str]


class GenerateJob(Job):
    project_inputs: dict[str, str] = {}
    uploads: dict[str, str] = {}


class SaveJob(Job):
    name: str


def _signature(graph: Document, output: Output) -> bytes:
    form = read_form(graph)
    mappings = sorted(
        (field.key, field.kind, str(field.node_id), field.input)
        for field in (form.fields if form else [])
    )
    editable = {(node, name) for _, _, node, name in mappings}
    nodes = {
        key: (
            node.class_type,
            {
                name: value
                for name, value in node.inputs.items()
                if (key, name) not in editable
            },
        )
        for key, node in output.prompt.items()
    }
    return hashlib.sha256(
        json.dumps([mappings, nodes], sort_keys=True).encode()
    ).digest()


def _settings(
    output: Output,
    changes: dict[str, Document],
    fields: Document,
    *,
    edited: bool = False,
) -> str:
    # A changed selector can add or remove its dotted child inputs.
    nodes: dict[str, tuple[str, Document]] = {}
    prompt = (
        output.text_capture.submitted_prompt if output.text_capture else output.prompt
    )
    for key, node in prompt.items():
        names = changes.get(key, {})
        inputs = {
            name: value
            for name, value in node.inputs.items()
            if (name in names or any(name.startswith(parent + ".") for parent in names))
            == edited
        }
        nodes[key] = (node.class_type, inputs)
    return json.dumps([nodes, fields], sort_keys=True)


def _restore_named_widgets(
    graph: Document, edited: Document, changes: dict[str, Document]
) -> None:
    # apply_slots validates edits but can turn dictionaries into positional
    # lists, dropping extension keys that never appear in the API prompt.
    original, updated = graph["nodes"], edited["nodes"]
    assert isinstance(original, list) and isinstance(updated, list)
    for node, target in zip(original, updated, strict=True):
        assert isinstance(node, dict) and isinstance(target, dict)
        widgets = node.get("widgets_values")
        if not isinstance(widgets, dict):
            continue
        if node["id"] != target["id"]:
            raise ValueError
        target["widgets_values"] = widgets | changes.get(str(node["id"]), {})


def _prepare(
    catalog: Document,
    path: str,
    graph: Document,
    recorded: Output | None,
    job: Job | None = None,
) -> tuple[WorkflowForm, Export, Output]:
    export = partial(export_with_catalog, catalog)
    defaults, output = resolve(graph, export, {})
    if recorded:
        # A companion already contains the resolved graph. Reapplying unchanged
        # fields can rewrite named widgets or materialize unsaved defaults.
        if _settings(output, {}, output.resolved_inputs) != _settings(
            recorded, {}, recorded.resolved_inputs
        ):
            raise HTTPException(
                409,
                "The workflow no longer matches the recorded settings. Check the companion and installed node versions.",
            )
    # Widget positions depend on the connected server's node definitions.
    revision = hashlib.sha256(
        json.dumps([path, graph, defaults.prompt]).encode()
    ).hexdigest()
    annotation = read_form(graph)
    fields = [
        Field(key=f.key, kind=f.kind, value=_format(output.resolved_inputs[f.key]))
        for f in (annotation.fields if annotation else [])
    ]
    workflow = WorkflowForm(path=path, revision=revision, fields=fields)
    if recorded:
        workflow.sources = recorded.sources
    # Only a single batch input gives an unambiguous placeholder estimate.
    batches = [
        (node_id, node.inputs["batch_size"])
        for node_id, node in output.prompt.items()
        if "batch_size" in node.inputs
    ]
    if len(batches) == 1:
        node_id, size = batches[0]
        if type(size) is int:
            workflow.batch_size = str(size)
        if annotation:
            for field in annotation.fields:
                if str(field.node_id) == node_id and field.input == "batch_size":
                    workflow.batch_key = field.key
    if job is not None:
        if job.revision != revision:
            raise HTTPException(
                409,
                (
                    "Workflow changed. Copy the image again."
                    if recorded
                    else "Workflow changed. Refresh and check its settings."
                ),
            )
        if set(job.values) != {f.key for f in fields}:
            raise ValueError
        values = {
            f.key: _parse(f, job.values[f.key])
            for f in fields
            if f.value != job.values[f.key]
        }
        if isinstance(job, SaveJob) and any(
            f.key in values for f in media_fields(annotation)
        ):
            raise HTTPException(422, "Save keeps the recorded ComfyUI image names.")
        if values and annotation:
            settings = output.resolved_inputs | values
            changes: dict[str, Document] = {}
            for field in annotation.fields:
                if field.key in values:
                    changes.setdefault(str(field.node_id), {})[field.input] = values[
                        field.key
                    ]
            # Reapply dependent fields on edited nodes without rewriting others.
            overrides = {
                f.key: settings[f.key]
                for f in annotation.fields
                if str(f.node_id) in changes
            }
            edited, validated = resolve(graph, export, overrides)
            if not recorded:
                return workflow, edited, validated
            _restore_named_widgets(graph, edited.workflow, changes)
            # Verify the actual reusable graph, including the saved widget order.
            reopened, checked = resolve(edited.workflow, export, {})
            # Unchanged inputs must match the record. Selector children must
            # match the validated edit, even when absent from the form.
            if _settings(checked, changes, checked.resolved_inputs) != _settings(
                recorded, changes, settings
            ) or _settings(checked, changes, {}, edited=True) != _settings(
                validated, changes, {}, edited=True
            ):
                raise HTTPException(
                    422,
                    "This edit changes other saved inputs. Check the workflow in ComfyUI.",
                )
            return workflow, reopened, checked
    return workflow, defaults, output


def _format(value: JsonValue) -> str:
    return value if isinstance(value, str) else json.dumps(value, allow_nan=False)


def _parse(field: Field, value: str) -> JsonValue:
    if field.kind in ("text", "media"):
        return value
    try:
        if field.kind == "boolean":
            if value in ("true", "false"):
                return value == "true"
        elif field.kind == "integer" or value.strip().lstrip("+-").isdecimal():
            return int(value)
        else:
            number = float(value)
            if math.isfinite(number):
                return number
    except ValueError:
        pass
    raise HTTPException(422, f"Check {field.key} ({field.kind}). Nothing submitted.")


def _read_companion(directory: Path, path: Path, digest: bytes) -> bytes:
    try:
        parent = directory
        for part in path.parent.relative_to(directory).parts:
            parent /= part
            if not stat.S_ISDIR(parent.lstat().st_mode):
                raise ValueError
        metadata = companion_path(path)
        if not stat.S_ISDIR(directory.lstat().st_mode):
            raise ValueError
        if not stat.S_ISREG(metadata.lstat().st_mode):
            raise ValueError
        data = metadata.read_bytes()
        if hashlib.sha256(data).digest() != digest:
            raise ValueError
        return data
    except (OSError, ValueError):
        raise HTTPException(
            409, "Companion changed or unavailable. Restart to rescan."
        ) from None


def _exact_float(token: str) -> float:
    value = float(token)
    if Decimal(str(value)) != Decimal(token):
        raise ValueError("Cannot round workflow numbers")
    return value


def _update_metadata(directory: Path, path: Path, edit: Metadata) -> str:
    digest = bytes.fromhex(edit.revision)
    data = _read_companion(directory, path, digest)
    target = companion_path(path)
    try:
        # Keep extensions and omitted optional fields exactly as supplied.
        graph = json.loads(
            data, object_pairs_hook=unique_object, parse_float=_exact_float
        )
        output = graph["extra"]["steersman_output"]
        output.update(tags=edit.tags, favorite=edit.favorite)
        updated = json.dumps(graph, indent=2, allow_nan=False).encode()
        parse_companion(updated)
    except (ValueError, RecursionError, ArithmeticError):
        raise HTTPException(
            409, "Cannot safely rewrite this companion. Check its JSON."
        ) from None

    try:
        if not os.access(target, os.W_OK):
            raise PermissionError
        with ExitStack() as cleanup:
            with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
                temp = Path(stream.name)
                cleanup.callback(temp.unlink, missing_ok=True)
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            temp.chmod(target.stat().st_mode & 0o777)
            _read_companion(directory, path, digest)
            temp.replace(target)
    except OSError:
        raise HTTPException(
            409, "Cannot save companion. Check permissions and disk space."
        ) from None
    return hashlib.sha256(updated).hexdigest()


def _check_target(directory: Path, path: Path, digest: bytes) -> bytes:
    data = _read_companion(directory, path, digest)
    try:
        if not os.access(path.parent, os.W_OK | os.X_OK):
            raise ValueError
        try:
            path.lstat()
        except FileNotFoundError:
            return data
    except (OSError, ValueError):
        pass
    raise HTTPException(
        409,
        "Check for an existing original or inaccessible directory. Restart to rescan.",
    )


def create_app(
    directory: Path, client: ComfyUI, *, models_dir: Path | None = None
) -> FastAPI:
    directory = directory.resolve(strict=True)
    # Project reads can run during writes. Publish each transfer as one change.
    transfer = Lock()
    trash: dict[str, tuple[deletion.Trashed, GalleryImage]] = {}

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        yield
        for entry, _item in trash.values():
            try:
                entry.purge(directory)
            except (ValueError, OSError):
                logging.exception(
                    "Cannot empty Trash entry %s. Check files manually.", entry.folder
                )

    app = FastAPI(openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    files: dict[str, tuple[Path, os.stat_result]] = {}

    sources: dict[str, tuple[deletion.Target, GalleryImage]] = {}

    def register(path: Path, info: os.stat_result) -> str:
        token = secrets.token_hex(16)
        url = f"/api/images/{token}"
        files[url] = path, info
        return url

    def gallery_image(path: Path, entry: Entry) -> GalleryImage:
        output = entry.companion.extra.steersman_output
        source = secrets.token_hex(16)
        item = GalleryImage(
            source=source,
            kind="text" if path.suffix.lower() == ".txt" else "media",
            dependencies=[
                _label(local.relative_to(directory))
                for src in output.sources.values()
                if (local := src.local_path(path)).is_relative_to(directory)
            ],
            revision=entry.companion_digest.hex(),
            name=_label(path.relative_to(directory)),
            original=register(path, entry.original) if entry.original else None,
            preview=register(*entry.cached) if entry.cached else None,
            batch_id=output.batch_id,
            batch_position=str(output.batch_index + 1),
            batch_size=str(output.batch_size),
            seed=_seed(output.seed),
            inputs=json.dumps(output.resolved_inputs, indent=2, ensure_ascii=False)
            .encode("utf-8", "backslashreplace")
            .decode(),
            models=[model.name for model in output.models],
            tags=output.tags,
            favorite=output.favorite,
            verified_position=entry.companion.extra.steersman_result is not None,
        )
        target = deletion.Target(
            path,
            item.revision,
            entry.metadata,
            entry.original,
            entry.cached,
        )
        sources[source] = target, item
        if not entry.present:
            item.replay = f"/api/replay/{source}"
        return item

    order = [
        gallery_image(path, entry).source
        for path, entry in sorted(discover(directory).items())
        if path.suffix.lower() in IMAGE_SUFFIXES | {".txt"}
    ]

    # A refresh replaces the index. In-flight lookups can finish against
    # their own index without repopulating the new one.
    index: dict[str, tuple[bytes, bytes] | None] = {}

    keepalive = os.getenv("STEERSMAN_COMFY_KEEPALIVE") == "1"

    @app.get("/api/workflows")
    def list_workflows(response: Response) -> list[str]:
        paths = workflows()
        if keepalive:
            response.headers["X-Steersman-Keepalive"] = "1"
        return paths

    def workflows() -> list[str]:
        nonlocal index
        fresh: dict[str, tuple[bytes, bytes] | None] = {}
        index = fresh
        try:
            for path in client.workflows():
                fresh.setdefault(path, None)
            return sorted(fresh)
        except (httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "Check the ComfyUI address and connection."
            ) from None

    @app.get("/api/compatible")
    def compatible(kind: str) -> dict[str, list[str] | None]:
        paths = workflows()
        try:
            catalog = client.object_info()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(502, "Check the ComfyUI connection.") from None
        choices: dict[str, list[str] | None] = {}
        for path in paths:
            try:
                workflow, exported, _ = _prepare(
                    catalog, path, client.workflow(path), None
                )
                choices[path] = [
                    field.key
                    for field in workflow.fields
                    if field.kind == kind
                    and (kind == "media" or field.key in exported.text_fields)
                ]
            except httpx.TransportError:
                raise HTTPException(502, "Check the ComfyUI connection.") from None
            except httpx.HTTPStatusError as error:
                if error.response.status_code in (408, 502, 504):
                    raise HTTPException(502, "Check the ComfyUI connection.") from None
                choices[path] = None
            except (httpx.HTTPError, ValueError, OverflowError, RecursionError):
                choices[path] = None
        return choices

    def match_saved(catalog: Document, version: bytes, signature: bytes) -> str | None:
        candidates = index
        export = partial(export_with_catalog, catalog)
        for path in sorted(candidates):
            cached = candidates[path]
            if cached is None or cached[0] != version:
                try:
                    graph = client.workflow(path)
                    _, output = resolve(graph, export, {})
                    cached = version, _signature(graph, output)
                except httpx.HTTPStatusError as error:
                    if error.response.status_code in (408, 502, 504):
                        return None
                    continue
                except httpx.TransportError:
                    # Avoid waiting out the same outage for every saved file.
                    return None
                except (
                    httpx.HTTPError,
                    httpx.InvalidURL,
                    ValueError,
                    OverflowError,
                    RecursionError,
                ):
                    # Discovery is optional. Retry failed reads on the next copy.
                    continue
                candidates[path] = cached
            if cached[1] == signature:
                return path
        return None

    def prepare(
        path: str, job: Job | None = None
    ) -> tuple[WorkflowForm, Export, Output]:
        # Gallery tokens cannot collide with saved workflow paths ending in .json.
        if pair := sources.get(path):
            target, item = pair
            original = target.path
            data = _read_companion(directory, original, bytes.fromhex(item.revision))
            graph: Document = json.loads(data)
            extra = graph["extra"]
            assert isinstance(extra, dict)
            recorded = Output.model_validate(extra.pop("steersman_output"))
            extra.pop("steersman_result", None)
            catalog = client.object_info()
            result = _prepare(catalog, path, graph, recorded, job)
            if job is None:
                workflow, _, output = result
                version = hashlib.sha256(json.dumps(catalog).encode()).digest()
                workflow.matched = match_saved(
                    catalog, version, _signature(graph, output)
                )
            return result
        if not path.lower().endswith(".json"):
            raise HTTPException(409, "Source unavailable. Reload the gallery.")
        graph = client.workflow(path)
        return _prepare(client.object_info(), path, graph, None, job)

    @app.get("/api/form")
    def form(path: str) -> WorkflowForm:
        try:
            workflow, _, _ = prepare(path)
            return workflow
        except httpx.HTTPError:
            raise HTTPException(
                502, "Check the connection and refresh workflows."
            ) from None
        except (ValueError, OverflowError):
            raise HTTPException(
                422, "Check the saved workflow, form and installed nodes in ComfyUI."
            ) from None

    busy = Lock()

    def check_origin(request: Request, action: str) -> None:
        if (
            request.headers.get("origin") != str(request.base_url).rstrip("/")
            or request.headers.get("x-steersman") != action
        ):
            raise HTTPException(403)

    @app.post("/api/keepalive", status_code=204)
    def heartbeat(request: Request) -> Response:
        check_origin(request, "keepalive")
        if not keepalive:
            raise HTTPException(404)
        try:
            client.keepalive()
        except httpx.HTTPError:
            raise HTTPException(502) from None
        return Response(status_code=204)

    @contextmanager
    def reserve(request: Request, action: str) -> Generator[None]:
        check_origin(request, action)
        if action != "save" and (
            not directory.is_dir()
            or directory.is_symlink()
            or not os.access(directory, os.W_OK | os.X_OK)
        ):
            raise HTTPException(403, "Project is not writable. Check permissions.")
        if not busy.acquire(blocking=False):
            raise HTTPException(
                409, "Another operation is running. Try again when it finishes."
            )
        try:
            yield
        finally:
            busy.release()

    def check_models(
        output: Output, *, replay: bool, sinks: set[str] | None = None
    ) -> None:
        try:
            preflight(client, output, models_dir, replay=replay, sinks=sinks)
        except ModelError as error:
            status = (
                "This step was not submitted. Completed restores are kept."
                if replay
                else "Nothing submitted."
            )
            raise HTTPException(409, f"{error} {status}") from None

    @contextmanager
    def submit(prompt: Document, *, replay: bool) -> Generator[Submission]:
        submission: Submission | None = None
        try:
            try:
                submission = client.submit(prompt)
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 400:
                    raise HTTPException(
                        422,
                        (
                            "ComfyUI rejected the prompt. Check nodes, models and source files in ComfyUI."
                            if replay
                            else "ComfyUI rejected the prompt. Check the workflow and form values."
                        ),
                    ) from None
                raise
            if submission.node_errors:
                raise HTTPException(
                    502,
                    f"ComfyUI accepted prompt {submission.prompt_id} with rejected nodes. Check ComfyUI for any outputs before submitting again.",
                )
            yield submission
        except HTTPException:
            raise
        except ReplayMismatch as error:
            raise HTTPException(
                409,
                f"{error} Check ComfyUI history and installed nodes.",
            ) from None
        except CaptureError as error:
            assert submission is not None
            raise HTTPException(
                502, f"ComfyUI accepted prompt {submission.prompt_id}. {error}"
            ) from None
        except ExecutionError as error:
            raise HTTPException(
                502, f"{error}. Check execution details in ComfyUI."
            ) from None
        except Exception:
            status = (
                f"ComfyUI accepted prompt {submission.prompt_id}."
                if submission
                else "Submission uncertain."
            )
            raise HTTPException(
                502,
                f"{status} Couldn’t confirm all results. Check the queue, history and project before submitting again.",
            ) from None

    @app.post("/api/metadata/{source}")
    def metadata(request: Request, source: str, edit: Metadata) -> GalleryImage:
        with reserve(request, "metadata"):
            if source not in sources:
                raise HTTPException(409, "Image unavailable. Reload the gallery.")
            target, item = sources[source]
            path = target.path
            if item.revision != edit.revision:
                raise HTTPException(409, "Metadata changed. Reload the gallery.")
            revision = _update_metadata(directory, path, edit)
            updated = item.model_copy(
                update=dict(tags=edit.tags, favorite=edit.favorite, revision=revision)
            )
            target = replace(
                target, revision=revision, metadata=companion_path(path).lstat()
            )
            sources[source] = target, updated
            return updated

    def restore(path: Path, item: GalleryImage, record: Companion) -> GalleryImage:
        digest = bytes.fromhex(item.revision)
        _check_target(directory, path, digest)
        prompt = record.extra.steersman_output.model_dump()["prompt"]
        with submit(prompt, replay=True) as submission:
            identity = record.extra.steersman_result
            data = replay_output(submission, record.extra.steersman_output, identity)
            _check_target(directory, path, digest)
            try:
                # Use the same umask as Generate. Publish only after close, without replacement.
                temp = path.with_name(f".steersman-{secrets.token_hex(16)}.tmp")
                with ExitStack() as cleanup:
                    with temp.open("xb") as stream:
                        cleanup.callback(temp.unlink)
                        stream.write(data)
                    _check_target(directory, path, digest)
                    os.link(temp, path)
                original = path.lstat()
                if not stat.S_ISREG(original.st_mode):
                    raise OSError
            except OSError:
                raise HTTPException(
                    409,
                    "Couldn’t restore the original. Check for an existing file, disk space and write permissions. Restart to rescan.",
                ) from None
            restored = item.model_copy()
            restored.original = register(path, original)
            target = replace(sources[item.source][0], original=original)
            restored.preview = None
            restored.changed = (
                identity.sha256 != hashlib.sha256(data).hexdigest()
                if identity
                else None
            )
            restored.replay = None
            sources[item.source] = target, restored
            return restored

    @app.post("/api/replay/{token}")
    def replay(
        request: Request, token: str, approvals: list[Approval] | None = None
    ) -> GalleryImage:
        with reserve(request, "replay"):
            if token not in sources or not sources[token][1].replay:
                raise HTTPException(409, "Replay unavailable. Reload the gallery.")
            target = sources[token][0].path
            gallery = {tracked.path: item for tracked, item in sources.values()}

            def load(path: Path) -> Companion:
                return parse_companion(
                    _check_target(
                        directory, path, bytes.fromhex(gallery[path].revision)
                    )
                )

            steps = plan(target, load, set(gallery))
            accepted = set(approvals or [])
            accepted.update(
                a.model_copy(update=dict(restore=False))
                for a in list(accepted)
                if a.restore
            )
            pending = [
                a
                for step in steps.values()
                for a in step.inputs.values()
                if a not in accepted
            ]
            if pending:
                raise HTTPException(428, [a.model_dump() for a in pending])

            # Check existing inputs before starting any jobs. Recheck the bytes
            # used for upload after upstream execution or a filesystem edit.
            if len(steps) > 1:
                for step in steps.values():
                    for approval in step.inputs.values():
                        if not approval.restore:
                            authorized_source(approval, accepted)
            for path, step in steps.items():
                output = step.record.extra.steersman_output
                selected = {
                    node: authorized_source(a, accepted)
                    for node, a in step.inputs.items()
                }
                for key, source in selected.items():
                    node, name = step.targets[key]
                    if node in output.prompt:
                        output.prompt[node].inputs[name] = source.name
                check_models(output, replay=True)
                for key, source in selected.items():
                    if step.inputs[key].text:
                        continue
                    try:
                        client.upload_image(source.name, source.data)
                    except (ValueError, httpx.HTTPError):
                        raise HTTPException(
                            502,
                            f"Could not confirm upload of {step.inputs[key].path}. Check ComfyUI inputs and connection.",
                        ) from None
                try:
                    restored = restore(path, gallery[path], step.record)
                except HTTPException as error:
                    raise HTTPException(
                        error.status_code,
                        f"{gallery[path].name}: {error.detail} Completed restores are kept.",
                    ) from None
                if path == target:
                    return restored
            raise AssertionError("Replay plan missing target")

    def edited(job: Job) -> tuple[Export, Output]:
        try:
            _, resolved, output = prepare(job.path, job)
            return resolved, output
        except (ValueError, OverflowError):
            raise HTTPException(
                422, "Check the form values and saved workflow. Nothing submitted."
            ) from None
        except httpx.HTTPError:
            raise HTTPException(
                502, "Check the ComfyUI connection. Nothing submitted."
            ) from None

    @app.post("/api/save")
    def save(request: Request, job: SaveJob) -> str:
        with reserve(request, "save"):
            if job.path not in sources:
                raise HTTPException(409, "Copy an image to Generator first.")
            resolved, _ = edited(job)
            try:
                path = client.create_workflow(job.name, resolved.workflow)
                index[path] = None
                return path
            except InvalidWorkflowName:
                raise HTTPException(
                    422,
                    "Use 1–80 letters (A–Z), digits, hyphens, underscores or internal spaces. Avoid reserved names.",
                ) from None
            except FileExistsError:
                raise HTTPException(
                    409, "Workflow already exists. Choose another name."
                ) from None
            except (ValueError, httpx.HTTPError):
                raise HTTPException(
                    502,
                    "Couldn’t confirm save. Check the name and ComfyUI workflows before retrying.",
                ) from None

    @app.post("/api/generate")
    def generate(request: Request, job: GenerateJob) -> list[GalleryImage]:
        with reserve(request, "generate"):
            try:
                selected = {
                    key: Source.image(base64.b64decode(data, validate=True))
                    for key, data in job.uploads.items()
                }
            except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                raise HTTPException(
                    422,
                    "Choose a valid PNG, JPEG, GIF or WebP image. Nothing submitted.",
                ) from None
            source_paths = {key: source.name for key, source in selected.items()}
            project_text: dict[str, Source] = {}
            originals: dict[str, Path] = {}
            for key, token in job.project_inputs.items():
                pair = sources.get(token)
                if not pair or key in selected:
                    raise HTTPException(
                        409, "Choose a current gallery item for each input."
                    )
                target, item = pair
                if not target.original:
                    raise HTTPException(409, "Replay the missing original first.")
                _read_companion(directory, target.path, bytes.fromhex(item.revision))
                source = read_source(
                    target.path, text=item.kind == "text", expected=target.original
                )
                if item.kind == "text":
                    if job.values.get(key) != source.name:
                        raise HTTPException(
                            409, "Text changed. Choose the source again."
                        )
                    project_text[key] = source
                else:
                    selected[key] = source
                originals[key] = target.path
            job.values.update({k: s.name for k, s in selected.items()})
            resolved, output = edited(job)
            form = read_form(resolved.workflow)
            media = {f.key for f in media_fields(form)}
            if project_text.keys() - resolved.text_fields:
                raise HTTPException(422, "Choose a text field.")
            for key, path in originals.items():
                source_paths[key] = os.path.relpath(path, directory / output.batch_id)
            for key, source in project_text.items():
                output.sources[key] = SourceMedia(
                    path=source_paths[key], sha256=source.sha256
                )
            if selected.keys() != media:
                raise HTTPException(
                    422, "Choose a local image for each media field. Nothing submitted."
                )
            try:
                previews = text_previews(output, resolved.sinks)
            except CaptureError as error:
                raise HTTPException(422, f"{error} Nothing submitted.") from None
            check_models(output, replay=False, sinks=resolved.sinks)
            try:
                upload(client, resolved.workflow, output, selected, paths=source_paths)
            except (ValueError, httpx.HTTPError):
                raise HTTPException(
                    502,
                    "Couldn’t confirm source upload. Check ComfyUI input files. Nothing queued.",
                ) from None
            with submit(resolved.prompt, replay=False) as submission:
                paths = save_batch(
                    directory,
                    submission,
                    resolved.workflow,
                    output,
                    previews=previews,
                    sinks=resolved.sinks,
                    copies={
                        s.name: s.data for k, s in selected.items() if k in job.uploads
                    },
                )
                entries = discover(directory, batch=paths[0].parent)
                results = [gallery_image(path, entries[path]) for path in paths]
                order[:0] = [item.source for item in results]
                return results

    @app.post("/api/delete")
    def delete(
        request: Request, body: deletion.DeleteRequest
    ) -> deletion.Review | list[TrashItem]:
        with reserve(request, "delete"):
            chosen: dict[str, deletion.Target] = {}
            try:
                if not body.selected:
                    raise ValueError
                for selection in body.selected:
                    target, item = sources[selection.source]
                    if (
                        selection.source in chosen
                        or selection.revision != item.revision
                        or selection.original != item.original
                    ):
                        raise ValueError
                    chosen[item.source] = target
                review, moves = deletion.review(
                    directory,
                    list(chosen.values()),
                    [entry for entry, _ in trash.values()],
                )
                risky = any(output.downstream for output in review.outputs)
                if risky and body.confirmation is None:
                    return review
                if body.confirmation != (review.confirmation if risky else None):
                    raise ValueError
            except UnicodeError:
                raise HTTPException(
                    409,
                    "Check project paths for invalid UTF-8. Undo any wanted items before restarting.",
                ) from None
            except OSError as error:
                location = Path(error.filename or directory)
                label = _label(
                    location.relative_to(directory)
                    if location.is_relative_to(directory)
                    else Path(location.name)
                )
                raise HTTPException(
                    409,
                    f"Cannot inspect or remove {label!r}. Check that the file exists and is accessible. Undo any wanted items before restarting to rescan.",
                ) from None
            except (KeyError, ValueError):
                raise HTTPException(
                    409,
                    "Selection or dependencies changed. Check for symlinks and hard links. Undo any wanted items before restarting.",
                ) from None

            try:
                for source, move in zip(chosen, moves, strict=True):
                    moved = replace(move, target=move.move(directory))
                    with transfer:
                        _, item = sources.pop(source)
                        trash[move.folder.name] = moved, item
            except (OSError, ValueError):
                raise HTTPException(
                    409,
                    "Move interrupted. Reload to check Trash and inspect .steersman-trash before stopping the server.",
                ) from None
            return trash_items()

    def trash_items() -> list[TrashItem]:
        return [
            TrashItem(
                token=token,
                source=item.source,
                name=item.name,
                missing=item.original is None,
            )
            for token, (_, item) in trash.items()
        ]

    @app.post("/api/undo/{token}")
    def undo(request: Request, token: str) -> GalleryImage:
        with reserve(request, "undo"):
            if token not in trash:
                raise HTTPException(
                    404, "This entry is no longer in Trash. Check the gallery."
                )
            move, item = trash[token]
            try:
                target = move.move(directory, undo=True)
            except (OSError, ValueError):
                raise HTTPException(
                    409,
                    "Cannot undo. Check for conflicts or changed files. Recover from .steersman-trash before stopping the server.",
                ) from None
            if item.original and target.original:
                files[item.original] = target.path, target.original
            if item.preview and target.preview:
                files[item.preview] = target.preview
            with transfer:
                sources[item.source] = target, item
                del trash[token]
            move.cleanup(directory)
            return item

    @app.get("/api/project")
    def project() -> Project:
        with transfer:
            return Project(
                trash=trash_items(),
                name=_label(Path(directory.name or directory.anchor)),
                images=[
                    pair[1] for source in order.copy() if (pair := sources.get(source))
                ],
            )

    @app.get("/api/images/{token}")
    def image(token: str) -> Response:
        if not (registered := files.get(f"/api/images/{token}")):
            raise HTTPException(404)
        path, saved = registered
        try:
            with open(path, "rb", opener=_open) as stream:
                current = os.fstat(stream.fileno())
                if (
                    not os.path.samestat(saved, current)
                    or saved.st_ctime_ns != current.st_ctime_ns
                ):
                    raise HTTPException(404)
                if path.suffix.lower() == ".txt":
                    media_type = "text/plain"
                    data = stream.read()
                    data.decode()
                else:
                    with Image.open(
                        stream, formats=["PNG", "JPEG", "GIF", "WEBP"]
                    ) as decoded:
                        media_type = Image.MIME[decoded.format or ""]
                        decoded.verify()
                    stream.seek(0)
                    data = stream.read()
                if os.fstat(stream.fileno()).st_ctime_ns != saved.st_ctime_ns:
                    raise HTTPException(404)
        except Exception:
            # Pillow plugins raise different exceptions on malformed images.
            raise HTTPException(404) from None
        return Response(
            data,
            media_type=media_type,
            headers={
                "Cache-Control": "no-store",
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            },
        )

    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
