"""Offline, opt-in timing of actual pinned PATH tools. No network or provider calls."""
import asyncio
import hashlib
import json
import subprocess
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import Mock, patch

from astrbot_plugin_fiyu_core.core import dependencies as deps, media_input
from astrbot_plugin_fiyu_core.core.config import ConfigStore
from test_v030_media import sound


async def measure(label, operation):
    main = threading.get_ident()
    samples = []
    ticks = [perf_counter()]

    async def heartbeat():
        while True:
            await asyncio.sleep(0.01)
            ticks.append(perf_counter())

    def timed(kind, fn):
        def run(*args, **kwargs):
            if kind == "version" and args[0][-1] != "-version":
                return fn(*args, **kwargs)
            path = {"hash": lambda: args[0].name, "version": lambda: args[0][0],
                    "verify": lambda: args[0]}[kind]()
            start = perf_counter()
            result = fn(*args, **kwargs)
            samples.append((kind, Path(path).stem, (perf_counter()-start)*1000,
                            threading.get_ident() == main))
            return result
        return run

    verify = timed("verify", deps.tool_path)
    with patch.object(hashlib, "file_digest", timed("hash", hashlib.file_digest)), \
            patch.object(subprocess, "run", timed("version", subprocess.run)), \
            patch.object(deps, "tool_path", verify), patch.object(media_input, "tool_path", verify):
        pulse = asyncio.create_task(heartbeat())
        await asyncio.sleep(0)
        start = perf_counter()
        try:
            result = await operation()
            stop = perf_counter()
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)
    ticks.append(stop)
    print(json.dumps(dict(label=label, wall=(stop-start)*1000, ticks=len(ticks)-2,
                          gap=max(b-a for a, b in zip(ticks, ticks[1:]))*1000, samples=samples)))
    return result


async def run(root):
    cfg = ConfigStore(root)
    manager = deps.DependencyManager(root, cfg, Mock())
    for i in range(6):
        status = await measure("status"+str(i), lambda: asyncio.to_thread(manager.status))
        assert status["ffmpeg"] and status["ffprobe"] and status["source"] == "system"

    # Generate fixtures outside the measured calls with the verified executable.
    program = await asyncio.to_thread(deps.tool_path, "ffmpeg")
    wav, ogg, video = (root / name for name in ("source.wav", "source.ogg", "source.mp4"))
    wav.write_bytes(sound())
    for command in (["-i", str(wav), "-c:a", "libopus", str(ogg)],
                    ["-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12", "-i", str(wav),
                     "-t", "1", "-threads", "1", "-c:v", "libx264", "-c:a", "aac", str(video)]):
        await asyncio.to_thread(subprocess.run, [program, "-v", "error", *command],
                                check=True, timeout=20)
    host = SimpleNamespace(media_sources=lambda p: (str(p),), media_roots=lambda _: (root,))
    settings = cfg.snapshot()["media"]["omni"]
    for src, kind in ((wav, "audio"), (ogg, "audio"), (video, "video")):
        work = root / src.suffix[1:]
        work.mkdir()
        result = await measure(work.name, lambda: media_input.prepare(
            host, src, kind, settings, work, Mock()))
        assert result.data and result.compressed == (src == ogg)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        asyncio.run(run(Path(directory)))
