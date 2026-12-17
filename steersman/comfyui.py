"""Synchronous access to a running ComfyUI server."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from pydantic import BaseModel, JsonValue, StringConstraints, TypeAdapter

type Document = dict[str, JsonValue]


class _Accepted(BaseModel):
    prompt_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]+$")]
    node_errors: Document


class _Status(BaseModel):
    status_str: Literal["success", "error"]
    completed: bool
    messages: list[JsonValue]


class _Entry(BaseModel):
    status: _Status
    outputs: dict[str, Document]


class ImageRef(BaseModel):
    filename: Annotated[str, StringConstraints(min_length=1)]
    subfolder: str
    type: Literal["output", "temp", "input"]


@dataclass(frozen=True)
class Image:
    node_id: str
    ref: ImageRef
    data: bytes


@dataclass(frozen=True)
class Result:
    outputs: dict[str, Document]
    images: list[Image]


class ExecutionError(RuntimeError):
    """ComfyUI recorded an unsuccessful execution."""


@dataclass(frozen=True)
class Submission:
    _http: httpx.Client
    prompt_id: str
    node_errors: Document

    def result(self) -> Result | None:
        """Check once. Missing history (including a pending prompt) returns None."""
        response = self._http.get(f"history/{self.prompt_id}").raise_for_status()
        history = TypeAdapter(dict[str, _Entry]).validate_json(response.content)
        if not history:
            return None
        entry = history[self.prompt_id]
        if entry.status.status_str != "success" or not entry.status.completed:
            raise ExecutionError(
                f"Prompt {self.prompt_id} failed: {entry.status.messages}"
            )

        images: list[Image] = []
        for node_id, output in entry.outputs.items():
            for ref in TypeAdapter(list[ImageRef]).validate_python(
                output.get("images", [])
            ):
                view = self._http.get(
                    "view", params=ref.model_dump()
                ).raise_for_status()
                images.append(Image(node_id, ref, view.content))
        return Result(entry.outputs, images)


@dataclass(frozen=True)
class ComfyUI:
    _http: httpx.Client

    def workflows(self) -> list[str]:
        response = self._http.get(
            "userdata", params={"dir": "workflows", "recurse": "true"}
        )
        if response.status_code == 404 and response.text == "Directory not found":
            return []
        paths = TypeAdapter(list[str]).validate_json(
            response.raise_for_status().content
        )
        return sorted(path for path in paths if path.lower().endswith(".json"))

    def workflow(self, path: str) -> Document:
        """Read a saved graph as-is, relative to the workflows directory."""
        if (
            not path.lower().endswith(".json")
            or "\\" in path
            or "\0" in path
            or any(part in ("", ".", "..") for part in path.split("/"))
        ):
            raise ValueError(f"Invalid workflow path: {path!r}")
        # ComfyUI unquotes the route parameter again after aiohttp decodes it.
        file = quote("workflows/" + path.replace("%", "%25"), safe="")
        response = self._http.get(f"userdata/{file}").raise_for_status()
        return TypeAdapter(dict[str, JsonValue]).validate_json(response.content)

    def submit(self, prompt: Document) -> Submission:
        """Queue an API-format prompt once. Never retry an ambiguous submission."""
        response = self._http.post("prompt", json={"prompt": prompt}).raise_for_status()
        accepted = _Accepted.model_validate_json(response.content)
        return Submission(self._http, accepted.prompt_id, accepted.node_errors)


@contextmanager
def connect(
    url: str = "http://127.0.0.1:8188", *, user: str | None = None, timeout: float = 30
) -> Generator[ComfyUI, None, None]:
    """Keep the connection pool open while using the client and its submissions."""
    base = httpx.URL(url)
    if (
        base.scheme not in ("http", "https")
        or not base.host
        or base.query
        or base.fragment
    ):
        raise ValueError(
            "Expected an HTTP(S) ComfyUI base URL without query or fragment"
        )
    headers = {"Comfy-User": user} if user is not None else {}
    with httpx.Client(
        base_url=base, headers=headers, timeout=timeout, trust_env=False
    ) as http:
        yield ComfyUI(http)
