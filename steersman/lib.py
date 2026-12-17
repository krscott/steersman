from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

STATIC = Path(__file__).with_name("static")


class Project(BaseModel):
    name: str


def create_app(directory: Path) -> FastAPI:
    app = FastAPI(openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1"])

    @app.get("/api/project")
    def project() -> Project:
        return Project(name=directory.name or directory.anchor)

    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app
