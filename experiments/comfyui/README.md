# Editable ComfyUI workflow to API prompt

[ComfyUI 0.49.0](https://github.com/Comfy-Org/ComfyUI/blob/d54bc8caa78b93b53f1c04a6e807331fa6d2922d/requirements.txt)
pins frontend 1.62.3. Its [exporter](https://github.com/Comfy-Org/ComfyUI_frontend/blob/v1.62.3/src/utils/executionUtil.ts#L59)
takes a live LiteGraph graph. Loading the saved workflow with
`app.loadGraphData` builds widgets from node definitions. Then
`(await app.graphToPrompt()).output` supplies the API prompt.

This experiment runs the released frontend in headless Chromium. Playwright
serves local assets and stub responses in memory. The hand-authored
`object_info.json` models only the three built-in nodes in `workflow.json`.
The tests check each class, named input and link independently of the export.
The resize node mixes a linked image with positional widget values. In bypass
mode it disappears and the preview receives the original image directly.

## Reproduce

From this directory with Node 24, npm, Python 3, curl, sha256sum and Chromium
(tested with 159.0.8154.58). Only setup needs downloads.

```sh
sh setup.sh
CHROMIUM=$(command -v chromium) npm test
```

Inspect `node_modules/.comfyui/{scaled,bypass}.json` for the raw prompts.
To check backend acceptance separately, use a Python environment with the
linked ComfyUI checkout's dependencies and set `COMFYUI` to its root.
This calls [validate_prompt](https://github.com/Comfy-Org/ComfyUI/blob/d54bc8caa78b93b53f1c04a6e807331fa6d2922d/execution.py)
without starting a server, queueing or executing either graph.

```sh
(
prompts=$PWD/node_modules/.comfyui
cd "${COMFYUI:?Set COMFYUI to the ComfyUI checkout}" || exit 1
python3 - "$prompts" <<'PY'
import asyncio, json, sys
from pathlib import Path
from comfy.cli_args import args
args.cpu = True
import nodes, execution

for name in ("scaled", "bypass"):
    prompt = json.loads((Path(sys.argv[1]) / f"{name}.json").read_text())
    result = asyncio.run(execution.validate_prompt(name, prompt, None))
    print(name, result)
    if not result[0] or set(result[2]) != {"9"} or result[3]:
        raise SystemExit(1)
PY
)
```

## Integration recommendation

Keep the editable workflow and export through a matching ComfyUI frontend
with the target installation's node definitions and trusted extensions.
Validate the resulting prompt before submission. Positional values alone
cannot describe custom widget serialization or virtual node behavior.
Missing extensions, subgraphs and other frontend versions remain untested.
The browser harness exercises internal frontend APIs and belongs in compatibility
tests. It adds no browser dependency to Steersman.
