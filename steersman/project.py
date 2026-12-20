"""Rebuild a project snapshot from its companion files."""

import hashlib
import json
import logging
import stat
from dataclasses import dataclass
from os import fstat, stat_result
from pathlib import Path
from tempfile import NamedTemporaryFile

from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo

from steersman.companion import Companion, Output, parse_companion

_LOG = logging.getLogger(__name__)
_CACHE = ".steersman-previews"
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


def _revision(info: stat_result | None) -> tuple[int, int, int, int, int] | None:
    # Reading a cached image may change its access time.
    if info is None:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _preview(
    root: Path, original: Path, output: Output, source: stat_result | None
) -> tuple[Path, stat_result] | None:
    if original.suffix.lower() not in IMAGE_SUFFIXES:
        return None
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
        cached = _stat(path)
        if cached:
            if not stat.S_ISREG(cached.st_mode):
                raise ValueError(f"Expected regular preview file {path}")
            with Image.open(path, formats=["PNG"]) as saved:
                if saved.info.get("steersman") != key or max(saved.size) > _SIZE:
                    raise ValueError(f"Unexpected preview file {path}")
                try:
                    saved.verify()
                except (OSError, SyntaxError):
                    _LOG.warning("Damaged preview %s", path)
                else:
                    existing = path, cached
                    stamp = saved.info.get("source")
        if source is None:
            return existing
        version = f"{source.st_mtime_ns}:{source.st_size}:{source.st_ino}"
        if existing and stamp == version:
            return existing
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
            if _revision(_stat(path)) != _revision(cached):
                raise ValueError(f"Preview changed during scan: {path}")
            Path(temp.name).replace(path)
            return path, fstat(temp.fileno())
    except Exception as error:
        # Image plugins can raise format-specific exceptions for damaged data.
        _LOG.warning("Cannot preview %s: %s", original, error)
        return existing


def discover(
    root: Path, *, batch: Path | None = None, review: bool = False
) -> dict[Path, Entry]:
    """Index by expected original path, even when the original is missing."""
    start = batch or root
    if not stat.S_ISDIR(start.lstat().st_mode):
        raise NotADirectoryError(start)
    index: dict[Path, Entry] = {}

    def report(error: OSError) -> None:
        if review:
            raise error
        _LOG.warning("%s", error)

    for directory, dirs, files in start.walk(on_error=report):
        if directory == root and _CACHE in dirs:
            dirs.remove(_CACHE)
        for name in files:
            path = directory / name
            if path.suffix != ".json":
                continue
            try:
                if not (metadata := _stat(path)) or not stat.S_ISREG(metadata.st_mode):
                    continue
                data = path.read_bytes()
                record = parse_companion(data)
            except OSError as error:
                report(error)
                continue
            except (ValueError, RecursionError, OverflowError) as error:
                _LOG.debug("Skipping %s: %s", path, type(error).__name__)
                continue
            output = record.extra.steersman_output
            original = path.with_suffix(output.original_suffix)
            try:
                source = _stat(original)
                if source and not stat.S_ISREG(source.st_mode):
                    source = None
            except OSError as error:
                _LOG.warning("Cannot inspect %s: %s", original, error)
                source = None
            index[original] = Entry(
                record,
                metadata,
                hashlib.sha256(data).digest(),
                source,
                None if review else _preview(root, original, output, source),
            )
    return index
