"""Plan and apply offline upgrades without touching the gallery or its cache."""

import hashlib
import os
import secrets
import stat
from collections.abc import Generator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image

from steersman.companion import decode_json
from steersman.legacy import convert
from steersman.project import IMAGE_SUFFIXES, PREVIEW_CACHE, TRASH, revision
from steersman.replay import open_parent


def _info(parent: int, name: str) -> os.stat_result | None:
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected a regular file without symlinks or hard links")
    return info


def _read(parent: int, name: str, info: os.stat_result) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        if revision(os.fstat(fd)) != revision(info):
            raise ValueError("file changed during scan")
        return stream.read()


@contextmanager
def _stage(parent: int, data: bytes, mode: int = 0o600) -> Generator[str]:
    name = f".steersman-{secrets.token_hex(16)}.tmp"
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(fd, mode)
            os.fsync(fd)
        yield name
    finally:
        with suppress(FileNotFoundError):
            os.unlink(name, dir_fd=parent)


@dataclass(frozen=True)
class _Change:
    path: Path
    metadata: os.stat_result
    image: os.stat_result | None
    old: bytes
    new: bytes

    @property
    def backup(self) -> str:
        return self.path.name + ".bak"

    def fingerprint(self) -> bytes:
        token = hashlib.sha256(
            repr((self.path, revision(self.metadata), revision(self.image))).encode()
        )
        token.update(hashlib.sha256(self.old).digest())
        token.update(hashlib.sha256(self.new).digest())
        return token.digest()

    def check(self, parent: int) -> None:
        if revision(_info(parent, self.path.name)) != revision(
            self.metadata
        ) or revision(_info(parent, self.path.stem + ".png")) != revision(self.image):
            raise ValueError("files changed during upgrade")

    def apply(self) -> None:
        with open_parent(self.path) as parent:
            self.check(parent)
            with _stage(parent, self.new, self.metadata.st_mode & 0o777) as temp:
                with _stage(parent, self.old) as saved:
                    # Publish only the complete backup, without replacing anything.
                    os.link(
                        saved,
                        self.backup,
                        src_dir_fd=parent,
                        dst_dir_fd=parent,
                        follow_symlinks=False,
                    )
                directory = os.open(".", os.O_RDONLY | os.O_DIRECTORY, dir_fd=parent)
                try:
                    os.fsync(directory)
                    for name, expected in [(self.backup, self.old), (temp, self.new)]:
                        info = _info(parent, name)
                        if not info or _read(parent, name, info) != expected:
                            raise ValueError("staged file changed")
                    self.check(parent)
                    os.replace(
                        temp, self.path.name, src_dir_fd=parent, dst_dir_fd=parent
                    )
                finally:
                    os.close(directory)


def _inspect(path: Path) -> _Change | None:
    with open_parent(path) as parent:
        info = _info(parent, path.name)
        if not info:
            raise ValueError("file disappeared")
        data = _read(parent, path.name, info)
        try:
            obj = decode_json(data, reject_duplicates=True)
        except (ValueError, RecursionError, OverflowError):
            raise ValueError("invalid JSON or duplicate keys") from None
        if not isinstance(obj, dict):
            return None
        extra = obj.get("extra")
        if (
            not isinstance(extra, dict)
            or "generation" not in extra
            or "steersman_output" in extra
        ):
            return None
        if not os.access(path.name, os.W_OK, dir_fd=parent, follow_symlinks=False):
            raise ValueError("check companion write permissions")
        image_name = path.stem + ".png"
        image = _info(parent, image_name)
        digest = None
        size = None
        if image:
            raw = _read(parent, image_name, image)
            try:
                with Image.open(BytesIO(raw), formats=["PNG"]) as png:
                    png.verify()
                with Image.open(BytesIO(raw), formats=["PNG"]) as png:
                    png.load()
                    size = png.size
            except Exception:
                raise ValueError("check the damaged or unsupported PNG") from None
            digest = hashlib.sha256(raw).hexdigest()
        try:
            new = convert(obj, digest, size)
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RecursionError,
            OverflowError,
        ):
            raise ValueError(
                "unsupported or inconsistent workflow, request, caption or PNG dimensions"
            ) from None
        change = _Change(path, info, image, data, new)
        if _info(parent, change.backup):
            raise ValueError(
                "backup exists. Verify and move the .json.bak before retrying"
            )
        change.check(parent)
        return change


def upgrade(root: Path, apply: str | None) -> None:
    reserved = {TRASH, PREVIEW_CACHE}
    if reserved.intersection(root.parts):
        raise ValueError("Choose a project outside Trash and preview directories")
    changes: dict[Path, bytes] = {}
    token = hashlib.sha256(b"upgrade-v1")

    def failed(error: OSError) -> None:
        raise ValueError("Cannot scan project. Check directory permissions.") from error

    for directory, dirs, files in root.walk(on_error=failed):
        dirs[:] = sorted(set(dirs) - reserved)
        conflicts = {
            Path(n).stem
            for n in files
            if Path(n).suffix.lower() in IMAGE_SUFFIXES and Path(n).suffix != ".png"
        }
        for name in sorted(files):
            path = directory / name
            if path.suffix != ".json":
                continue
            label = ascii(str(path.relative_to(root)))
            try:
                change = _inspect(path)
                if change and path.stem in conflicts:
                    raise ValueError("check for other images with the same stem")
            except (OSError, ValueError) as error:
                reason = error.strerror if isinstance(error, OSError) else str(error)
                print(f"Skip {label}: {reason}")
                continue
            if not change:
                continue
            changes[path] = change.fingerprint()
            token.update(changes[path])
            print(f"Would upgrade {label} (backup {ascii(change.backup)})")
    print(f"{len(changes)} companion{'s' if len(changes)!=1 else ''} selected")
    if apply is None:
        if changes:
            print(f"Dry run. Repeat with --apply {token.hexdigest()}")
        return
    if not changes or apply != token.hexdigest():
        raise ValueError("Upgrade plan changed or token invalid. Repeat the dry run.")
    for path, fingerprint in changes.items():
        label = ascii(str(path.relative_to(root)))
        try:
            item = _inspect(path)
            if not item or item.fingerprint() != fingerprint:
                raise ValueError
            item.apply()
        except (OSError, ValueError):
            raise ValueError(
                f"Stopped at {label}. Check files, backup and available space, then repeat the dry run."
            ) from None
        print(f"Upgraded {label}")
