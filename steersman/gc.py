"""Plan and explicitly apply offline collection of tracked project Originals."""

import hashlib
import json
import os
import stat
import time
from collections import defaultdict
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from fastapi import HTTPException

from steersman.companion import Output, companion_path
from steersman.form import media_fields, read_form
from steersman.model_files import MODEL_LOADERS, model_field, model_file
from steersman.project import Entry, discover, revision
from steersman.registry import ModelName
from steersman.replay import open_parent, plan, read_source


def _regular(path: Path) -> os.stat_result:
    with open_parent(path) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular file at {path}")
        return info


def _models(output: Output, root: Path | None, verified: dict[ModelName, str]) -> bool:
    required: set[ModelName] = set()
    for node in output.prompt.values():
        # The legacy checkpoint loader also reads an unpinned configuration file.
        if node.class_type == "CheckpointLoader":
            return False
        spec = MODEL_LOADERS.get(node.class_type)
        if (
            not spec
            and node.class_type != "LoadImage"
            and "load" in node.class_type.lower()
        ):
            return False
        if any(
            isinstance(v, str) and "embedding:" in v.lower()
            for v in node.inputs.values()
        ):
            return False
        if any(
            model_field(key) and (not spec or key not in spec[1:])
            for key in node.inputs
        ):
            return False
        if spec:
            for field in spec[1:]:
                model = model_file(spec[0], node.inputs.get(field))
                if not model:
                    return False
                required.add(model)
    if {ref.name for ref in output.models} != {m.name for m in required} or len(
        required
    ) != len(output.model_pins):
        return False
    for pin in output.model_pins:
        if root is None or pin.model not in required or "\\" in pin.model.name:
            return False
        required.remove(pin.model)
        if pin.model not in verified:
            path = root / pin.model.folder / pin.model.name
            _regular(path)
            with path.open("rb") as stream:
                verified[pin.model] = hashlib.file_digest(stream, "sha256").hexdigest()
        if verified[pin.model] != pin.sha256:
            return False
    return True


def _reason(
    path: Path,
    entry: Entry,
    root: Path,
    models: Path | None,
    verified: dict[ModelName, str],
) -> str | None:
    record = entry.companion
    output = record.extra.steersman_output
    identity = record.extra.steersman_result
    assert identity
    if not entry.preview:
        return "missing, stale or invalid preview"
    try:
        image = read_source(path)
        if image.sha256 != identity.sha256 or Path(image.name).suffix != (
            ".jpg" if path.suffix.lower() == ".jpeg" else path.suffix.lower()
        ):
            return "Original differs from recorded result"
        if not output.sources and media_fields(
            read_form(record.model_dump(by_alias=True))
        ):
            return "untracked media input"
        step = plan(path, lambda _: record, set())[path]
        inputs = {
            step.targets[key][0]: a for key, a in step.inputs.items() if not a.text
        }
        if any(a.text for a in step.inputs.values()):
            return "text dependency"
        loaders = {
            key for key, node in output.prompt.items() if node.class_type == "LoadImage"
        }
        if loaders != inputs.keys() or len(inputs) != len(output.sources):
            return "untracked media input"
        for node, source in inputs.items():
            local = Path(source.path)
            if not local.is_relative_to(root):
                return "external source"
            image = read_source(local)
            if (
                image.sha256 != source.expected
                or image.name != output.prompt[node].inputs["image"]
            ):
                return "changed source or conflicting prompt filename"
    except (HTTPException, ValueError, OSError, RecursionError):
        return "cannot verify image or source media"
    try:
        if not _models(output, models, verified):
            return "unsupported or unverified models (check pins and --models-dir)"
    except (ValueError, OSError):
        return "cannot read models without symlinks (check --models-dir)"
    return None


@dataclass(frozen=True)
class Candidate:
    path: Path
    original: os.stat_result
    companion: os.stat_result
    preview: os.stat_result
    digest: bytes


def _prompt(output: Output) -> bytes | None:
    # Python equality conflates integer slots with booleans and floats.
    try:
        return json.dumps(
            output.model_dump(include={"prompt"}), sort_keys=True, ensure_ascii=False
        ).encode()
    except UnicodeError:
        return None


