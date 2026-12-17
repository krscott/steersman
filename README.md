# Steersman

Open an existing directory as a local [Project](GLOSSARY.md).

```sh
nix build
./result/bin/steersman ~/Pictures
```

Run `steersman [directory]` with no argument to use the current directory.
Open the printed `http://127.0.0.1:…` URL in your browser. The server chooses
a free port and runs until you press Ctrl+C. It is intended for one user on
a trusted machine. Other local users can reach the server.

The shell shows the directory name. It doesn't initialize, scan, modify or
serve the directory's contents.

## Development

Run `nix develop -c just run [directory]` from the checkout to install locked
frontend dependencies, check and build the Svelte shell, and start the server.
Use `just frontend` after UI edits and `just check` for frontend and Python checks.
Build the frontend before creating a wheel with pip.

Update dependencies
```
nix flake update
```

Start nix dev shell
```
nix develop
```

Enable the pre-commit hook after cloning:
```
just init
```

The hook checks that staged files are formatted and blocks the commit if they
are not. Run `just format`, then stage the changes. The hook needs black and
isort for Python files, so commit from the dev shell or activated venv, or use
`nix develop -c git commit ...`.

Nix supplies runtime and development dependencies. On first use, the shell
creates a separate `.venv` for the checkout and installs only the local project
in editable mode, without resolving or downloading Python packages.

Declare Python dependencies in `pyproject.toml` and the corresponding Nix
packages in `default.nix` (runtime) or `flake.nix` (development tools). Exit and
re-enter `nix develop` after changing Nix dependencies. To refresh package
metadata or script entry points in an existing virtual environment, run:

```sh
python -m pip install --no-deps --no-build-isolation -e .
```

Nix is optional. For manual setup, install Python 3.12 or newer and Just, plus Node.js 24 with npm, then:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'
just init
just check
```

The dev extra includes the Python pyright wrapper, which provides the `pyright`
command and may download Node and pyright on first use. `just format` and the
pre-commit hook skip Nix and shell files when nixfmt or shfmt is not installed.

## Python compatibility

Black's target controls the syntax it writes; it does not check compatibility.
Mypy and pyright target the minimum version to check standard-library use.
Pyright also checks syntax compatibility, including syntax mypy can miss.

`nix build` runs unit tests on nixpkgs' default Python, and `checks.python-minimum`
runs them on the minimum version. That catches runtime differences, such as eager
annotation evaluation, that type checking alone does not detect.

Runtime dependency floors match the minor versions tested by the locked nixpkgs.
Keep mypy unpinned in the dev extras to match Nix's version.

## Nix command isolation

The command built by `nix build` runs Python in [isolated mode (`-I`)](https://docs.python.org/3/using/cmdline.html#cmdoption-I).
It uses the packaged dependencies and ignores inherited `PYTHONPATH`,
`PYTHONHOME`, user site-packages, and the script directory for imports.

Development shells, editable installs, and library imports use the active Python
environment. For plugins deliberately loaded through `PYTHONPATH`, remove the
`postInstall` block that adds `-I` in `default.nix` and adapt
`tests/test_nix_cli.py` to the intended plugin behavior.

`nix flake check` tests the installed command with conflicting Python settings
through `checks.nix-cli`. To run those tests directly after `nix build`:

```sh
nix develop -c env STEERSMAN_NIX_EXECUTABLE="$PWD/result/bin/steersman" python -m pytest tests/test_nix_cli.py
```
