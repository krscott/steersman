"""Extract only the offline workflow conversion modules from the upstream wheel."""

import sys
from pathlib import Path
from zipfile import ZipFile

with ZipFile(sys.argv[1]) as wheel:
    for module in ("workflow_to_api", "http", "cql/engine", "cql/promoted", "cql/_net"):
        path = Path(wheel.extract(f"comfy_cli/{module}.py"))
        (path.parent / "__init__.py").touch()
    Path("LICENSE").write_bytes(
        wheel.read("comfy_cli-1.32.0.dist-info/licenses/LICENSE")
    )
