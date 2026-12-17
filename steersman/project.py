"""Rebuild a project snapshot from its companion files."""

import hashlib
import json
import logging
import stat
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo

from steersman.companion import Companion, Output, parse_companion

_LOG = logging.getLogger(__name__)
_CACHE = ".steersman-previews"
_SIZE = 512


@dataclass(frozen=True)
class Entry:
    companion: Companion
    present: bool
    preview: Path | None


def _regular(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def _preview(root: Path, original: Path, output: Output, present: bool) -> Path | None:
    cache = root / _CACHE
    identity = json.dumps(
        [str(original.relative_to(root)), output.batch_id, output.batch_index]
    )
    key = hashlib.sha256(identity.encode()).hexdigest()
    path = cache / f"{key}.png"
    existing = None
    stamp: object = None
    try:
        if cache.is_symlink():
            raise ValueError("Preview directory is a symlink")
        if _regular(path):
            with Image.open(path, formats=["PNG"]) as saved:
                if saved.info.get("steersman") != key or max(saved.size) > _SIZE:
                    raise ValueError(f"Unexpected preview file {path}")
                saved.load()
                existing = path
                stamp = saved.info.get("source")
        elif path.is_symlink():
            raise ValueError(f"Preview is a symlink: {path}")
        if not present:
            return existing
        source = original.lstat()
        version = f"{source.st_mtime_ns}:{source.st_size}:{source.st_ino}"
        if existing and stamp == version:
            return existing
        with Image.open(original, formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
            image.thumbnail((_SIZE, _SIZE))
            thumb = ImageOps.exif_transpose(image).convert("RGBA")
        thumb.info.clear()
        info = PngInfo()
        info.add_text("steersman", key)
        info.add_text("source", version)
        cache.mkdir(exist_ok=True)
        with NamedTemporaryFile(dir=cache, delete_on_close=False) as temp:
            thumb.save(temp, format="PNG", pnginfo=info)
            temp.flush()
            if existing:
                Path(temp.name).replace(path)
            else:
                path.hardlink_to(temp.name)
        return path
    except Exception:
        # Image plugins can raise format-specific exceptions for damaged data.
        _LOG.warning("Cannot preview %s", original, exc_info=True)
        return existing


def discover(root: Path) -> dict[Path, Entry]:
    """Index by expected original path, even when the original is missing."""
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise NotADirectoryError(root)
    index: dict[Path, Entry] = {}
    for directory, dirs, files in root.walk(
        on_error=lambda error: _LOG.warning("%s", error)
    ):
        if directory == root and _CACHE in dirs:
            dirs.remove(_CACHE)
        for name in files:
            path = directory / name
            if path.suffix != ".json":
                continue
            try:
                if not _regular(path):
                    continue
                record = parse_companion(path.read_bytes())
            except (OSError, ValueError, RecursionError, OverflowError) as error:
                _LOG.debug("Skipping %s: %s", path, error)
                continue
            output = record.extra.steersman_output
            original = path.with_suffix(output.original_suffix)
            try:
                present = _regular(original)
            except OSError as error:
                _LOG.warning("Cannot inspect %s: %s", original, error)
                present = False
            index[original] = Entry(
                record, present, _preview(root, original, output, present)
            )
    return index
