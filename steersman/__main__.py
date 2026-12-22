import argparse
import os
from pathlib import Path

import httpx
import uvicorn

from steersman.comfyui import DEFAULT_URL, connect
from steersman.gc import collect
from steersman.lib import STATIC, create_app
from steersman.model_files import download
from steersman.registry import ModelName
from steersman.upgrade import upgrade


def main() -> None:
    parser = argparse.ArgumentParser(
        allow_abbrev=False, description="Serve a local Steersman project."
    )
    parser.add_argument(
        "directory", nargs="?", help="defaults to the current directory"
    )
    parser.add_argument(
        "--comfy-url",
        default=DEFAULT_URL,
        help=f"Trusted ComfyUI server (default {DEFAULT_URL})",
    )
    parser.add_argument(
        "--port", type=int, help="Loopback port (default: choose a free port)"
    )
    parser.add_argument(
        "--external-origin",
        help="Accept only this HTTPS origin via a trusted proxy that preserves Host",
    )
    parser.add_argument("--models-dir", help="Authoritative ComfyUI models tree")
    parser.add_argument(
        "--download-model",
        nargs=4,
        metavar=("FOLDER", "NAME", "SHA256", "SOURCE"),
        help="Install one registered model into --models-dir and exit",
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="Plan offline conversion of legacy PNG companions",
    )
    parser.add_argument(
        "--gc",
        action="store_true",
        help="Plan collection of tracked Originals in an explicit directory",
    )
    parser.add_argument(
        "--older-than-days", type=int, help="Minimum Original age in days for --gc"
    )
    parser.add_argument(
        "--budget-bytes", type=int, help="Target tracked Original bytes for --gc"
    )
    parser.add_argument(
        "--apply", metavar="TOKEN", help="Apply a reviewed --gc or --upgrade dry run"
    )
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if (args.port is not None or args.external_origin is not None) and (
        args.gc or args.upgrade or args.download_model
    ):
        parser.error("--port and --external-origin are server options")
    filters = [n for n in (args.older_than_days, args.budget_bytes) if n is not None]
    if args.gc or args.upgrade:
        if args.upgrade and (
            not args.directory
            or args.gc
            or filters
            or args.download_model
            or args.models_dir is not None
        ):
            parser.error(
                "--upgrade requires an explicit directory without GC or model options"
            )
        if args.gc and (
            not args.directory or args.download_model or not filters or min(filters) < 0
        ):
            parser.error(
                "--gc requires an explicit directory and a nonnegative age or budget, without --download-model"
            )
        try:
            root = Path(args.directory).absolute()
            if root.resolve(strict=True) != root or not root.is_dir():
                parser.error("Use a real project directory without symlinks or ..")
            if args.upgrade:
                upgrade(root, args.apply)
                return
            collect(
                root,
                days=args.older_than_days,
                budget=args.budget_bytes,
                models=Path(args.models_dir).absolute() if args.models_dir else None,
                apply=args.apply,
            )
        except (ValueError, OSError, RuntimeError) as error:
            parser.error(str(error))
        return
    if args.apply is not None:
        parser.error("--apply requires --gc or --upgrade")
    if filters:
        parser.error("Collection options require --gc")
    if args.directory is None:
        args.directory = "."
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
                create_app(
                    directory,
                    client,
                    models_dir=models_dir,
                    external_origin=args.external_origin,
                ),
                headers=[("Content-Security-Policy", "frame-ancestors 'none'")],
                host="127.0.0.1",
                port=args.port or 0,
                proxy_headers=False,
                access_log=False,
                workers=1,
            )
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
