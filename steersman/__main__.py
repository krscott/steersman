import argparse
import os
from pathlib import Path

import httpx
import uvicorn

from steersman.comfyui import DEFAULT_URL, connect
from steersman.lib import STATIC, create_app
from steersman.model_files import download
from steersman.registry import ModelName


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
    parser.add_argument("--models-dir", help="Authoritative ComfyUI models tree")
    parser.add_argument(
        "--download-model",
        nargs=4,
        metavar=("FOLDER", "NAME", "SHA256", "SOURCE"),
        help="Install one registered model into --models-dir and exit",
    )
    args = parser.parse_args()
    if args.models_dir == "":
        parser.error("--models-dir cannot be empty")
    models_dir = Path(args.models_dir) if args.models_dir is not None else None
    if args.download_model:
        if models_dir is None:
            parser.error("--download-model requires --models-dir")
        folder, name, digest, source = args.download_model
        try:
            download(models_dir, ModelName(folder=folder, name=name), digest, source)
        except httpx.HTTPError:
            parser.error(
                "Download failed. Check connectivity and public source access."
            )
        except OSError as error:
            parser.error(
                f"Check model directories, free space and registry permissions ({error.strerror})"
            )
        except ValueError as error:
            parser.error(str(error))
        print(f"Installed {folder}/{name} with SHA-256 {digest}")
        return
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
                create_app(directory, client, models_dir=models_dir),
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
