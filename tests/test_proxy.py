import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from steersman import proxy
from steersman.__main__ import main
from steersman.comfyui import DEFAULT_URL, connect
from steersman.lib import create_app

ORIGIN = "https://gallery.example:8448"


@pytest.mark.parametrize("port", ["0", "-1", "65536", "invalid"])
def test_invalid_port(port: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["steersman", "--port", port])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "http://example.org",
        "https://example.org/",
        "https://user@example.org",
        "https://example.org:0",
        "https://example.org:65536",
        "https://*.example.org",
        "https://example.org?query",
        "https://example.org#fragment",
        "https://example.org\n",
    ],
)
def test_invalid_origin(origin: str) -> None:
    with pytest.raises(ValueError):
        proxy.https_origin(origin)


@pytest.mark.parametrize("origin", [ORIGIN, "https://gallery.example"])
def test_proxy_origin(tmp_path: Path, origin: str) -> None:
    async def check() -> None:
        with connect(DEFAULT_URL) as client:
            app = create_app(tmp_path, client, external_origin=origin)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8189"
            ) as browser:
                path = "/api/project"
                browser.headers.update(
                    {
                        "X-Forwarded-Host": origin.removeprefix("https://"),
                        "X-Forwarded-Proto": "https",
                    }
                )
                assert (await browser.get(path)).status_code == 400
                browser.headers["Host"] = "gallery.example:8080"
                assert (await browser.get(path)).status_code == 400
                browser.headers["Host"] = origin.removeprefix("https://")
                assert (await browser.get(path)).status_code == 200
                url = "/api/undo/missing"
                assert (
                    await browser.post(url, headers={"Origin": origin})
                ).status_code == 403
                browser.headers["X-Steersman"] = "undo"
                assert (await browser.post(url)).status_code == 403
                for other in [
                    "null",
                    "https://gallery.example:8080",
                    "http://gallery.example",
                    "https://other.example",
                ]:
                    assert (
                        await browser.post(url, headers={"Origin": other})
                    ).status_code == 403
                assert (
                    await browser.post(url, headers={"Origin": origin})
                ).status_code == 404

    asyncio.run(check())


def test_external_body_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(proxy, "MAX_BODY", 10)

    async def chunks() -> AsyncIterator[bytes]:
        yield b'{"a":"'
        yield b'123"}'

    async def check() -> None:
        with connect(DEFAULT_URL) as client:
            app = create_app(tmp_path, client, external_origin=ORIGIN)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={
                    "Content-Type": "application/json",
                    "Origin": ORIGIN,
                    "X-Steersman": "generate",
                },
            ) as browser:
                bodies: list[bytes | AsyncIterator[bytes]] = [b'{"a":"123"}', chunks()]
                for body in bodies:
                    response = await browser.post("/api/generate", content=body)
                    assert response.status_code == 413
                    assert "Nothing was submitted" in response.json()["detail"]

    asyncio.run(check())


def test_local_mode_ignores_proxy_headers(tmp_path: Path) -> None:
    async def check() -> None:
        with connect(DEFAULT_URL) as client:
            app = create_app(tmp_path, client)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={"X-Forwarded-Host": "127.0.0.1", "X-Forwarded-Proto": "http"},
            ) as browser:
                assert (await browser.get("/api/project")).status_code == 400

    asyncio.run(check())
