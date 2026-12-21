"""Rebuild a project snapshot from its companion files."""

import hashlib
import json
import logging
import stat
from dataclasses import dataclass
from os import fstat, stat_result
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal

from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo

from steersman.companion import Companion, Output, decode_json, validate_companion

_LOG = logging.getLogger(__name__)
PREVIEW_CACHE = ".steersman-previews"
TRASH = ".steersman-trash"
_SIZE = 512
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


@dataclass(frozen=True)
class Entry:
    companion: Companion
    metadata: stat_result
    companion_digest: bytes
    original: stat_result | None
    cached: tuple[Path, stat_result] | None

    @property
    def present(self) -> bool:
        return self.original is not None

    @property
    def preview(self) -> Path | None:
        return self.cached[0] if self.cached else None


def _stat(path: Path) -> stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def revision(info: stat_result | None) -> tuple[int, int, int, int, int] | None:
    # Reading a cached image may change its access time.
    if info is None:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _preview(
    root: Path,
    original: Path,
    output: Output,
    source: stat_result | None,
    *,
    read_only: bool,
) -> tuple[Path, stat_result] | None:
    if original.suffix.lower() not in IMAGE_SUFFIXES:
        return None
    cache = root / PREVIEW_CACHE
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
        cached = _stat(path)
        if cached:
            if not stat.S_ISREG(cached.st_mode):
                raise ValueError(f"Expected regular preview file {path}")
            with Image.open(path, formats=["PNG"]) as saved:
                if saved.info.get("steersman") != key or max(saved.size) > _SIZE:
                    raise ValueError(f"Unexpected preview file {path}")
                try:
                    saved.verify()
                    if read_only:
                        with Image.open(path, formats=["PNG"]) as check:
                            check.load()
                except (OSError, SyntaxError):
                    _LOG.warning("Damaged preview %s", path)
                else:
                    existing = path, cached
                    stamp = saved.info.get("source")
        if source is None:
            return existing
        version = str(revision(source))
        if existing and stamp == version:
            return existing
        if read_only:
            return None
        with Image.open(original, formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
            # Pillow’s fast reduction step does not support 16-bit grayscale.
            image.thumbnail(
                (_SIZE, _SIZE), reducing_gap=None if image.mode == "I;16" else 2.0
            )
            thumb = ImageOps.exif_transpose(image)
            if thumb.mode == "I;16":
                # Scale 16-bit grayscale to 8 bits. Pillow leaves one LUT type unknown.
                thumb = thumb.point(  # pyright: ignore[reportUnknownMemberType]
                    lambda value: value / 257
                )
            thumb = thumb.convert("RGBA")
        thumb.info.clear()
        info = PngInfo()
        info.add_text("steersman", key)
        info.add_text("source", version)
        cache.mkdir(exist_ok=True)
        if not stat.S_ISDIR(cache.lstat().st_mode):
            raise ValueError(f"Expected preview directory {cache}")
        with NamedTemporaryFile(dir=cache, delete_on_close=False) as temp:
            thumb.save(temp, format="PNG", pnginfo=info)
            temp.flush()
            if revision(_stat(path)) != revision(cached):
                raise ValueError(f"Preview changed during scan: {path}")
            Path(temp.name).replace(path)
            return path, fstat(temp.fileno())
    except Exception as error:
        # Image plugins can raise format-specific exceptions for damaged data.
        _LOG.warning("Cannot preview %s: %s", original, error)
        return None if read_only else existing


def discover(
    root: Path,
    *,
    batch: Path | None = None,
    mode: Literal["gallery", "gc", "dependencies"] = "gallery",
) -> dict[Path, Entry]:
    """Index by expected original path, even when the original is missing."""
    read_only = mode != "gallery"
    start = batch or root
    if not stat.S_ISDIR(start.lstat().st_mode):
        raise NotADirectoryError(start)
    index: dict[Path, Entry] = {}

    def on_error(error: OSError) -> None:
        if read_only:
            raise error
        _LOG.warning("%s", error)

    reserved = {PREVIEW_CACHE, TRASH}
    if reserved.intersection(start.parts):
        raise ValueError("Choose a project outside Trash and preview directories")
    warned = False
    for directory, dirs, files in start.walk(on_error=on_error):
        dirs[:] = [name for name in dirs if name not in reserved]
        for name in files:
            path = directory / name
            if path.suffix != ".json":
                continue
            try:
                if not (metadata := _stat(path)) or not stat.S_ISREG(metadata.st_mode):
                    if read_only:
                        raise ValueError("Expected regular JSON")
                    continue
                data = path.read_bytes()
                obj = decode_json(data, reject_duplicates=read_only)
                if not read_only and not warned and isinstance(obj, dict):
                    extra = obj.get("extra")
                    if isinstance(extra, dict) and "steersman_output" not in extra:
                        generation = extra.get("generation")
                        if (
                            isinstance(generation, dict)
                            and generation.get("schema_version") == 1
                            and "api_prompt" in generation
                        ):
                            _LOG.warning(
                                "Possible legacy outputs skipped. Run steersman PROJECT --upgrade to preview conversion."
                            )
                            warned = True
                if read_only:
                    match obj:
                        case {"extra": {"steersman_output": _}}:
                            pass
                        case _:
                            continue
                record = validate_companion(obj)
            except (OSError, ValueError, RecursionError, OverflowError) as error:
                if read_only and isinstance(error, OSError):
                    raise
                if read_only:
                    raise ValueError(
                        f"Cannot verify dependencies. Check invalid or nonregular JSON {str(path.relative_to(root))!r}."
                    ) from error
                _LOG.debug("Skipping %s: %s", path, type(error).__name__)
                continue
            output = record.extra.steersman_output
            original = path.with_suffix(output.original_suffix)
            try:
                source = _stat(original)
                if source and not stat.S_ISREG(source.st_mode):
                    source = None
            except OSError as error:
                if read_only:
                    raise
                _LOG.warning("Cannot inspect %s: %s", original, error)
                source = None
            index[original] = Entry(
                record,
                metadata,
                hashlib.sha256(data).digest(),
                source,
                (
                    None
                    if mode == "dependencies"
                    else _preview(root, original, output, source, read_only=read_only)
                ),
            )
    return index
