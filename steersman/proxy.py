"""HTTP boundary for a single HTTPS origin behind a trusted local proxy."""

import re
from urllib.parse import urlsplit

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Allow 100 MiB of source images after base64 encoding, plus JSON and form fields.
MAX_BODY = 144 * 1024 * 1024
TOO_LARGE = "Request too large. Reduce the total size of the selected images and try again. Nothing was submitted."


def https_origin(value: str) -> str:
    """Accept the canonical HTTPS origin a browser sends, including a nondefault port."""
    parts = urlsplit(value)
    host = parts.hostname or ""
    port = parts.port
    if (
        not all(
            re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        )
        or port == 0
        or value != f"https://{host}" + (f":{port}" if port not in (443, None) else "")
    ):
        raise ValueError(
            "Expected an HTTPS origin such as https://gallery.example:8448"
        )
    return value


class ExternalOrigin:
    def __init__(self, app: ASGIApp, origin: str):
        self.app = app
        self.origin = origin
        self.authority = origin.removeprefix("https://")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        if headers.getlist("host") != [self.authority]:
            await JSONResponse({"detail": "Invalid host"}, 400)(scope, receive, send)
            return
        if headers.getlist("origin") not in ([], [self.origin]):
            await JSONResponse({"detail": "Invalid origin"}, 403)(scope, receive, send)
            return

        length = headers.get("content-length")
        if length is not None and int(length) > MAX_BODY:
            await JSONResponse({"detail": TOO_LARGE}, 413)(scope, receive, send)
            return

        remaining = MAX_BODY

        async def bounded_receive() -> Message:
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, TOO_LARGE)
            return message

        # The proxy terminates TLS. Use the validated Host for same-origin checks
        # and absolute redirects, regardless of client-supplied forwarding headers.
        await self.app(dict(scope, scheme="https"), bounded_receive, send)
