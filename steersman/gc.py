"""Plan and explicitly apply offline collection of tracked project Originals."""

import hashlib
import os
import stat
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from steersman.companion import Output, companion_path
from steersman.form import media_fields, read_form
from steersman.model_files import MODEL_LOADERS
from steersman.project import Entry, discover
from steersman.registry import ModelName
from steersman.replay import open_parent, plan, read_image


def _regular(path: Path) -> os.stat_result:
    with open_parent(path) as parent:
        info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular file at {path}")
        return info


def _models(
    output: Output, root: Path | None, verified: set[tuple[ModelName, str]]
) -> bool:
    required: set[ModelName] = set()
    for node in output.prompt.values():
        if spec := MODEL_LOADERS.get(node.class_type):
            for field in spec[1:]:
                value = node.inputs.get(field)
                if not isinstance(value, str):
                    return False
                required.add(ModelName(folder=spec[0], name=value))
    if {ref.name for ref in output.models} != {m.name for m in required} or len(
        required
    ) != len(output.model_pins):
        return False
    for pin in output.model_pins:
        if root is None or pin.model not in required or "\\" in pin.model.name:
            return False
        required.remove(pin.model)
        key = (pin.model, pin.sha256)
        if key not in verified:
            path = root / pin.model.folder / pin.model.name
            _regular(path)
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != pin.sha256:
                    return False
            verified.add(key)
    return True


def _reason(
    path: Path,
    entry: Entry,
    root: Path,
    models: Path | None,
    verified: set[tuple[ModelName, str]],
) -> str | None:
    record = entry.companion
    output = record.extra.steersman_output
    identity = record.extra.steersman_result
    if (
        not identity
        or identity.node not in output.prompt
        or identity.index > output.batch_index
    ):
        return "missing or inconsistent result identity"
    if not entry.preview:
        return "missing, stale or invalid preview"
    try:
        image = read_image(path)
        if image.sha256 != identity.sha256 or Path(image.name).suffix != (
            ".jpg" if path.suffix.lower() == ".jpeg" else path.suffix.lower()
        ):
            return "Original differs from recorded result"
        fields = media_fields(read_form(record.model_dump(by_alias=True)))
        inputs = plan(path, lambda _: record, set())[path].inputs
        loaders = {
            key
            for key, node in output.prompt.items()
            if node.class_type in ("LoadImage", "LoadImageMask")
        }
        if loaders != inputs.keys() or len(inputs) != len(fields):
            return "untracked media input"
        for source in inputs.values():
            local = Path(source.path)
            if (
                not local.is_relative_to(root)
                or read_image(local).sha256 != source.expected
            ):
                return "external or changed source"
        if not _models(output, models, verified):
            return "unverified model identities (check pins and --models-dir)"
    except (HTTPException, ValueError, OSError, RecursionError):
        return "cannot verify image, sources or models"
    return None


@dataclass(frozen=True)
class Candidate:
    path: Path
    original: os.stat_result
    companion: os.stat_result
    preview: os.stat_result
    digest: bytes


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def collect(
    root: Path,
    *,
    days: int | None,
    budget: int | None,
    models: Path | None,
    apply: str | None,
) -> None:
    index = discover(root, read_only=True)
    sources: set[Path] = set()
    positions: Counter[tuple[str, int]] = Counter()
    for path, entry in index.items():
        output = entry.companion.extra.steersman_output
        positions[output.batch_id, output.batch_index] += 1
        for source in output.sources.values():
            local = path.parent / source.path
            sources.add(Path(os.path.abspath(local)))
            sources.add(local.resolve())

    cutoff = time.time_ns() - (days or 0) * 86400 * 10**9
    eligible: list[Candidate] = []
    total = 0
    verified: set[tuple[ModelName, str]] = set()
    for path, entry in sorted(index.items()):
        output = entry.companion.extra.steersman_output
        reason: str | None
        if not entry.present:
            reason = "missing or nonregular Original"
        else:
            info = _regular(path)
            total += info.st_size
            if output.favorite:
                reason = "favorite"
            elif path in sources:
                reason = "source media"
            elif positions[output.batch_id, output.batch_index] != 1:
                reason = "ambiguous batch position"
            elif info.st_nlink != 1:
                reason = "multiple hard links"
            elif info.st_mtime_ns > cutoff:
                reason = "too recent"
            else:
                reason = _reason(path, entry, root, models, verified)
                if reason is None:
                    assert entry.preview
                    eligible.append(
                        Candidate(
                            path,
                            info,
                            _regular(companion_path(path)),
                            _regular(entry.preview),
                            entry.companion_digest,
                        )
                    )
                    continue
        print(f"Keep {str(path.relative_to(root))!r} ({reason})")

    remaining = total
    selected: list[Candidate] = []
    token = hashlib.sha256(repr((root, days, budget, models)).encode())
    for item in sorted(eligible, key=lambda i: i.original.st_mtime_ns):
        label = repr(str(item.path.relative_to(root)))
        if budget is not None and remaining <= budget:
            print(f"Keep {label} (within budget)")
            continue
        selected.append(item)
        remaining -= item.original.st_size
        print(f"Would remove {label} ({item.original.st_size} bytes)")
        token.update(
            repr(
                (
                    item.path,
                    item.digest,
                    _stamp(item.original),
                    _stamp(item.companion),
                    _stamp(item.preview),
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
                _stamp(_regular(companion_path(path))) != _stamp(item.companion)
                or hashlib.sha256(companion_path(path).read_bytes()).digest()
                != item.digest
                or _stamp(_regular(preview)) != _stamp(item.preview)
                or _stamp(os.stat(path.name, dir_fd=parent, follow_symlinks=False))
                != _stamp(item.original)
            ):
                raise ValueError(f"Files changed at {path}. Repeat the dry run.")
            os.unlink(path.name, dir_fd=parent)
        print(f"Removed {str(path.relative_to(root))!r}")
