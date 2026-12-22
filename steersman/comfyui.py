"""Synchronous access to a running ComfyUI server."""

import json
import ntpath
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
from pydantic import (
    BaseModel,
    ConfigDict,
    JsonValue,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
)

MODEL_FOLDER = r"^[a-zA-Z0-9_-]+$"

type Document = dict[str, JsonValue]


_response_config = ConfigDict(hide_input_in_errors=True)


class _Accepted(BaseModel):
    model_config = _response_config

    prompt_id: Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]+$")]
    node_errors: Document


class _Status(BaseModel):
    status_str: Literal["success", "error"]
    completed: bool
    messages: list[JsonValue]


class _Entry(BaseModel):
    status: _Status
    outputs: dict[str, Document]


_history = TypeAdapter(dict[str, _Entry], config=_response_config)
_paths = TypeAdapter(list[str], config=_response_config)
_document = TypeAdapter(dict[str, JsonValue], config=_response_config)


class FileRef(BaseModel):
    filename: str
    subfolder: str = ""
    type: Literal["output", "temp", "input"]

    @field_validator("filename")
    @classmethod
    def basename(cls, name: str) -> str:
        # /view strips directories (including drive prefixes on Windows)
        # and interprets asset hashes and folder annotations specially.
        if (
            not name
            or "\0" in name
            or ntpath.basename(name) != name
            or name.startswith("blake3:")
            or name.endswith(("[input]", "[output]", "[temp]"))
        ):
            raise ValueError("Expected an unambiguous media filename")
        return name


@dataclass(frozen=True)
class MediaFile:
    node_id: str
    ref: FileRef
    _http: httpx.Client

    def download(self) -> bytes:
        """Fetch just this file while the client is open."""
        response = self._http.get(
            "view", params=self.ref.model_dump()
        ).raise_for_status()
        mime = (
            response.headers.get("content-type", "").partition(";")[0].strip().lower()
        )
        if mime.startswith("text/") or mime in (
            "application/json",
            "application/xhtml+xml",
        ):
            raise ValueError(f"Expected media from ComfyUI /view, received {mime}")
        return response.content


@dataclass(frozen=True)
class Result:
    outputs: dict[str, Document]
    files: list[MediaFile]
    invalid_image_refs: bool


class ExecutionError(RuntimeError):
    """ComfyUI recorded an unsuccessful execution."""

    def __init__(self, prompt_id: str, messages: list[JsonValue]):
        super().__init__(f"ComfyUI prompt {prompt_id} failed")
        self.messages = messages


@dataclass(frozen=True)
class Submission:
    _http: httpx.Client
    prompt_id: str
    node_errors: Document

    def result(self) -> Result | None:
        """Check once. Missing history (including a pending prompt) returns None."""
        response = self._http.get(f"history/{self.prompt_id}").raise_for_status()
        history = _history.validate_json(response.content)
        if not history:
            return None
        entry = history[self.prompt_id]
        if entry.status.status_str != "success" or not entry.status.completed:
            raise ExecutionError(self.prompt_id, entry.status.messages)

        files: list[MediaFile] = []
        invalid_image_refs = False
        for node_id, output in entry.outputs.items():
            images = output.get("images")
            if isinstance(images, list):
                for item in images:
                    try:
                        ref = FileRef.model_validate(item)
                    except ValidationError:
                        # Custom node data remains available in outputs.
                        if isinstance(item, dict) and item.get("type") in (
                            "output",
                            "temp",
                        ):
                            invalid_image_refs = True
                        continue
                    files.append(MediaFile(node_id, ref, self._http))
        return Result(entry.outputs, files, invalid_image_refs)


class InvalidWorkflowName(ValueError):
    pass


def _workflow_path(path: str) -> bool:
    return (
        path.lower().endswith(".json")
        and "\\" not in path
        and "\0" not in path
        and all(part not in ("", ".", "..") for part in path.split("/"))
    )


