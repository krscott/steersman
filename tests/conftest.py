import json
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest

from steersman.comfyui import ComfyUI, Document, connect

type Exchange = tuple[str, int, bytes]


@pytest.fixture
def workflow_posts() -> list[bytes]:
    return []


@pytest.fixture
def server(
    expected_prompt: Document, workflow_posts: list[bytes]
) -> Iterator[tuple[ComfyUI, list[Exchange]]]:
    script: list[Exchange] = []
    requests: list[tuple[str, str | None, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self) -> None:
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if self.command == "POST" and self.path.startswith("/comfy/userdata/"):
                workflow_posts.append(body)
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
        if request.startswith("POST /comfy/userdata/"):
            graph = json.loads(body)
            assert "steersman_output" not in graph["extra"]
            assert "steersman_result" not in graph["extra"]
        elif request.startswith("POST"):
            assert json.loads(body) == {"prompt": expected_prompt}
