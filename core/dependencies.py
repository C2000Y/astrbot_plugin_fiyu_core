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
import subprocess
from functools import lru_cache
import zipfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

import aiohttp

from .local_media import checked_path, local_path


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


@lru_cache(maxsize=4)
def archive_pins(archive, expected):
    """Cache only pins derived from the authenticated distribution, never a path verdict."""
    archive = checked_path(archive, (archive.parent,))
    with archive.open("rb") as source:
        if archive.stat().st_size > MAX_ARCHIVE or hashlib.file_digest(source, "sha256").hexdigest() != expected:
            raise ValueError("安装包 SHA-256 不匹配")
        source.seek(0)
        pins = {}
        with zipfile.ZipFile(source) as package:
            for name in TOOLS:
                entry = package.getinfo(f"{PACKAGE}/bin/{name}.exe")
                if not 2 <= entry.file_size <= MAX_BINARY:
                    raise ValueError("工具文件大小不符")
                with package.open(entry) as member:
                    pins[name] = hashlib.file_digest(member, "sha256").hexdigest()
        return pins


async def bounded_io(function, *args):
    """Keep staging files alive until the owned, bounded worker has exited."""
    work = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # Repeated cancellation must not cancel the wrapper of a running thread.
        while not work.done():
            try:
                await asyncio.shield(work)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not work.cancelled():
            work.exception()  # Consume worker failure. Caller cancellation takes precedence.
        raise


def binary_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def manual_pin(name):
    prefix = "FIYU_" + name.upper()
    return os.environ.get(prefix + "_SHA256", "").lower(), os.environ.get(prefix + "_VERSION", "")


def signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def tool_path(name, directory=None):
    """Resolve once, verify the exact executable before any subprocess, including probes."""
    if name not in TOOLS:
        return None
    directory = _directory.get() if directory is None else directory
    try:
        if directory:
            base = local_path(str(directory))
            if not base:
                return None
            managed = base.name == PACKAGE + "-bin"
            suffix = ".exe" if managed or os.name == "nt" else ""
            path = base / (name + suffix)
        else:
            path = local_path(shutil.which(name))
            if not path:
                return None
            base = path.parent
            managed = False
        checked_path(path, (base,))
        if managed:
            marker = checked_path(base / "verified.sha256", (base,))
            if marker.stat().st_size > 128 or marker.read_text(encoding="ascii").strip() != SHA256:
                return None
            expected = archive_pins(base.parent / (PACKAGE + ".zip"), SHA256)[name]
            version = VERSION
        else:
            expected, version = manual_pin(name)
        if not expected or not version or path.stat().st_size > MAX_BINARY:
            return None
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            linked = path.stat()
            if not os.path.samestat(opened, linked):
                return None
            before = signature(linked)
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                return None
            if before != signature(checked_path(path, (base,)).stat()):
                return None
            if not managed:
                probe = subprocess.run([str(path), "-version"], stdin=subprocess.DEVNULL,
                                       capture_output=True, text=True, timeout=5, check=True)
                if probe.stdout.split()[:3] != [name, "version", version]:
                    return None
            if before != signature(path.stat()) or signature(opened) != signature(os.fstat(stream.fileno())):
                return None
        return str(path)
    except (KeyError, OSError, ValueError, RuntimeError, zipfile.BadZipFile, subprocess.SubprocessError):
        return None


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
        self._install_task = None

    def directory(self, cfg=None):
        cfg = cfg or self.config.snapshot()
        manual = cfg["media"].get("ffmpeg_directory", "").strip()
        if manual:
            return manual
        if os.path.lexists(self.managed):
            # An incomplete install must not silently switch to PATH.
            return str(self.managed.absolute())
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
        if has_ffmpeg and has_ffprobe and effective_state == "idle":
            effective_state = "ready"
        if not (has_ffmpeg and has_ffprobe) and effective_state in ("idle", "ready"):
            effective_state = "failed"
            effective_message = ("请核对安装归档、标记与工具文件，未回退至系统程序"
                                 if directory and not manual else
                                 "请核对 FFmpeg 和 FFprobe 本地目录、版本及 SHA-256 环境变量")
        return {
            "source": "manual" if manual else "managed" if directory else "system",
            "directory": directory, "version": VERSION if directory and not manual else manual_pin("ffmpeg")[1],
            "install_supported": windows_install_supported(),
            "status": effective_state, "message": effective_message,
            "downloaded_bytes": self.downloaded,
            "ffmpeg": has_ffmpeg,
            "ffprobe": has_ffprobe,
            "ffmpeg_status": "available" if has_ffmpeg else "missing",
            "ffprobe_status": "available" if has_ffprobe else "missing",
        }

    def _install_done(self, task):
        if task is not self._install_task:
            return
        self._install_task = None
        # Cancellation before the first step bypasses install() entirely.
        # Once started, install() handles cancellation and staging cleanup.
        if task.cancelled() and self.state == "downloading":
            self.state, self.message = "cancelled", "安装已停止"

    def start(self, spawn, *, current=None):
        if not windows_install_supported():
            raise ValueError("自动安装仅支持 Windows x64；其他平台请配置本机 FFmpeg 目录")
        # A waiter may request a successor before the queued callback runs.
        if self._install_task is not None and self._install_task.done():
            self._install_done(self._install_task)
        if self.state in ("downloading", "verifying", "installing"):
            return current or self.status()
        if self.config.snapshot()["media"].get("ffmpeg_directory", "").strip():
            raise ValueError("已设置手动目录；如需使用插件安装版请先清空并保存配置")
        if os.path.lexists(self.managed):
            status = current or self.status()
            if status["source"] == "managed" and status["ffmpeg"] and status["ffprobe"]:
                return status
            raise ValueError("插件依赖目录已存在但不完整；请管理员检查，或指定已安装目录")
        self.state, self.message, self.downloaded = "downloading", "", 0
        operation = self.install()
        task = None
        try:
            task = spawn(operation, "media_dependency")
        finally:
            if task is None:
                if operation.cr_frame is not None:  # Engine.spawn closes refused coroutines.
                    operation.close()
                self.state, self.message = "failed", "插件尚未就绪"
        if task is not None:
            self._install_task = task
            task.add_done_callback(self._install_done)
        if current:
            return {**current, "status": self.state, "message": self.message, "downloaded_bytes": 0}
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
                await bounded_io(unpack_verified, archive, destination)
                (destination / "verified.sha256").write_text(SHA256, encoding="ascii")
                proof = self.root / (PACKAGE + ".zip")
                existing = os.path.lexists(proof)
                pins = await bounded_io(archive_pins, proof if existing else archive, SHA256)
                for name in TOOLS:
                    if pins[name] != await bounded_io(binary_digest, destination / (name + ".exe")):
                        raise ValueError("解压后程序与受信安装包不符")

                # Last cancellation boundary. Commit without yielding between the
                # exclusive proof link and the Windows no-replace directory rename.
                await asyncio.sleep(0)
                if os.path.lexists(self.managed):
                    raise ValueError("目标目录已存在，未覆盖")
                if not existing:
                    os.link(archive, proof)
                try:
                    destination.rename(self.managed)
                except OSError:
                    if not existing and os.path.samefile(archive, proof):
                        proof.unlink()
                    raise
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