@dataclass(frozen=True)
class ComfyUI:
    _http: httpx.Client

    def model_names(self, folder: str) -> list[str]:
        if not re.fullmatch(MODEL_FOLDER, folder):
            raise ValueError("Expected a ComfyUI model folder")
        response = self._http.get(f"models/{folder}").raise_for_status()
        # Keep escaped surrogates until individual filenames can be validated.
        return _paths.validate_python(response.json(), strict=True)

    def keepalive(self) -> None:
        self._http.get("prompt", timeout=5).raise_for_status()

    def workflows(self) -> list[str]:
        response = self._http.get(
            "userdata", params={"dir": "workflows", "recurse": "true"}
        )
        if response.status_code == 404 and response.text == "Directory not found":
            return []
        paths = _paths.validate_json(response.raise_for_status().content)
        return sorted(path for path in paths if _workflow_path(path))

    def workflow(self, path: str) -> Document:
        """Read a saved graph as-is, relative to the workflows directory."""
        if not _workflow_path(path):
            raise ValueError(f"Invalid workflow path: {path!r}")
        # ComfyUI unquotes the route parameter again after aiohttp decodes it.
        file = quote("workflows/" + path.replace("%", "%25"), safe="")
        response = self._http.get(f"userdata/{file}").raise_for_status()
        return _document.validate_json(response.content)

    def create_workflow(self, name: str, graph: Document) -> str:
        """Create a top-level workflow using ComfyUI's no-overwrite option."""
        if (
            not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9 _-]{0,79}", name)
            or name.endswith(" ")
            or re.fullmatch(r"CON|PRN|AUX|NUL|(?:COM|LPT)[0-9]", name, re.I)
        ):
            raise InvalidWorkflowName
        path = f"workflows/{name}.json"
        response = self._http.post(
            "userdata/" + quote(path, safe=""),
            params={"overwrite": "false"},
            content=json.dumps(graph, allow_nan=False).encode(),
            headers={"Content-Type": "application/json"},
        )
        if response.status_code == 409:
            raise FileExistsError
        if response.raise_for_status().json() not in (path, path.replace("/", "\\")):
            raise ValueError("Unexpected workflow path")
        return name + ".json"

    def object_info(self) -> Document:
        response = self._http.get("object_info").raise_for_status()
        return _document.validate_json(response.content)

    def upload_image(self, name: str, data: bytes) -> None:
        response = self._http.post(
            "upload/image", files={"image": (name, data, "application/octet-stream")}
        ).raise_for_status()
        ref = _document.validate_json(response.content)
        if (
            ref.get("name") != name
            or ref.get("subfolder") != ""
            or ref.get("type") != "input"
        ):
            raise ValueError("Unexpected ComfyUI upload destination")

    def submit(self, prompt: Document) -> Submission:
        """Queue an API-format prompt once. Never retry an ambiguous submission."""
        response = self._http.post("prompt", json={"prompt": prompt}).raise_for_status()
        accepted = _Accepted.model_validate_json(response.content)
        return Submission(self._http, accepted.prompt_id, accepted.node_errors)


DEFAULT_URL = "http://127.0.0.1:8188"


@contextmanager
def connect(
    url: str = DEFAULT_URL,
    *,
    user: str | None = None,
    timeout: float = 30,
    trust_env: bool = False,
) -> Generator[ComfyUI, None, None]:
    """Keep the connection pool open while using the client and its submissions."""
    invalid = "Expected an HTTP(S) ComfyUI base URL with a valid port and without credentials, query or fragment"
    try:
        base = httpx.URL(url)
    except httpx.InvalidURL:
        raise ValueError(invalid) from None
    if (
        base.scheme not in ("http", "https")
        or not base.host
        or (base.port is not None and not 1 <= base.port <= 65535)
        or base.userinfo
        or "?" in url
        or "#" in url
    ):
        raise ValueError(invalid)
    headers = {"Comfy-User": user} if user is not None else {}
    with httpx.Client(
        base_url=base, headers=headers, timeout=timeout, trust_env=trust_env
    ) as http:
        yield ComfyUI(http)
