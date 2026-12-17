import argparse
import os
from pathlib import Path

import uvicorn

from steersman.lib import STATIC, create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve a local Steersman project.")
    parser.add_argument(
        "directory", nargs="?", default=".", help="defaults to the current directory"
    )
    args = parser.parse_args()
    try:
        directory = Path(args.directory).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        parser.error(str(error))
    if not args.directory or not directory.is_dir():
        parser.error(f"expected a directory: {args.directory!r}")
    if not os.access(directory, os.R_OK | os.X_OK):
        parser.error(f"cannot access directory: {directory}")
    if not (STATIC / "index.html").is_file():
        parser.error("missing web assets. Run 'just frontend' in the source checkout.")
    uvicorn.run(create_app(directory), host="127.0.0.1", port=0, workers=1)


if __name__ == "__main__":
    main()
