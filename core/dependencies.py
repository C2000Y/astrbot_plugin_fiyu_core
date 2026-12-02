"""Administrator-controlled media converters, without modifying system PATH.

The Windows installer is pinned to a reviewed publisher artifact and digest.
It is never exposed as a chat tool or run automatically during startup.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import os
import platform
import shutil
import stat
import zipfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp


VERSION = "9.0.2"
PACKAGE = f"ffmpeg-{VERSION}-essentials_build"
URL = f"https://www.gyan.dev/ffmpeg/builds/packages/{PACKAGE}.zip"
# Publisher SHA-256: https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.0.2-essentials_build.zip.sha256
SHA256 = "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba"
TOOLS = ("ffmpeg", "ffprobe")
MAX_ARCHIVE = 160 * 1024 * 1024
MAX_BINARY = 200 * 1024 * 1024
_directory = contextvars.ContextVar("fiyu_converter_directory", default="")


@contextmanager
def use_converters(directory):
    token = _directory.set(str(directory or ""))
    try:
        yield
    finally:
        _directory.reset(token)


def tool_path(name, directory=None):
    if name not in TOOLS:
        return None
    directory = _directory.get() if directory is None else directory
    if directory:
        base = Path(directory)
        names = (name + ".exe", name) if os.name == "nt" else (name,)
        for candidate in names:
            path = base / candidate
            if path.is_absolute() and path.is_file():
                return str(path)
        return None
    return shutil.which(name)


def windows_install_supported():
    return os.name == "nt" and platform.machine().lower() in ("amd64", "x86_64")


def unpack_verified(archive, destination):
    """Never extract arbitrary archive member paths or overwrite existing files."""
    expected = {f"{PACKAGE}/bin/{name}.exe": name + ".exe" for name in TOOLS}
    with zipfile.ZipFile(archive) as package:
        entries = [entry for entry in package.infolist() if entry.filename in expected]
        if len(entries) != len(expected) or len({entry.filename for entry in entries}) != len(expected):
            raise ValueError("压缩包的工具文件不完整")
        for entry in entries:
            if (entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16)
                    or not 2 <= entry.file_size <= MAX_BINARY):
                raise ValueError("工具文件格式不符")
            with package.open(entry) as source, (destination / expected[entry.filename]).open("xb") as output:
                if source.read(2) != b"MZ":
                    raise ValueError("工具文件不是有效 Windows 程序")
                output.write(b"MZ")
                shutil.copyfileobj(source, output, 1024 * 1024)


class DependencyManager:
    def __init__(self, root, config, log):
        self.root = Path(root) / "dependencies"
        self.managed = self.root / (PACKAGE + "-bin")
        self.config, self.log = config, log
        self.state = "idle"
        self.message = ""
        self.downloaded = 0

    def directory(self, cfg=None):
        cfg = cfg or self.config.snapshot()
        manual = cfg["media"].get("ffmpeg_directory", "").strip()
        if manual:
            return manual
        if self.managed.is_dir() and (self.managed / "verified.sha256").is_file():
            try:
                if (self.managed / "verified.sha256").read_text(encoding="ascii").strip() == SHA256:
                    return str(self.managed.resolve())
            except (OSError, ValueError):
                pass
        return ""

    def status(self, cfg=None):
        cfg = cfg or self.config.snapshot()
        directory = self.directory(cfg)
        manual = bool(cfg["media"].get("ffmpeg_directory", "").strip())
        has_ffmpeg = bool(tool_path("ffmpeg", directory))
        has_ffprobe = bool(tool_path("ffprobe", directory))
        # UI-01: Clear stale install failure messages once both tools are genuinely available.
        effective_state = self.state
        effective_message = self.message
        if has_ffmpeg and has_ffprobe and self.state in ("failed", "cancelled"):
            self.state = "ready"
            self.message = ""
            effective_state = "ready"
            effective_message = ""
        return {
            "source": "manual" if manual else "managed" if directory else "system",
            "directory": directory, "version": VERSION,
            "install_supported": windows_install_supported(),
            "status": effective_state, "message": effective_message,
            "downloaded_bytes": self.downloaded,
            "ffmpeg": has_ffmpeg,
            "ffprobe": has_ffprobe,
            "ffmpeg_status": "available" if has_ffmpeg else "missing",
            "ffprobe_status": "available" if has_ffprobe else "missing",
        }

    def start(self, spawn):
        if not windows_install_supported():
            raise ValueError("自动安装仅支持 Windows x64；其他平台请配置本机 FFmpeg 目录")
        if self.state in ("downloading", "verifying", "installing"):
            return self.status()
        if self.config.snapshot()["media"].get("ffmpeg_directory", "").strip():
            raise ValueError("已设置手动目录；如需使用插件安装版请先清空并保存配置")
        if self.managed.exists():
            status = self.status()
            if status["source"] == "managed" and status["ffmpeg"] and status["ffprobe"]:
                return status
            raise ValueError("插件依赖目录已存在但不完整；请管理员检查，或指定已安装目录")
        self.state, self.message, self.downloaded = "downloading", "", 0
        if spawn(self.install(), "media_dependency") is None:
            self.state, self.message = "failed", "插件尚未就绪"
        return self.status()

    async def install(self):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            # Only publish after verification. A failed or interrupted transfer
            # leaves existing system/manual binaries untouched.
            with TemporaryDirectory(prefix=".ffmpeg-install-", dir=self.root) as temporary:
                stage = Path(temporary)
                archive = stage / "package.zip"
                digest = hashlib.sha256()
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=600, connect=15, sock_read=30)) as session:
                    async with session.get(URL, allow_redirects=False) as response:
                        if response.status != 200:
                            raise ValueError(f"下载失败（HTTP {response.status}）")
                        if response.content_length and response.content_length > MAX_ARCHIVE:
                            raise ValueError("安装包超过大小限制")
                        with archive.open("xb") as output:
                            async for block in response.content.iter_chunked(1024 * 1024):
                                self.downloaded += len(block)
                                if self.downloaded > MAX_ARCHIVE:
                                    raise ValueError("安装包超过大小限制")
                                digest.update(block)
                                output.write(block)
                self.state = "verifying"
                if digest.hexdigest() != SHA256:
                    raise ValueError("安装包 SHA-256 与发布版本不匹配")
                self.state = "installing"
                destination = stage / "bin"
                destination.mkdir()
                # Check cancellation before publishing. Keep the staging folder
                # alive until the bounded extraction thread closes all files.
                extraction = asyncio.create_task(asyncio.to_thread(unpack_verified, archive, destination))
                try:
                    await asyncio.shield(extraction)
                except asyncio.CancelledError:
                    await asyncio.gather(extraction, return_exceptions=True)
                    raise
                (destination / "verified.sha256").write_text(SHA256, encoding="ascii")
                if self.managed.exists():
                    raise ValueError("目标目录已存在，未覆盖")
                destination.rename(self.managed)
            self.state, self.message = "ready", "已安装；下次媒体请求自动使用"
            self.log.emit("MEDIA", "dependencies_installed", status="ready")
        except asyncio.CancelledError:
            self.state, self.message = "cancelled", "安装已停止"
            raise
        except ValueError as exc:
            self.state, self.message = "failed", str(exc)[:120]
            self.log.emit("MEDIA", "dependencies_failed", "WARNING", reason="validation")
        except Exception as exc:
            self.state, self.message = "failed", "下载或安装失败；可以手动配置 FFmpeg 目录"
            self.log.emit("MEDIA", "dependencies_failed", "WARNING", exception=type(exc).__name__)
