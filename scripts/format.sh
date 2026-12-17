#!/usr/bin/env bash
set -euo pipefail
shopt -s failglob

usage() {
    cat <<'EOF'
Usage: format.sh [--check] [--] [FILE...]

Format FILEs, or all files tracked by Git when none are given.

Options:
  --check     Report unformatted files and exit 1 instead of formatting.
  -h, --help  Show this help.

Python files need black and isort. Nix and shell files are skipped when
nixfmt or shfmt is not installed.
EOF
}

fatal_usage() {
    if (($# > 0)); then
        printf '%s\n\n' "$*" >&2
    fi
    usage >&2
    exit 2
}

fatal() {
    printf '%s\n' "$*" >&2
    exit 1
}

check=
while (($# > 0)); do
    case "$1" in
    --check)
        check=1
        shift
        ;;
    -h | --help)
        usage
        exit 0
        ;;
    --)
        shift
        break
        ;;
    -*)
        fatal_usage "Unknown option: $1"
        ;;
    *)
        break
        ;;
    esac
done

declare -a files=()
declare -a python_files=()
declare -a nix_files=()
declare -a shell_files=()

if (($# == 0)); then
    # Tracked files that are deleted in the working tree are skipped below.
    mapfile -d '' -t files < <(git ls-files -z -- ':/')
else
    for file in "$@"; do
        [[ -f $file ]] || fatal "Not a file: $file"
    done
    files=("$@")
fi

for file in "${files[@]}"; do
    [[ -f $file ]] || continue

    case "$file" in
    *.py)
        python_files+=("$file")
        ;;
    *.nix)
        nix_files+=("$file")
        ;;
    *.sh | .githooks/* | */.githooks/*)
        shell_files+=("$file")
        ;;
    esac
done

status=0

if ((${#python_files[@]} > 0)); then
    python -c 'import black, isort' 2>/dev/null ||
        fatal "Python files need black and isort. Run this from 'nix develop' or a venv with the dev extra."
    if [[ -n $check ]]; then
        python -m isort --check-only -- "${python_files[@]}" || status=1
        python -m black --check -- "${python_files[@]}" || status=1
    else
        python -m isort -- "${python_files[@]}"
        python -m black -- "${python_files[@]}"
    fi
fi

if ((${#nix_files[@]} > 0)) && command -v nixfmt >/dev/null; then
    if [[ -n $check ]]; then
        nixfmt --check -- "${nix_files[@]}" || status=1
    else
        nixfmt -- "${nix_files[@]}"
    fi
fi

if ((${#shell_files[@]} > 0)) && command -v shfmt >/dev/null; then
    if [[ -n $check ]]; then
        shfmt -d -i 4 -- "${shell_files[@]}" || status=1
    else
        shfmt -w -i 4 -- "${shell_files[@]}"
    fi
fi

if ((status != 0)); then
    printf '%s\n' "Run 'just format' to fix formatting." >&2
fi
exit "$status"
