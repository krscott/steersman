import sys
from pathlib import Path

import pytest

from steersman.__main__ import main


@pytest.mark.parametrize("kind", ["missing", "file", "empty"])
def test_invalid_directory(
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / kind
    if kind == "file":
        path.touch()
    monkeypatch.setattr(
        sys, "argv", ["steersman", "" if kind == "empty" else str(path)]
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert repr("" if kind == "empty" else str(path)) in capsys.readouterr().err
    assert not (tmp_path / "missing").exists()


def test_empty_models_dir(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["steersman", "--models-dir", ""])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "--models-dir cannot be empty" in capsys.readouterr().err
