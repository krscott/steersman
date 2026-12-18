import hashlib
import json
import math
import os
import secrets
import stat
from functools import partial
from pathlib import Path
from threading import Lock

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, JsonValue

from steersman.comfyui import ComfyUI, Document
from steersman.exporter import export_workflow
from steersman.form import FormField, read_form
from steersman.generation import resolve, run_batch
from steersman.project import IMAGE_SUFFIXES, Entry, discover

STATIC = Path(__file__).with_name("static")


class GalleryImage(BaseModel):
    name: str
    original: str | None
    preview: str | None
    batch: str
    seed: str | None
    inputs: str
    models: list[str]
    tags: list[str]
    favorite: bool


class Project(BaseModel):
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


class Job(BaseModel):
    path: str
    revision: str
    values: dict[str, str]


def _revision(graph: Document) -> str:
    return hashlib.sha256(json.dumps(graph).encode()).hexdigest()


def _format(value: JsonValue) -> str:
    return value if isinstance(value, str) else json.dumps(value, allow_nan=False)


def _parse(field: FormField, value: str) -> JsonValue:
    if field.kind == "text":
        return value
    parsed: JsonValue = json.loads(value)
    if type(parsed) is float and not math.isfinite(parsed):
        raise ValueError
    return parsed


def create_app(directory: Path, client: ComfyUI) -> FastAPI:
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])
    files: dict[str, tuple[Path, os.stat_result]] = {}

    def register(path: Path | None) -> str | None:
        if path is None:
            return None
        try:
            info = path.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        token = secrets.token_hex(16)
        files[token] = path, info
        return f"/api/images/{token}"

    def gallery_image(path: Path, entry: Entry) -> GalleryImage:
        output = entry.companion.extra.steersman_output
        return GalleryImage(
            name=_label(path.relative_to(directory)),
            original=register(path) if entry.present else None,
            preview=register(entry.preview),
            batch=f"{output.batch_id} · {output.batch_index + 1} of {output.batch_size}",
            seed=_seed(output.seed),
            inputs=json.dumps(output.resolved_inputs, indent=2, ensure_ascii=False)
            .encode("utf-8", "backslashreplace")
            .decode(),
            models=[model.name for model in output.models],
            tags=output.tags,
            favorite=output.favorite,
        )

    images = [
        gallery_image(path, entry)
        for path, entry in sorted(discover(directory).items())
        if path.suffix.lower() in IMAGE_SUFFIXES
    ]

    @app.get("/api/workflows")
    def workflows() -> list[str]:
        try:
            return client.workflows()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(
                502, "Check the ComfyUI address and connection."
            ) from None

    @app.get("/api/form")
    def form(path: str) -> WorkflowForm:
        try:
            graph = client.workflow(path)
            _, output = resolve(graph, partial(export_workflow, client), {})
            annotation = read_form(graph)
            return WorkflowForm(
                path=path,
                revision=_revision(graph),
                fields=(
                    [
                        Field(
                            key=f.key,
                            kind=f.kind,
                            value=_format(output.resolved_inputs[f.key]),
                        )
                        for f in annotation.fields
                    ]
                    if annotation
                    else []
                ),
            )
        except httpx.HTTPError:
            raise HTTPException(
                502, "Check the connection and refresh workflows."
            ) from None
        except ValueError:
            raise HTTPException(
                422, "Check the saved workflow, form and installed nodes in ComfyUI."
            ) from None

    busy = Lock()

    @app.post("/api/generate")
    def generate(request: Request, job: Job) -> list[GalleryImage]:
        if (
            request.headers.get("origin") != str(request.base_url).rstrip("/")
            or request.headers.get("x-steersman") != "generate"
        ):
            raise HTTPException(403)
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "A generation is already running.")
        try:
            try:
                graph = client.workflow(job.path)
                if job.revision != _revision(graph):
                    raise HTTPException(
                        409, "Workflow changed. Refresh and check its settings."
                    )
                annotation = read_form(graph)
                fields = annotation.fields if annotation else []
                if set(job.values) != {f.key for f in fields}:
                    raise ValueError
                values = {f.key: _parse(f, job.values[f.key]) for f in fields}
                resolved, output = resolve(
                    graph, partial(export_workflow, client), values
                )
            except (ValueError, OverflowError):
                raise HTTPException(
                    422,
                    "Check the form values and saved workflow. Nothing submitted.",
                ) from None
            except httpx.HTTPError:
                raise HTTPException(
                    502, "Check the ComfyUI connection. Nothing submitted."
                ) from None
            paths = run_batch(directory, client, resolved, output)
            entries = discover(directory, batch=paths[0].parent)
            results = [gallery_image(path, entries[path]) for path in paths]
            images.extend(results)
            return results
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(
                502,
                "Couldn’t confirm all results. Check the ComfyUI queue, history and project before submitting again.",
            ) from None
        finally:
            busy.release()

    @app.get("/api/project")
    def project() -> Project:
        return Project(
            name=_label(Path(directory.name or directory.anchor)), images=images
        )

    @app.get("/api/images/{token}")
    def image(token: str) -> Response:
        if token not in files:
            raise HTTPException(404)
        path, saved = files[token]
        try:
            with open(path, "rb", opener=_open) as stream:
                current = os.fstat(stream.fileno())
                if (
                    not os.path.samestat(saved, current)
                    or saved.st_ctime_ns != current.st_ctime_ns
                ):
                    raise HTTPException(404)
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
