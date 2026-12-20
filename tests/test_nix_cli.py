"""Run against the editable command or the installed Nix executable."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from threading import Timer
from urllib.error import HTTPError
from urllib.request import ProxyHandler, build_opener

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize(
    "name",
    [
        None,
        "my project",
        pytest.param(
            "bad\udcff",
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="Linux byte filenames"
            ),
        ),
    ],
)
def test_project(tmp_path: Path, name: str | None) -> None:
    executable = os.environ.get("STEERSMAN_NIX_EXECUTABLE")
    env = os.environ.copy()
    if executable:
        for module in ("fastapi", "sitecustomize"):
            (tmp_path / f"{module}.py").write_text(
                'raise RuntimeError("Imported caller module")'
            )
        env.update(PYTHONPATH=str(tmp_path), PYTHONHOME=str(tmp_path / "missing"))
    elif not (Path(__file__).parents[1] / "steersman/static/index.html").exists():
        pytest.skip("Run just frontend to build the editable command's web assets")

    project = tmp_path / name if name else tmp_path
    project.mkdir(exist_ok=True)
    secret = project / "private.txt"
    secret.write_text("private")
    before = set(project.iterdir())
    command = [executable or "steersman"]
    if name:
        command.append(project.name)
    client = build_opener(ProxyHandler({}))
    with subprocess.Popen(
        command, cwd=tmp_path, env=env, stderr=subprocess.PIPE, text=True
    ) as server:
        deadline = Timer(20, server.kill)
        deadline.start()
        try:
            assert server.stderr
            logs = ""
            for line in server.stderr:
                logs += line
                match = re.search(r"http://127\.0\.0\.1:\d+", line)
                if match:
                    url = match.group()
                    deadline.cancel()
                    break
            else:
                pytest.fail(logs)
            with client.open(url, timeout=5) as response:
                html = response.read().decode()
                assert "<title>Steersman</title>" in html
                script = re.search(r'src="(/assets/[^"]+\.js)"', html)
                assert script
            with client.open(url + script.group(1), timeout=5) as response:
                assert b"/api/project" in response.read()
            with client.open(url + "/api/project", timeout=5) as response:
                assert json.load(response) == {
                    "name": project.name.replace("\udcff", "�"),
                    "images": [],
                    "trash": [],
                }
            with pytest.raises(HTTPError) as error:
                client.open(url + "/private.txt", timeout=5)
            assert error.value.code == 404
        finally:
            deadline.cancel()
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                raise
    assert set(project.iterdir()) == before
    assert secret.read_text() == "private"
