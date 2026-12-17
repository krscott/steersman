import json
import os
import secrets
import stat
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from steersman.project import IMAGE_SUFFIXES, discover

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


def create_app(directory: Path) -> FastAPI:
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

    images: list[GalleryImage] = []
    for path, entry in sorted(discover(directory).items()):
        if path.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        output = entry.companion.extra.steersman_output
        images.append(
            GalleryImage(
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
        )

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
