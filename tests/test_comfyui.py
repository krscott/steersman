import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from urllib.parse import urlencode

import httpx
import pytest
from pydantic import ValidationError

from steersman.comfyui import ComfyUI, Document, ExecutionError, connect

type Exchange = tuple[str, int, bytes]
PROMPT: Document = {"1": {"class_type": "Example", "inputs": {}}}
ACCEPTED = b'{"prompt_id":"mine","node_errors":{"2":{"errors":["invalid"]}}}'


@pytest.fixture
def server() -> Iterator[tuple[ComfyUI, list[Exchange]]]:
    script: list[Exchange] = []
    requests: list[tuple[str, str | None, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            requests.append(
                (f"{self.command} {self.path}", self.headers.get("Comfy-User"), body)
            )
            _, status, data = script[len(requests) - 1]
            self.send_response(status)
            if data.startswith(b"<html>"):
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = respond

    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        thread = Thread(target=http.serve_forever, args=(0.01,))
        thread.start()
        try:
            with connect(
                f"http://127.0.0.1:{http.server_port}/comfy", user="artist"
            ) as client:
                yield client, script
        finally:
            http.shutdown()
            thread.join()
    assert len(script) == len(requests)
    for (request, user, body), (expected, _, _) in zip(requests, script):
        assert request == expected
        assert user == "artist"
        if request.startswith("POST"):
            assert json.loads(body) == {"prompt": PROMPT}


def test_workflows(server: tuple[ComfyUI, list[Exchange]]) -> None:
    client, script = server
    listing = "GET /comfy/userdata?dir=workflows&recurse=true"
    script.extend(
        [
            (listing, 404, b"Directory not found"),
            (listing, 200, b'["notes.txt","../hidden.json","a/b #?%41.json","A.JSON"]'),
            (
                "GET /comfy/userdata/workflows%2Fa%2Fb%20%23%3F%252541.json",
                200,
                b'{"nodes":[]}',
            ),
            (listing, 404, b"unknown endpoint"),
        ]
    )
    assert client.workflows() == []
    assert client.workflows() == ["A.JSON", "a/b #?%41.json"]
    assert client.workflow("a/b #?%41.json") == {"nodes": []}
    with pytest.raises(httpx.HTTPStatusError):
        client.workflows()
    for path in ("../settings.json", "/a.json", "a\\b.json", "a.txt"):
        with pytest.raises(ValueError):
            client.workflow(path)


def test_results(server: tuple[ComfyUI, list[Exchange]]) -> None:
    client, script = server
    refs = [
        dict(filename="a & b.png", subfolder="one/two", type=kind)
        for kind in ("output", "temp")
    ]
    root = {"filename": "run-14:30_00001_.png", "type": "output"}
    ambiguous = [
        {"filename": name, "type": "output"}
        for name in (
            "batch/saved.png",
            r"batch\saved.png",
            "C:saved.png",
            "blake3:abc",
            "saved.png [temp]",
        )
    ]
    outputs = {
        "4": {"images": [*refs, "custom", *ambiguous, root]},
        "5": {"text": ["ok"]},
    }
    entry: dict[str, object] = {
        "status": {"status_str": "success", "completed": True, "messages": []},
        "outputs": outputs,
    }
    script.extend(
        [
            ("POST /comfy/prompt", 200, ACCEPTED),
            ("GET /comfy/history/mine", 200, b"{}"),
            ("GET /comfy/history/mine", 200, json.dumps({"mine": entry}).encode()),
            ("GET /comfy/view?" + urlencode(refs[1]), 404, b"expired"),
            ("GET /comfy/view?" + urlencode(refs[0]), 200, b"<html>login</html>"),
            ("GET /comfy/view?" + urlencode(refs[0]), 200, b"\x89PNG"),
            (
                "GET /comfy/view?filename=run-14%3A30_00001_.png&subfolder=&type=output",
                200,
                b"root",
            ),
        ]
    )
    job = client.submit(PROMPT)
    assert job.node_errors == {"2": {"errors": ["invalid"]}}
    assert job.prompt_id == "mine"
    assert job.result() is None
    result = job.result()
    assert result and result.outputs == outputs
    original, preview, saved = result.files
    assert original.node_id == preview.node_id == "4"
    with pytest.raises(httpx.HTTPStatusError):
        preview.download()
    with pytest.raises(ValueError, match="text/html"):
        original.download()
    assert original.download() == b"\x89PNG"
    assert saved.download() == b"root"


def test_errors(server: tuple[ComfyUI, list[Exchange]]) -> None:
    client, script = server
    script.extend(
        [
            ("POST /comfy/prompt", 400, b"invalid prompt"),
            ("POST /comfy/prompt", 200, b"{}"),
            ("POST /comfy/prompt", 200, ACCEPTED),
            (
                "GET /comfy/history/mine",
                200,
                b'{"mine":{"status":{"status_str":"error","completed":false,"messages":["interrupted"]},"outputs":{}}}',
            ),
        ]
    )
    with pytest.raises(httpx.HTTPStatusError) as error:
        client.submit(PROMPT)
    assert error.value.response.text == "invalid prompt"
    with pytest.raises(ValidationError):
        client.submit(PROMPT)
    with pytest.raises(ExecutionError, match="mine failed") as failure:
        client.submit(PROMPT).result()
    assert failure.value.messages == ["interrupted"]
    assert "interrupted" not in str(failure.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:password@example.org",
        "https://user:password#@example.org",
        "http://example.org:0",
        "https://example.org:65536",
        "file:///tmp",
        "http://",
        "https://example.org/comfy?",
        "http://example.org/#fragment",
    ],
)
def test_invalid_base_url(url: str) -> None:
    with pytest.raises(ValueError, match="base URL"), connect(url):
        pytest.fail("accepted invalid base URL")


def test_validation_error_privacy(server: tuple[ComfyUI, list[Exchange]]) -> None:
    client, script = server
    script.extend(
        [
            ("GET /comfy/userdata/workflows%2Fa.json", 200, b'{"text":"private"'),
            ("POST /comfy/prompt", 200, b'{"node_errors":{"private":1}}'),
            ("POST /comfy/prompt", 200, ACCEPTED),
            (
                "GET /comfy/history/mine",
                200,
                b'{"mine":{"status":{"messages":["private"]}}}',
            ),
        ]
    )
    with pytest.raises(ValidationError) as graph:
        client.workflow("a.json")
    with pytest.raises(ValidationError) as prompt:
        client.submit(PROMPT)
    with pytest.raises(ValidationError) as history:
        client.submit(PROMPT).result()
    for error in (graph, prompt, history):
        assert "private" not in str(error.value)
