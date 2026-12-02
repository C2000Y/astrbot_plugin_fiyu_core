"""Bounded input preparation. No model calls or model-controlled file URLs."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import importlib.util
import math
import os
import shutil
import wave
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

import aiohttp
from yarl import URL

from .dependencies import tool_path
from .media_ingress import qq_url
from .media_policy import AUDIO_SOURCE_BYTES, INLINE_BYTES, MIB
from .telemetry import ModelFailure


@dataclass(frozen=True)
class Located:
    path: Path = field(repr=False)
    source: str
    url: str = field(default="", repr=False)


@dataclass(frozen=True)
class Inspection:
    demuxer: str
    seconds: float
    width: int = 0
    height: int = 0
    audio: bool = False
    video_codec: str = ""
    sample_rate: int = 0
    channels: int = 0
    audio_seconds: float = 0
    video_seconds: float = 0


@dataclass(frozen=True)
class Prepared:
    path: Path = field(repr=False)
    mime: str
    seconds: int
    size: int
    data: bytes = field(default=b"", repr=False)
    url: str = field(default="", repr=False)
    compressed: bool = False


def converter_status(directory=None):
    try:
        silk = importlib.util.find_spec("pysilk") is not None
    except (ImportError, ValueError):
        silk = False
    return {"ffmpeg": bool(tool_path("ffmpeg", directory)), "ffprobe": bool(tool_path("ffprobe", directory)),
            "silk": silk}


async def bounded_io(function, *args):
    work = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        # On Windows the temporary file cannot be removed while an IO worker
        # still has it open. The bounded operation must finish first.
        await asyncio.gather(work, return_exceptions=True)
        raise


def checked_size(path, cap):
    try:
        if not path.is_file():
            raise OSError
        size = path.stat().st_size
        if size <= 0:
            raise OSError
    except OSError:
        raise ModelFailure("media_input_missing") from None
    if size > cap:
        raise ModelFailure("media_size_limit")
    return size


def local_path(value):
    if not isinstance(value, str) or not value or len(value) > 32768:
        return None
    try:
        if value.startswith("file:"):
            parts = urlsplit(value)
            if parts.netloc or parts.query or parts.fragment:
                return None
            value = unquote(parts.path)
            if os.name == "nt" and len(value) > 2 and value[0] == "/" and value[2] == ":":
                value = value[1:]
        elif "://" in value or value.startswith("data:"):
            return None
        if value.startswith(("//", "\\\\")):
            return None
        path = Path(value)
        return path if path.is_absolute() and path.is_file() else None
    except (OSError, ValueError):
        return None


async def download_attachment(url, path, cap):
    """Stream to our temporary directory. No redirects, credentials or upload."""
    url = qq_url(url)
    if not url:
        raise ModelFailure("media_source_unavailable")
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=90, connect=12, sock_read=20),
            auto_decompress=False,
        ) as session:
            async with session.get(URL(url, encoded=True), allow_redirects=False,
                                   headers={"Accept-Encoding": "identity"}) as response:
                if response.status != 200:
                    raise ModelFailure("media_download_failed", http_status=response.status)
                if response.content_length is not None and response.content_length > cap:
                    raise ModelFailure("media_size_limit")
                size = 0
                with path.open("wb") as handle:
                    async for chunk in response.content.iter_chunked(65536):
                        size += len(chunk)
                        if size > cap:
                            raise ModelFailure("media_size_limit")
                        handle.write(chunk)
        checked_size(path, cap)
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
        raise ModelFailure("media_download_failed") from None


def decode_attachment(value, path, cap):
    if value.startswith("base64://"):
        start = 9
    elif value.startswith(("data:audio/", "data:video/", "data:;base64,")):
        comma = value.find(",", 0, 128)
        if comma < 0 or not value[:comma].endswith(";base64"):
            raise ModelFailure("unsupported_modality")
        start = comma + 1
    else:
        raise ModelFailure("media_source_unavailable")
    if len(value) - start > 4 * math.ceil(cap / 3):
        raise ModelFailure("media_size_limit")
    try:
        size = 0
        with path.open("wb") as handle:
            for offset in range(start, len(value), 65536):
                chunk = base64.b64decode(value[offset:offset+65536], validate=True)
                size += len(chunk)
                if size > cap:
                    raise ModelFailure("media_size_limit")
                handle.write(chunk)
        checked_size(path, cap)
    except (ValueError, binascii.Error, OSError):
        raise ModelFailure("media_source_unavailable") from None


async def locate(host, component, directory, cap, progress):
    if not hasattr(host, "media_sources"):
        # Internal abstract hosts can supply an already materialized local file.
        path = Path(await asyncio.wait_for(host.media_file(component), timeout=8))
        checked_size(path, cap)
        return Located(path, "local")
    sources = host.media_sources(component)
    for value in sources:
        if path := local_path(value):
            checked_size(path, cap)
            return Located(path, "local")
    for value in sources:
        if url := qq_url(value):
            progress("input_download", stage="download", source="qq_cdn")
            path = directory / "input"
            await download_attachment(url, path, cap)
            return Located(path, "qq_cdn", url)
    for value in sources:
        if isinstance(value, str) and value.startswith(("base64://", "data:")):
            path = directory / "input"
            await bounded_io(decode_attachment, value, path, cap)
            return Located(path, "inline")
    raise ModelFailure("media_source_unavailable" if sources else "media_input_missing")


def sniff(path):
    try:
        with path.open("rb") as handle:
            head = handle.read(64)
    except OSError:
        raise ModelFailure("media_input_missing") from None
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "mov"
    if head.startswith(b"OggS"):
        return "ogg"
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"#!AMR"):
        return "amr"
    if head.startswith((b"#!SILK_V3", b"\x02#!SILK_V3", b"\x03#!SILK_V3")):
        return "silk"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return "avi"
    if head.startswith(b"ID3"):
        return "mp3"
    if len(head) > 2 and head[0] == 0xff and head[1] & 0xe0 == 0xe0:
        return "aac" if head[1] & 0xf6 == 0xf0 else "mp3"
    raise ModelFailure("unsupported_modality")


def wav_info(path):
    try:
        with wave.open(str(path), "rb") as handle:
            frames, rate = handle.getnframes(), handle.getframerate()
            channels, width = handle.getnchannels(), handle.getsampwidth()
            if not frames or not 0 < rate <= 192000 or not 0 < channels <= 8 or not 0 < width <= 4:
                raise ValueError
            if frames * channels * width > path.stat().st_size:
                raise ValueError
            handle.setpos(frames - 1)
            if len(handle.readframes(1)) != channels * width:
                raise ValueError
            return Inspection("wav", frames / rate, audio=True, sample_rate=rate, channels=channels,
                              audio_seconds=frames / rate)
    except (wave.Error, OSError, ValueError, EOFError, OverflowError):
        raise ModelFailure("unsupported_modality") from None


def check_silk_packets(path, maximum):
    """Bound SDK decoding with the actual SILK packet framing (20–100ms/packet).

    The final decoded WAV duration is independently verified. No new decoder
    dependencies: AstrBot already supports Tencent SILK.
    """
    try:
        with path.open("rb") as handle:
            if handle.read(1) not in (b"\x02", b"\x03"):
                handle.seek(0)
            if handle.read(9) != b"#!SILK_V3":
                raise ValueError
            frames = 0
            while size := handle.read(2):
                if len(size) != 2:
                    raise ValueError
                length = int.from_bytes(size, "little", signed=True)
                if length == -1 and not handle.read(1):
                    break
                if not 0 <= length <= 4096 or len(handle.read(length)) != length:
                    raise ValueError
                frames += 1
                if frames > maximum * 50 + 2:
                    raise ModelFailure("media_duration_limit")
            if frames == 0:
                raise ValueError
    except (OSError, ValueError):
        raise ModelFailure("media_conversion_failed") from None


async def process(executable, args, timeout, *, capture=False):
    program = tool_path(executable)
    if not program:
        raise ModelFailure("media_converter_missing")
    try:
        child = await asyncio.create_subprocess_exec(
            program, *args, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except (OSError, NotImplementedError):
        raise ModelFailure("media_converter_missing") from None

    async def collect():
        raw = bytearray()
        if capture:
            while block := await child.stdout.read(8192):
                raw.extend(block)
                if len(raw) > 65536:
                    raise ModelFailure("media_conversion_failed")
        if await child.wait():
            raise ModelFailure("media_conversion_failed")
        return bytes(raw)

    try:
        return await asyncio.wait_for(collect(), timeout=timeout)
    except asyncio.TimeoutError:
        raise ModelFailure("media_conversion_failed") from None
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            # Drain the pipe after cancellation or a capped probe result.
            await child.communicate()


def input_options(demuxer):
    # Use only known local demuxers, not playlists or autodetected protocols.
    opts = ["-protocol_whitelist", "file,pipe", "-f", demuxer]
    if demuxer == "mov":
        opts += ["-enable_drefs", "0"]
    return opts


async def inspect_media(path, kind):
    demuxer = sniff(path)
    if demuxer == "wav" and kind == "audio":
        return wav_info(path)
    if kind == "video" and demuxer not in ("mov", "matroska", "avi"):
        raise ModelFailure("unsupported_modality")
    if demuxer == "silk":
        raise ModelFailure("media_conversion_failed")
    raw = await process("ffprobe", [
        "-v", "error", *input_options(demuxer),
        "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels,duration",
        "-of", "json", "-i", str(path),
    ], 8, capture=True)
    try:
        value = json.loads(raw)
        seconds = float(value["format"]["duration"])
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError
        streams = value["streams"]
        audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
        video = next((s for s in streams if s.get("codec_type") == "video"), {})
        if kind == "audio" and not audio or kind == "video" and not video:
            raise ValueError
        width, height = int(video.get("width", 0)), int(video.get("height", 0))
        rate, channels = int(audio.get("sample_rate", 0)), int(audio.get("channels", 0))
        if video and not (0 < width <= 8192 and 0 < height <= 8192 and width * height <= 33554432):
            raise ValueError
        if audio and not (0 < rate <= 192000 and 0 < channels <= 8):
            raise ValueError
        def track_seconds(stream):
            try:
                value = float(stream.get("duration", 0))
                return value if math.isfinite(value) and value > 0 else 0
            except (TypeError, ValueError, OverflowError):
                return 0
        return Inspection(demuxer, seconds, width, height, bool(audio), video.get("codec_name", ""),
                          rate, channels, track_seconds(audio), track_seconds(video))
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise ModelFailure("unsupported_modality") from None


def require_duration(info, maximum):
    if math.ceil(info.seconds) > maximum:
        raise ModelFailure("media_duration_limit")


def read_inline(path):
    try:
        with path.open("rb") as handle:
            data = handle.read(INLINE_BYTES + 1)
    except OSError:
        raise ModelFailure("media_input_missing") from None
    if not data or len(data) > INLINE_BYTES:
        raise ModelFailure("media_size_limit")
    return data


async def convert_audio(source, info, output):
    await process("ffmpeg", [
        "-v", "error", "-nostdin", "-y", "-threads", "2", *input_options(info.demuxer),
        "-i", str(source), "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
        "-fs", str(INLINE_BYTES), str(output),
    ], 45)
    checked_size(output, INLINE_BYTES)
    converted = wav_info(output)
    if abs(converted.seconds - info.seconds) > 0.35:
        raise ModelFailure("media_conversion_failed")
    return converted


async def compress_video(source, info, directory, resolution):
    # Preserve aspect ratio without upscaling, including portrait videos.
    portrait = info.height > info.width
    long_edge = int(resolution * 16 / 9) // 2 * 2
    width = max(2, min(info.width, resolution if portrait else long_edge) // 2 * 2)
    height = max(2, min(info.height, long_edge if portrait else resolution) // 2 * 2)
    output = directory / "prepared.mp4"
    # One bounded lower-bitrate retry is purely local and never creates
    # another paid request. -fs controls disk size; duration validation catches
    # truncation rather than presenting a partial video as a complete one.
    for fraction in (0.84, 0.64):
        bitrate = max(65000, int(INLINE_BYTES * 8 * fraction / max(1, info.seconds)) -
                      (64000 if info.audio else 0))
        await process("ffmpeg", [
            "-v", "error", "-nostdin", "-y", "-threads", "2", "-filter_threads", "1",
            *input_options(info.demuxer), "-i", str(source),
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-vf", f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,fps=8",
            "-threads", "2", "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-b:v", str(bitrate), "-maxrate", str(bitrate), "-bufsize", str(bitrate * 2),
            "-c:a", "aac", "-ac", "1", "-b:a", "64k", "-movflags", "+faststart",
            "-fs", str(INLINE_BYTES), str(output),
        ], 90)
        try:
            checked_size(output, INLINE_BYTES)
            converted = await inspect_media(output, "video")
            tracks_complete = all(not source or (result and abs(result - source) <= 0.35)
                                  for source, result in ((info.audio_seconds, converted.audio_seconds),
                                                         (info.video_seconds, converted.video_seconds)))
            if (abs(converted.seconds - info.seconds) <= 0.35 and (not info.audio or converted.audio)
                    and tracks_complete
                    and converted.width <= width and converted.height <= height):
                return output, converted
        except ModelFailure:
            pass
    raise ModelFailure("media_conversion_failed")


async def prepare(host, component, kind, settings, directory, progress):
    cap = settings["video_max_mb"] * MIB if kind == "video" else AUDIO_SOURCE_BYTES
    maximum = settings["video_max_seconds"] if kind == "video" else min(120, settings.get("audio_max_seconds", 60))
    located = await locate(host, component, directory, cap, progress)
    path = located.path
    raw_size = checked_size(path, cap)
    progress("input_resolved", stage="prepare", source=located.source, raw_bytes=raw_size,
             media_type=kind, limit_bytes=cap)
    if kind == "audio" and sniff(path) == "silk":
        check_silk_packets(path, maximum)
        if not hasattr(host, "decode_silk"):
            raise ModelFailure("media_converter_missing")
        progress("input_converting", stage="convert", media_type=kind, source="silk")
        output = directory / "decoded.wav"
        await host.decode_silk(path, output)
        checked_size(output, AUDIO_SOURCE_BYTES)
        path = output
    info = await inspect_media(path, kind)
    require_duration(info, maximum)
    progress("input_inspected", stage="probe", media_type=kind, seconds=round(info.seconds, 3),
             audio_track=info.audio)
    if kind == "video":
        compatible = info.demuxer == "mov" and info.video_codec in ("h264", "hevc")
        if compatible and located.url and settings["video_prefer_url"]:
            progress("input_ready", stage="prepare", source="validated_url", raw_bytes=raw_size,
                     seconds=round(info.seconds, 3))
            return Prepared(path, "video/mp4", math.ceil(info.seconds), raw_size, url=located.url)
        if compatible and raw_size <= INLINE_BYTES:
            mime = "video/mp4"
        else:
            if not settings["video_compress"]:
                raise ModelFailure("media_size_limit" if raw_size > INLINE_BYTES else "unsupported_modality")
            progress("input_converting", stage="convert", raw_bytes=raw_size, media_type=kind)
            path, converted = await compress_video(path, info, directory, settings["video_resolution"])
            data = await bounded_io(read_inline, path)
            progress("input_ready", stage="convert", source="compressed", raw_bytes=raw_size,
                     prepared_bytes=len(data), seconds=round(converted.seconds, 3), audio_track=converted.audio)
            return Prepared(path, "video/mp4", math.ceil(info.seconds), raw_size, data, compressed=True)
    else:
        if info.demuxer in ("wav", "mp3") and checked_size(path, AUDIO_SOURCE_BYTES) <= INLINE_BYTES:
            mime = "audio/wav" if info.demuxer == "wav" else "audio/mpeg"
        else:
            progress("input_converting", stage="convert", raw_bytes=raw_size, media_type=kind)
            output = directory / "prepared.wav"
            await convert_audio(path, info, output)
            path = output
            mime = "audio/wav"
    data = await bounded_io(read_inline, path)
    progress("input_ready", stage="prepare", source="inline", raw_bytes=raw_size,
             prepared_bytes=len(data), seconds=round(info.seconds, 3))
    return Prepared(path, mime, math.ceil(info.seconds), raw_size, data, compressed=path != located.path)
