set positional-arguments

default:
    just --list

run *args:
    steersman "$@"

test *args:
    python -m pytest "$@"

lint:
    python -m mypy .
    pyright

check: lint test

# Format files, or all tracked files when none are given.
[no-cd]
format *files:
    {{ quote(justfile_directory() / "scripts" / "format.sh") }} "$@"

# Prepare this checkout after cloning.
init: install-hooks

install-hooks:
    git config core.hooksPath .githooks