def _consistent(batch: list[Entry]) -> bool:
    # Replay orders images by producing node and then position within that node.
    batch.sort(key=lambda e: e.companion.extra.steersman_output.batch_index)
    first = batch[0].companion.extra.steersman_output
    source_hashes = {key: source.sha256 for key, source in first.sources.items()}
    prompt = _prompt(first)
    if prompt is None:
        return False
    graph: dict[str, set[str]] = defaultdict(set)
    for key, node in first.prompt.items():
        for value in node.inputs.values():
            match value:
                case [str(parent), int(slot)]:
                    if parent not in first.prompt or slot < 0 or isinstance(slot, bool):
                        return False
                    graph[key].add(parent)
                case list():
                    return False
                case _:
                    pass
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError:
        return False
    active: set[str] = set()
    previous = None
    position = 0
    for index, entry in enumerate(batch):
        extra = entry.companion.extra
        output = extra.steersman_output
        result = extra.steersman_result
        if (
            not result
            or result.node not in output.prompt
            or output.prompt[result.node].class_type == "LoadImage"
            or output.prompt[result.node].class_type in MODEL_LOADERS
            or _prompt(output) != prompt
            or output.model_pins != first.model_pins
            or output.models != first.models
            or {key: source.sha256 for key, source in output.sources.items()}
            != source_hashes
            or output.batch_size != len(batch)
            or output.batch_index != index
            or (previous is not None and result.node < previous)
        ):
            return False
        position = position + 1 if result.node == previous else 0
        if result.index != position:
            return False
        previous = result.node
        active.add(result.node)
    for key in reversed(order):
        if key in active:
            active.update(graph[key])
    return all(
        key in active
        for key, node in first.prompt.items()
        if node.class_type in MODEL_LOADERS
    )


def collect(
    root: Path,
    *,
    days: int | None,
    budget: int | None,
    models: Path | None,
    apply: str | None,
) -> None:
    index = discover(root, mode="gc")
    sources: set[Path] = set()
    source_hashes: set[str] = set()
    batches: dict[str, list[Entry]] = defaultdict(list)
    for path, entry in index.items():
        output = entry.companion.extra.steersman_output
        batches[output.batch_id].append(entry)
        # A changed source map can disagree with the original upload name.
        uploads = [node.inputs.get("image") for node in output.prompt.values()]
        for name in [*uploads, *output.resolved_inputs.values()]:
            if isinstance(name, str) and name.startswith("steersman-"):
                source_hashes.add(Path(name).stem.removeprefix("steersman-"))
        for source in output.sources.values():
            source_hashes.add(source.sha256)
            local = path.parent / source.path
            sources.add(Path(os.path.abspath(local)))
            sources.add(local.resolve())

    inconsistent = {key for key, batch in batches.items() if not _consistent(batch)}
    cutoff = time.time_ns() - (days or 0) * 86400 * 10**9
    files = {path: _regular(path) for path, entry in index.items() if entry.present}
    remaining = total = sum(info.st_size for info in files.values())
    selected: list[Candidate] = []
    token = hashlib.sha256(repr((root, days, budget, models)).encode())
    verified: dict[ModelName, str] = {}
    for path in sorted(
        index, key=lambda p: (files[p].st_mtime_ns if p in files else 0, p)
    ):
        entry = index[path]
        output = entry.companion.extra.steersman_output
        identity = entry.companion.extra.steersman_result
        label = repr(str(path.relative_to(root)))
        info = files.get(path)
        reason: str | None
        if not info:
            reason = "missing or nonregular Original"
        elif path.suffix.lower() == ".txt":
            reason = "text original"
        elif output.favorite:
            reason = "favorite"
        elif path in sources or (identity and identity.sha256 in source_hashes):
            reason = "source media"
        elif output.batch_id in inconsistent:
            reason = (
                "incomplete batch, inconsistent result identity or invalid prompt links"
            )
        elif info.st_nlink != 1:
            reason = "multiple hard links"
        elif info.st_mtime_ns > cutoff:
            reason = "too recent or future timestamp"
        elif budget is not None and remaining <= budget:
            reason = "within budget"
        else:
            reason = _reason(path, entry, root, models, verified)
        if reason:
            print(f"Keep {label} ({reason})")
            continue
        assert info and entry.preview
        item = Candidate(
            path,
            info,
            _regular(companion_path(path)),
            _regular(entry.preview),
            entry.companion_digest,
        )
        selected.append(item)
        remaining -= info.st_size
        print(f"Would remove {label} ({info.st_size} bytes)")
        token.update(
            repr(
                (
                    item.path,
                    item.digest,
                    revision(item.original),
                    revision(item.companion),
                    revision(item.preview),
                )
            ).encode()
        )
    print(
        f"{len(selected)} Originals, {total-remaining} bytes selected, {remaining} tracked bytes remaining"
    )
    if budget is not None and remaining > budget:
        print("Budget unreachable with these exclusions")
    if apply is None:
        if selected:
            print(
                f"Dry run. Repeat with --apply {token.hexdigest()} to remove these Originals."
            )
        return
    if apply != token.hexdigest() or not selected:
        raise ValueError("GC plan changed or token invalid. Repeat the dry run.")
    for item in selected:
        path = item.path
        preview = index[path].preview
        assert preview
        with open_parent(path) as parent:
            if (
                revision(_regular(companion_path(path))) != revision(item.companion)
                or hashlib.sha256(companion_path(path).read_bytes()).digest()
                != item.digest
                or revision(_regular(preview)) != revision(item.preview)
                or revision(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
                != revision(item.original)
            ):
                raise ValueError(f"Files changed at {path}. Repeat the dry run.")
            os.unlink(path.name, dir_fd=parent)
        print(f"Removed {str(path.relative_to(root))!r}")
