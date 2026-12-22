"""Downloading a video and pulling out what the AI needs: still frames and speech."""
import asyncio
import json
import logging
import shlex
from pathlib import Path

import httpx

from . import config

log = logging.getLogger("cashdrop.video")
MAX_FRAMES = 20


async def download(url: str, dest: Path) -> None:
    size = 0
    async with httpx.AsyncClient(timeout=20, follow_redirects=True) as http:
        async with http.stream("GET", url) as r:
            r.raise_for_status()
            with dest.open("wb") as f:
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > config.MAX_VIDEO_BYTES:
                        raise ValueError("video is too large")
                    f.write(chunk)


async def _run(*cmd: str, timeout: float) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
        raise
    if proc.returncode:
        raise ValueError(f"could not read video: {err.decode(errors='replace')[-300:]}")
    return out


async def download_with_tool(permalink: str, dest: Path) -> bool:
    """Try the configured downloader. False if there isn't one or it didn't produce a file."""
    if not config.DOWNLOADER or not permalink.startswith("https://www.instagram.com/"):
        return False
    # Split first, then fill in, so a link can never add arguments or shell syntax.
    cmd = [a.replace("{url}", permalink).replace("{out}", str(dest)) for a in shlex.split(config.DOWNLOADER)]
    try:
        await _run(*cmd, timeout=30)
    except Exception as e:
        log.warning("downloader failed: %r", e)
        return False
    return dest.exists() and dest.stat().st_size > 0


async def extract_frames(video: Path, out_dir: Path) -> list[Path]:
    """Evenly spaced stills across the whole video, large enough to read street signs."""
    probe = await _run(
        "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(video), timeout=10
    )
    duration = float(json.loads(probe).get("format", {}).get("duration") or 0)
    count = min(MAX_FRAMES, max(4, int(duration))) if duration else 1
    # Seek per frame instead of decoding everything: fast even for long videos.
    paths = [out_dir / f"frame_{i:02d}.jpg" for i in range(count)]
    slots = asyncio.Semaphore(4)

    async def grab(i: int, path: Path) -> None:
        async with slots:
            await _run(
                "ffmpeg", "-v", "error", "-y", "-ss", f"{duration * (i + 0.5) / count:.2f}", "-i", str(video),
                "-frames:v", "1", "-vf", "scale=1280:1280:force_original_aspect_ratio=decrease",
                "-q:v", "4", str(path), timeout=20,
            )

    results = await asyncio.gather(*(grab(i, p) for i, p in enumerate(paths)), return_exceptions=True)
    frames = [p for p in paths if p.exists() and p.stat().st_size]
    if not frames:
        raise next((r for r in results if isinstance(r, Exception)), ValueError("video has no frames"))
    return frames


_whisper = None


def _transcribe(video: Path) -> str:
    global _whisper
    from faster_whisper import WhisperModel

    if _whisper is None:
        _whisper = WhisperModel("base", device="cpu", compute_type="int8")
    segments, _ = _whisper.transcribe(str(video), vad_filter=True)
    return " ".join(s.text.strip() for s in segments)


async def transcribe(video: Path) -> str:
    """What is said in the video, or '' if speech recognition isn't installed or fails."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(_transcribe, video), 20)
    except ImportError:
        return ""
    except Exception as e:
        log.warning("transcription skipped: %r", e)
        return ""
