# Steersman

Open an existing directory as a local [Project](GLOSSARY.md).

```sh
nix build
./result/bin/steersman ~/Pictures
```

Run `steersman [directory]` with no argument to use the current directory.
Open the printed `http://127.0.0.1:…` URL in your browser. The server chooses
a free port unless you specify `--port 8189`. Ctrl+C waits for active requests, including generation, to finish. It is intended for one user on
a trusted machine. Other local users can reach the server.

Steersman scans the project at startup. Restart to pick up external changes. The gallery
shows tracked PNG, JPEG, GIF and WebP images, UTF-8 text and their generation details
even when ComfyUI is offline. Tap, double-click or press Enter to open a
tile. The whole image fits the screen, or the browser window if fullscreen
is unavailable. Use Left and Right to browse. Press Escape or click or tap
anywhere to return to the gallery. The last image you viewed is selected,
focused and scrolled into view. If an original is missing, the viewer uses the
last saved preview when available. See [Project discovery](#project-discovery)
for preview storage and trust assumptions. Anyone with server access can read
the listed images, previews and metadata and edit tags and favorites.

Search matches part of a filename, batch, seed, model, tag or resolved input
regardless of case. Combine it with an exact tag and **Favorites**. The viewer
browses the results as they were when opened.

Select one visible image to inspect **Details** on the right (at the bottom
on smaller screens). Press I on a focused tile to select it and jump to
Details. Use **Details** to collapse or expand the panel. It follows
the viewer selection when you return. From here, copy inputs to the Generator
or review Replay options for a missing original. Toggle **Favorite**, enter a
tag and press Enter, or click a tag to remove it. Each edit saves immediately
to that image’s companion, even without an original or a ComfyUI connection.
Avoid concurrent external edits or directory changes while saving. If another
tab saved first, reload. Restart to rescan after external edits.

Select one image from a multi-image batch to see a mint line and the original
position on each visible member. **Show batch** in Details shows all remaining
members regardless of filters. **Back to gallery** restores your filters and
clears the selection if any selected images would be hidden.

### Delete and Undo

Click a tile to select just that image. Ctrl-click or Cmd-click toggles it.
Shift-click selects a range in the filtered gallery. Space toggles a
focused tile and Shift+Space selects a range.

On touchscreens, hold a tile to start selecting with that image, or choose
**Select**. In this mode, taps and clicks toggle images. Choose **Open** to
view a single selection or **Cancel selection** to clear the selection and exit.

Click **Delete** or press the Delete key. Gallery deletion includes
selected images hidden by filters. Check the hidden count first. In the viewer,
Delete moves only the current image. Anyone with server access can move
outputs to **Trash**, including favorites and missing originals.

Only a risk to another output’s Replay prompts for confirmation. Warnings follow
recorded source paths through this project, including selected outputs and
those already in this server’s Trash. Undo restores one output at a time,
so restore its sources too. Matching is case-sensitive. Other projects and differently
capitalized references may be missed. Unselected dependents stay in place.

**Undo in Trash before stopping the server.** Closing or reloading a tab keeps
Trash. Graceful shutdown (including Ctrl+C) permanently removes this session’s
trashed originals, recognized previews and companion history. Unlike garbage
collection, this removes the records needed for Replay. Undo refuses to
overwrite files. Resolve conflicts and retry before shutdown.

Keep the project idle during moves. Trash requires hard links on the same
filesystem. A failed move can leave files in either or both locations.
After an interruption, inspect the reserved `.steersman-trash` directory
before running GC. Each output’s folder mirrors its project paths. Recover
files manually to their corresponding locations without overwriting existing
files. Later servers ignore old folders and never empty them. After Undo,
reopen the project before GC to refresh preview timestamps.

## Home Manager

On Linux, import the flake module to run a dedicated project as a systemd
user service. It creates the project directory and installs the regular CLI
for other projects.

```nix
{ config, inputs, ... }:
{
  imports = [ inputs.steersman.homeManagerModules.default ];
  services.steersman = {
    enable = true;
    projectDirectory = "${config.home.homeDirectory}/Pictures/Steersman";
    port = 8189;
    # Optional, for a local ComfyUI models tree:
    # modelsDirectory = "${config.home.homeDirectory}/models";
  };
}
```

Open `http://127.0.0.1:8189`. For remote access, set `externalOrigin`
(CLI `--external-origin`) to an exact HTTPS origin such as
`https://gallery.example:8448`, without a trailing slash. The server still
binds to loopback but now accepts only that external Host, including its
nondefault port. Use a trusted reverse proxy that terminates HTTPS, preserves
Host and Origin, and restricts access. Forwarded headers are ignored.
**Everyone with access can generate and delete outputs.** The origin check
does not authenticate users. External requests can contain up to 144 MiB,
including the base64 encoding of uploaded images.

Home Manager leaves the running service on its current version. Wait for
jobs to finish and restore any items you want from Trash before stopping or
restarting the service or rebooting. Graceful shutdown permanently empties this session’s Trash.
Run `systemctl --user restart steersman` to load updates or rescan external
edits. Check `journalctl --user -u steersman -b` for startup errors.

## Generator

Generator lists workflows from `http://127.0.0.1:8188`. For a trusted
remote server, run `steersman --comfy-url https://example.org/comfy [directory]`.
Anyone with local server access can run workflows and write results to the
project. Use only trusted servers and workflows.

Choose a saved workflow. [Form](#workflow-forms) fields start with saved
values. Without a form, Generate runs the saved settings. Refresh reloads
the list and discards edits.

Seed fields have a **Random** checkbox. When checked, each Generate picks a
seed below 2³¹ and shows it in the field. Uncheck it to reuse or enter a seed.
Random starts on for saved workflows and off after **Copy to Generator**.
Map seed fields to inputs that accept that range.

A form [preset](#workflow-forms) shows one dropdown in place of its fields,
such as a Size that sets Width and Height together. Values that match no
option, for example after **Copy to Generator**, appear as the current option.

Select a trusted gallery image and choose **Copy to Generator** to replace the
current form with its companion’s workflow and resolved settings. This needs
ComfyUI’s node definitions, even when the original or saved workflow is gone.
Copy submits nothing. **Generate** creates a new batch and leaves the source
and ComfyUI workflows alone. Copy checks that the current node definitions
reproduce the recorded inputs. Steersman rejects edits to a copy if it cannot
reopen the result with the same settings or detects changes to unrelated inputs.

Copy selects the first saved workflow in path order with the same executable
nodes, connections, fixed inputs and form mappings. Layout and editable defaults
can differ. If a selector changes inputs outside the form, Copy treats those
differences as a separate workflow. Generate uses the companion and your edits.
Refresh clears cached comparisons and picks up external changes.

If no match is available, enter a new name and choose **Save to ComfyUI**.
This selects the new workflow without resetting the form. It sends the
editable workflow with current edits, form and extensions to the configured
server, excluding Steersman’s output and result records. Review the workflow
for sensitive content first. Steersman requests `overwrite=false`. Avoid
simultaneous saves to the same name from other clients because ComfyUI checks
for conflicts before writing.

Generate runs one batch at a time. You can browse the gallery while waiting.
Pending tiles at the front of the gallery estimate the batch from a single
`batch_size` input, including edits. Unknown sizes and counts above 32 use
one tile. Completed images appear if they match the active filters. Closing the page does not cancel a
submission. If the connection drops or saving fails, check ComfyUI history
and reload the page for saved results before submitting again. Restart to discover partial batches.

### Use a gallery item as input

In **Details**, choose **Use as input**, then a saved workflow and field.
Images fit media fields and text fits text fields. Adjust the other controls
and choose **Generate** when ready. Editing linked text makes it independent.
Project inputs stay in place. Their relative paths and SHA-256 hashes go in
the new companion. Follow **Inputs** and **Used by** to move between records,
including missing originals. Replay a missing original before using it.

For image descriptions, put `qwen3vl_4b_int8_convrot.safetensors` in ComfyUI’s
`models/text_encoders`, open and save [Describe image](examples/Describe%20image.json)
in ComfyUI and refresh workflows. The example uses the built-in CLIPLoader
in `stable_diffusion` mode. Edit **Instruction** to change the default
“Describe the image in detail.” Steersman does not install models.

When a workflow returns no images, each directly previewed `TextGenerate`
result becomes a UTF-8 `.txt` original with its own companion. Other
`PreviewAny` values are ignored. Use **All**, **Images** or **Text** to
filter the gallery. Open a text tile to read the full result. Garbage
collection retains text originals and outputs that depend on text.

### Source images

Expose a LoadImage node with a form field such as
`{"key":"photo","kind":"media","node_id":2,"input":"image"}`.
Set LoadImage and LoadImageMask filenames explicitly or supply them through active links.
Uploads can change the first available filename. Choose a PNG, JPEG, GIF
or WebP for each media field. **Generate** sends the
whole file (including metadata) to ComfyUI under a SHA-256 based name.
Uploads may remain on the server even if generation fails. Browsers hide
local paths, so Steersman keeps one copy per distinct image in the batch.
**Copy to Generator** requires a fresh selection. Steersman warns when a
local file differs from the companion. **Use as input** explicitly replaces
that source with the selected gallery item. Save to ComfyUI keeps the recorded
remote name even when a local image is selected.

Python callers can pass `sources={"photo": Path("input.png")}` to
`generate` to reference a file in place. Each companion records the path
relative to its directory (absolute across drives) and SHA-256 by field key
in `extra.steersman_output.sources`. Replay resolves relative paths from each companion.

## Upgrade legacy PNG companions

Stop the server and other writers. In a trusted project, preview the recursive
conversion offline, then repeat with the token from that dry run.

```sh
steersman ./project --upgrade
steersman ./project --upgrade --apply TOKEN
```

This converts supported schema-1 `extra.generation` workflows to native
companions, even for partial batches. The editable FLUX text is the frozen
caption. The original request and submitted graph remain in the backup.
Existing PNGs are validated and hashed, never rewritten. Missing originals
have no checksum. No model pins are inferred.

Each replacement leaves a byte-for-byte `name.json.bak` beside `name.json`.
The filesystem must support hard links. Keep backups private. An existing
backup blocks conversion. After interruption,
check the reported file and compare any backup with the unconverted JSON
before moving the backup aside and repeating the dry run. Completed upgrades
are skipped. To undo one, stop the server, move its native JSON aside and
restore the verified backup to the original JSON name.

## Generated captions

For new generations using an active `TextGenerate`, connect output 0 directly to
one `PreviewAny` source as well as the text consumer. Steersman checks the
wiring before submission. Each preview must return one nonblank string in
its history `text` list. Missing or ambiguous text stops the whole batch
before download. Check ComfyUI history for the completed images.

Each companion retains the editable workflow and form values.
`extra.steersman_output.text_capture` stores the submitted API graph
(`submitted_prompt`) and exact strings by generator ID (`generated_text`).
Copy to Generator and Save to ComfyUI use the submitted settings.
Generating a new batch runs the text generator again. Replay uses `prompt`, where the exact text replaces the
links and the generator and its preview are removed. Model pins cover the
remaining execution. Replay still requires all recorded source media,
including caption inputs. Disconnected loaders can prevent garbage
collection. Older records without a text capture replay as recorded.

## Replay

Select a missing image and choose **Replay to restore original**. Only replay
trusted projects. ComfyUI executes the companion’s saved API prompt, including
custom nodes, even if the saved workflow is gone. Make sure the referenced
models, nodes and input files are available. Replay never installs workflows
or dependencies. It shares the Generator queue and runs the whole batch,
saving only the selected image and missing source originals at their recorded
project paths. The project filesystem
must support hard links for atomic restoration without overwriting files.

Review the listed paths before approving uploads. ComfyUI receives the whole
image, including metadata. Replay follows missing originals through project
companions and stops on cycles. For other missing files, restore them manually.
Source paths must lead to regular images or text files without symlinks. If an input’s SHA-256
differs, including after regeneration, approve the changed file or cancel.
Completed restores remain available if you cancel or a later step fails.

Results can differ even with the same seed. Replay checks the batch size
and image format. New companions also store the output node, zero-based
position within that node and original file SHA-256 in `extra.steersman_result`.
Replay rejects a changed position and reports differing bytes in the current
session. Older companions rely on batch order alone. Changes to unpinned models
or untracked ComfyUI inputs under the same names cannot be detected directly.

## Garbage collection

Stop the server and keep the trusted project and models idle during collection.
Review a dry run with an explicit project directory and at least one limit.

```sh
steersman ./project --gc --older-than-days 30 --budget-bytes 5000000000 --models-dir ./models
```

Age uses the Original’s modification time in 24-hour days. A budget targets
the combined size of tracked regular Originals, including protected files.
GC selects the oldest eligible files first until the target is met or reports
a shortfall. Omit the budget to select every eligible file of the specified age.
Future timestamps are always excluded.

Review the paths and exclusions. To permanently remove the selected Originals,
repeat the command with the printed `--apply TOKEN`. A changed selection or
file revision requires a new dry run. Removal proceeds file by file and can
stop partway through. Keep backups. Replay can produce different results.

GC leaves companions, previews, favorites and sources recorded in this project
in place. It cannot detect references from other projects. GC requires
consistent batch companions, a matching result, a current preview, intact project-local
source images and verified model pins for recorded models. Supply the local
model tree with `--models-dir` for those checks. Unsupported or disconnected
model loaders can prevent collection. GC also skips unknown node types with
“load” in their name and text containing `embedding:`. Other custom model and
file references may go undetected. Invalid or symlinked JSON can hide source
references, so GC stops if it encounters either. Open the project in the
gallery first to refresh previews. GC runs offline and cannot verify custom
node behavior, server availability or inputs absent from the record.

## ComfyUI client

Use `steersman.comfyui.connect()` with a running ComfyUI server. It defaults to
`http://127.0.0.1:8188`. Pass a trusted HTTP(S) base URL for a remote server
without embedded credentials. Pass `user=` with a ComfyUI user ID for multi-user
storage. Environment proxies and certificate settings are disabled by default
to keep local prompts off proxies. Set `trust_env=True` to use them.

```python
from steersman.comfyui import connect

with connect("https://example.org/comfy") as client:
    paths = client.workflows()
    if paths:
        graph = client.workflow(paths[0])
```

Saved graphs stay in ComfyUI. Supply an executable API-format prompt separately
to `job = client.submit(prompt)` inside the same context. Check `job.node_errors`
for rejected nodes. Each `job.result()` checks only that prompt and returns
node outputs and media references. Each item in `result.files` corresponds to
an entry in ComfyUI’s `images` field, which can include videos. Call its
`download()` method to fetch its bytes before leaving the context.
A text, JSON or XHTML response raises `ValueError`.
Custom entries without a standard file reference remain in `result.outputs`.
Limit polling time because `None` can mean the prompt is pending or its history
was lost after eviction or a restart. Execution failures raise
`ExecutionError`. HTTP errors propagate through HTTPX. A timed-out submission
may already be queued.

## Model registry

The Python backend shares one registry across projects on a trusted Linux
machine. Use it explicitly from the development shell.

```python
from pathlib import Path
from steersman.comfyui import connect
from steersman.registry import ModelName, discover, identify, models, register

with connect() as client:
    print(discover(client, "loras"))  # one ComfyUI folder, names only

name = ModelName(folder="loras", name="example.safetensors")
model = identify(name, Path("example.safetensors"))  # selected local file
print([entry for entry in models() if name in entry.names])
```

Use `register(name, sha256=digest, source=url)` with a known lowercase
SHA-256 even if the file is gone. Omit unknown sources. Supply only public
acquisition URLs such as `https://civitai.com/api/download/models/123`
or a Hugging Face `owner/repo/resolve/<40-hex-commit>/file` URL with
simple path components. Credentials, query strings and fragments are rejected.
Sources are caller assertions. A version link can serve multiple variants.
Only the digest identifies the bytes. Names can map to multiple digests.

`$XDG_DATA_HOME/steersman/models.json` (default
`~/.local/share/steersman/models.json`) retains names, sources and file
revision metadata across removals. Keep it private. Local paths are omitted.
Identification streams the file on first use and reuses the hash for matching
device, inode, size and nanosecond modification and change times. This assumes
reliable local filesystem timestamps. Identify only finished, stable files.
Writes through an open memory map can leave timestamps unchanged and cause
stale cache hits. After such edits, update the file's modification time before
identifying it again.

Discovery can ask ComfyUI to enumerate
a folder. Discovery skips malformed relative names and preserves native spelling.
Concurrent identification uses empty lock files in the adjacent `locks` directory.
The registry performs no startup scans or hashing.

### Checking and restoring models

Before generation or Replay, Steersman checks literal filenames upstream of output nodes against
ComfyUI's `/models/{folder}` for standard checkpoint, LoRA, ControlNet, UNET,
CLIP (including Dual and Vision), style and GLIGEN loaders. This also covers
`VAELoader.vae_name` files in `vae`. ComfyUI validates other nodes, linked inputs,
`pixel_space` and approximate VAEs from `vae_approx`. A remote listing establishes
names only.

Use `steersman --models-dir /mnt/comfy/models [directory]` or pass
`models_dir=Path(...)` to Python's `generate` to record SHA-256 identities
in new companions. Replay checks each step’s pins before uploading its sources
or queueing its prompt. It stops if the mapping is absent or the bytes differ.
Replay checks unpinned models by name only, including VAEs in older companions
that pin other models.
This verifies files at submission time. Keep files stable through execution
and account for models already cached in ComfyUI.

Use only a trusted Linux tree (local or mounted) with reliable registry
timestamps and ordinary files under their category directories. It must
match the server's actual loader paths, including spelling and forward
slashes. Avoid extra model paths, legacy aliases and duplicate names that
could cause ComfyUI to load a different file. Steersman cannot detect such
shadowing or verify a remote-only installation.

To authorize one download, first register the exact identity and public
source as above. Supply those same values explicitly, for example:

```sh
steersman --models-dir /mnt/comfy/models --download-model loras example.safetensors "$digest" "$url"
```

This standalone command accepts only `.safetensors` in supported categories.
Create the destination directories first. They must support hard links and
contain no symlinks below the trusted root on the selected path. Run as the user who reads the
models. The command stages a private file, checks SHA-256 and publishes
without replacing an existing name. Only public HTTPS downloads and redirects
on supported Hugging Face and Civitai domains work. For other hosts, gated
files or conflicts, restore the expected file manually. Workflow and companion
URLs never authorize downloads. Steersman never installs custom nodes.

## Development

Run `nix develop -c just run [directory]` from the checkout to install locked
frontend dependencies, check and build the Svelte shell, and start the server.
Use `just frontend` after UI edits and `just check` for frontend and Python checks.
Build the frontend before creating a wheel with pip.

Update Nix inputs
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
build=$(mktemp -d)
cp converter/*.* "$build/"
(
  cd "$build" &&
  python -m pip download --only-binary=:all: --no-deps --require-hashes -r requirements.txt &&
  python unpack.py comfy_cli-*.whl &&
  python -m pip install .
)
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

## Workflow forms

Call `steersman.form.read_form(graph)` on the editable graph returned by
`client.workflow`. Without `extra.steersman` it returns `None`. Use the saved
settings unchanged. An invalid annotation raises `ValueError`.

For example, add this property to the existing `extra` object in the
[example workflow](experiments/comfyui/workflow.json), keeping its other keys.

```json
{
  "steersman": {
    "version": 1,
    "fields": [
      {"key": "width", "kind": "integer", "node_id": 7, "input": "width"},
      {"key": "crop", "kind": "text", "node_id": 7, "input": "crop"}
    ]
  }
}
```

Version 1 requires a nonempty ordered list. Each field has a unique,
nonblank key, a kind (`text`, `integer`, `seed`, `number`, `media` or `boolean`) and a unique
pair of node ID and nonblank input name. All four properties are required.
Unknown properties inside the annotation are errors. Integer and string IDs
such as `7` and `"7"` identify the same node. Each target must match exactly
one top-level node and cannot override a socket marked as linked.
A `seed` targets an `INT` widget, and the Generator can randomize it.

Optional `presets` group fields into one Generator dropdown. Each preset has
a key distinct from the field and other preset keys, the keys of one or more `integer`
fields, and a nonempty list of distinct options with one integer per field,
in order:

```json
"presets": [
  {"key": "Size", "fields": ["Width", "Height"],
   "options": [[1024, 1024], [832, 1216], [1216, 832]]}
]
```

A field can belong to at most one preset. Presets only change the Generator
controls. Generation records and accepts the field values as usual.

The mapping names a ComfyUI input. A widget such as width may be absent from
the saved socket list. Reading the form never guesses widget order from
`widgets_values` or changes the graph. Checking that an input exists, accepts
the declared kind and survives conversion requires the target node definitions
and exporter.

## Generation backend

Call `steersman.generation.generate(project, client, workflow, overrides=values)`
with a project directory, an open ComfyUI client and a saved workflow path.
Omit overrides to use saved settings. Media fields still require explicit `sources`. The default exporter fetches the
target's `/object_info`, applies named form edits and converts the edited
graph to a prompt. Positional widgets need the server's `input_order`.
If the server lists more editable widgets than the workflow saves,
the saved order must identify each value to prevent shifted settings.
Re-save legacy seed controls in ComfyUI before exporting. Custom frontend
JavaScript does not run. To supply another exporter, pass
`export=callable` accepting `(graph, form, overrides)` and returning an `Export`.

Nix and the manual setup package the unmodified conversion modules from
[Comfy-Org/comfy-cli 1.32.0](https://pypi.org/project/comfy-cli/1.32.0/)
as a separate GPL-3.0-only dependency with its upstream license. Empty package
initializers avoid importing the CLI. Use a dedicated environment since
both distributions provide the same Python import name.

The backend checks the exported
form and named prompt values before submission. Every field must survive
export, so bypassing an annotated node can prevent submission.
The backend records all form values
in `resolved_inputs` and uses an empty object for unannotated workflows.
The full prompt holds the actual inputs in both cases.

Generation checks only the submitted prompt, up to 600 history requests by
default, one second apart. Check ComfyUI before resubmitting after a timeout
or connection failure. The job may still run. If ComfyUI accepts the prompt
with node errors, generation raises with the prompt ID and leaves any partial
results on the server. Steersman cannot resume collection after a timeout
or disconnect.

Generation orders output and temporary images by node ID as text, preserving
each node's image order and excluding input references. Invalid output or
temporary file references stop the batch before download. Each batch gets a
fresh directory. File suffixes come from the downloaded PNG, JPEG, WebP or
GIF data. Only the first frame is decoded for validation. A failure stops the
batch and leaves completed pairs with their original indices and batch size.

## Companion JSON

Each original has a unique stem within its directory. For example, the
authoritative record for `forest.2.png` is `forest.2.json`. Keep the JSON
when removing an original you want to Replay. The document is an editable ComfyUI
workflow (0.4 or 1). Save the resolved graph, including any form in
`extra.steersman`. The codec preserves extension data without interpreting it.

`extra.steersman_output` version 1 stores the original suffix, resolved inputs,
seed, API prompt for the whole generation, model names and known sources,
optional `model_pins` (folder, filename and SHA-256),
available component versions, tags and favorite status. The required `seed`
summarizes literal `seed` and `noise_seed` inputs. It is a nonnegative integer
(including zero) when all agree, or `null` for absent, unknown, linked or
distinct seeds. Existing integer records remain valid. Outputs share a batch
ID and size. The zero-based batch index selects the result to restore, and
replacing the companion's final suffix with `original_suffix` gives its path.

Use `parse_companion` and `serialize_companion` from `steersman.companion`.
Validation covers the workflow structure and output fields. Node availability,
graph execution and agreement between widget values and the prompt are
outside the codec.

## Project discovery

Call `steersman.project.discover(directory)` with a `Path` to rebuild the
in-memory index. Keys are expected original paths under that directory.
Each entry contains the parsed `companion`, a `present` flag for a regular
original file and a `preview` path or `None`. Scans recurse through directories,
skip symlinks and ignore JSON files that fail companion validation. Pass a
real directory as the root. Use a trusted tree where directories are not
concurrently replaced during discovery.

Keep the reserved `.steersman-previews` directory with the project. Discovery
skips preview and Trash directories at every depth. It
creates the preview directory on demand for PNG, JPEG, WebP and GIF images. It stores first-frame
PNG previews up to 512 pixels per side, keyed by relative original path, batch
ID and batch index. Rescanning refreshes previews when the original's size,
modification time, change time, device or inode changes. If the original disappears or decoding
fails, the last good preview remains available. Moving an output within the
project changes its preview key. Only companions establish history.

## License

Steersman's own code, including the frontend, is licensed under the
[GNU Affero General Public License version 3 only](LICENSE) (`AGPL-3.0-only`).

The workflow converter from [comfy-cli](https://github.com/Comfy-Org/comfy-cli)
remains under `GPL-3.0-only`. Other third-party code retains its own licenses.
