import argparse
import os
from pathlib import Path

import uvicorn

from steersman.comfyui import DEFAULT_URL, connect
from steersman.lib import STATIC, create_app


def main() -> None:
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description="Serve a local Steersman project."
    )
    parser.add_argument(
        "directory", nargs="?", default=".", help="defaults to the current directory"
    )
    parser.add_argument(
        "--comfy-url",
        default=DEFAULT_URL,
        help=f"Trusted ComfyUI server (default {DEFAULT_URL})",
    )
    args = parser.parse_args()
    try:
        directory = Path(args.directory).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    if not args.directory or not directory.is_dir():
        parser.error(f"expected a directory: {args.directory!r}")
    if not os.access(directory, os.R_OK | os.X_OK):
        parser.error(f"cannot access directory: {directory}")
    if not (STATIC / "index.html").is_file():
        parser.error("missing web assets. Run 'just frontend' in the source checkout.")
    try:
        with connect(args.comfy_url) as client:
            uvicorn.run(
                create_app(directory, client),
                headers=[("Content-Security-Policy", "frame-ancestors 'none'")],
                host="127.0.0.1",
                port=0,
                access_log=False,
                workers=1,
            )
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
