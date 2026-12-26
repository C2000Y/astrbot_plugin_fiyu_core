"""Only read a bounded regular file through the handle we validated."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
import stat
import weakref
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from .telemetry import ModelFailure


def local_path(value):
    if not isinstance(value, str) or not value or len(value) > 32768:
        return None
    try:
        if value.startswith("file:"):
            parts = urlsplit(value)
            if parts.netloc or parts.query or parts.fragment:
                return None
            value = unquote(parts.path, errors="strict")
            if os.name == "nt" and value.startswith("/") and value[2:3] == ":":
                value = value[1:]
        if "\0" in value or value.replace("\\", "/").startswith("//"):
            return None
        windows = PureWindowsPath(value)
        if ":" in value[len(windows.drive):] or ".." in windows.parts:
            return None
        if os.name == "nt" and (windows.is_reserved() or any(
                part.endswith((".", " ")) for part in windows.parts)):
            return None
        path = Path(value)
        return path if path.is_absolute() else None
    except (OSError, ValueError):
        return None


def checked_path(path: Path, roots) -> Path:
    """Reject links and reparse points all the way to the trusted root."""
    for root in roots:
        root = Path(root)
        if not root.is_absolute() or root == root.parent or not path.is_relative_to(root):
            continue
        for part in (path, *path.parents):
            attrs = part.lstat()
            if stat.S_ISLNK(attrs.st_mode) or getattr(attrs, "st_file_attributes", 0) & 0x400:
                raise ValueError
            if part == root:
                break
        resolved = path.resolve(strict=True)
        if (resolved == path and resolved.is_relative_to(root.resolve(strict=True))
                and resolved.is_file() and resolved.stat().st_nlink == 1):
            return resolved
    raise ValueError


def _handle_path(stream, path):
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(stream.fileno()))
        buf = ctypes.create_unicode_buffer(32768)
        size = ctypes.windll.kernel32.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
        if not 0 < size < len(buf):
            raise ValueError
        return Path(buf.value.removeprefix("\\\\?\\"))
    fd_path = Path("/proc/self/fd") / str(stream.fileno())
    return fd_path.resolve(strict=True) if fd_path.exists() else path.resolve(strict=True)


def copy_input(path, roots, output, cap):
    try:
        source = checked_path(path, roots)
        with source.open("rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
                    _handle_path(stream, source) != source or
                    not os.path.samestat(info, checked_path(source, roots).stat())):
                raise ValueError
            if info.st_size > cap:
                raise ModelFailure("media_size_limit")
            if not info.st_size:
                raise ModelFailure("media_input_missing")
            remaining = info.st_size
            with output.open("xb") as target:
                while remaining:
                    block = stream.read(min(remaining, 1024 * 1024))
                    if not block:
                        raise ValueError
                    target.write(block)
                    remaining -= len(block)
                if stream.read(1):
                    raise ValueError
    except (OSError, ValueError, RuntimeError) as exc:
        if isinstance(exc, ModelFailure):
            raise
        raise ModelFailure("media_source_unavailable") from None


class ImageSnapshot(str):
    """Keep the private copy alive for the lifetime of its turn or archive read."""

    def __new__(cls, path, folder):
        value = super().__new__(cls, str(path))
        weakref.finalize(value, folder.cleanup)
        return value


def image_snapshot(path, roots):
    from PIL import Image

    folder = TemporaryDirectory(prefix="fiyu-image-")
    try:
        target = Path(folder.name) / "picture"
        copy_input(path, roots, target, 12 * 1024 * 1024)
        formats = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp", "GIF": ".gif"}
        with Image.open(target, formats=list(formats)) as image:
            if image.width * image.height > 33554432:
                raise ValueError
            suffix = formats[image.format]
            image.verify()
        with Image.open(target, formats=list(formats)) as image:
            image.load()
        return ImageSnapshot(target.rename(target.with_suffix(suffix)), folder)
    except ModelFailure:
        folder.cleanup()
        raise
    except Exception:
        folder.cleanup()
        raise ModelFailure("unsupported_modality") from None
