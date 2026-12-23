"""Write completed recording segments and look them up by time range."""

import asyncio
import contextlib
import csv
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import time
from uuid import uuid4

CLIP_NAME = re.compile(r"legacycam_(\d{8}_\d{6})(?:_[0-9a-f]{12})?\.mp4")


def recording_root(config_dir, configured):
    return (Path(config_dir) / Path(configured).expanduser()).resolve()


def is_public_root(config_dir, path):
    return path.is_relative_to((Path(config_dir) / "www").resolve())


def clip_path(root, filename):
    if CLIP_NAME.fullmatch(filename):
        clip = root / filename
        if not clip.is_symlink() and clip.is_file():
            return clip
    return None


def list_clips(root, start, end, legacy=False):
    """Return clips that overlap the requested interval, newest first."""
    clips = []
    for path in root.glob("legacycam_*.mp4"):
        match = CLIP_NAME.fullmatch(path.name)
        if not match or path.is_symlink():
            continue
        try:
            recorded = datetime.strptime(match[1], "%Y%m%d_%H%M%S")
            start_time = (recorded if legacy else recorded.replace(tzinfo=timezone.utc)).timestamp()
            stat = path.stat()
        except (ValueError, OSError):
            continue
        end_time = max(start_time, stat.st_mtime)
        if start_time <= end and end_time >= start:
            clips.append({
                "name": path.name,
                "start": start_time,
                "end": end_time,
                "size": stat.st_size,
            })
    return sorted(clips, key=lambda clip: (clip["start"], clip["name"]), reverse=True)


def prune_clips(root, retention_hours):
    cutoff = time.time() - retention_hours * 3600
    for path in root.glob("legacycam_*.mp4"):
        if CLIP_NAME.fullmatch(path.name) and not path.is_symlink():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
    for path in root.glob("legacycam_*.mp4.part"):
        if CLIP_NAME.fullmatch(path.name.removesuffix(".part")) and not path.is_symlink():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < min(cutoff, time.time() - 3600):
                    path.unlink()


async def _publish_segments(hass, process, root, suffix):
    while line := await process.stdout.readline():
        filename, *_ = next(csv.reader([line.decode("ascii")]))
        name = Path(filename).name
        if name.endswith(suffix) and CLIP_NAME.fullmatch(name.removesuffix(".part")):
            await hass.async_add_executor_job(
                (root / name).replace, root / name.removesuffix(".part")
            )


async def _stop_process(process):
    process.stdin.close()
    try:
        await asyncio.wait_for(process.wait(), timeout=8)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()


def _scale_args(max_resolution):
    """Cap the shorter side for both portrait and landscape H.264 recordings."""
    if max_resolution is None:
        return []
    limit = int(max_resolution.removesuffix("p"))
    # Bound only the shorter side. FFmpeg fits the other side and keeps both even.
    return ["-vf", (
        f"scale=w='if(lt(iw,ih),min(iw,{limit}),iw)'"
        f":h='if(lt(iw,ih),ih,min(ih,{limit}))'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2"
    )]


async def record_stream(hass, frames, root, ffmpeg, segment_seconds, started, *, max_resolution=None):
    """Record one continuous stretch of frames, closing the file on disconnect."""
    frame = await frames.get()
    while frame is None:
        frame = await frames.get()

    await hass.async_add_executor_job(root.mkdir, 0o700, True, True)
    suffix = f"_{uuid4().hex[:12]}.mp4.part"
    output = root / f"legacycam_%Y%m%d_%H%M%S{suffix}"
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-use_wallclock_as_timestamps", "1", "-probesize", "32", "-analyzeduration", "1",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", "5", "-i", "pipe:0",
        "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        *_scale_args(max_resolution),
        "-fps_mode", "vfr", "-g", str(segment_seconds * 5),
        "-force_key_frames", f"expr:gte(t,n_forced*{segment_seconds})",
        "-f", "segment", "-segment_time", str(segment_seconds),
        "-segment_format", "mp4", "-segment_format_options", "movflags=+faststart",
        "-segment_list", "pipe:1", "-segment_list_type", "csv",
        "-reset_timestamps", "1", "-strftime", "1", str(output),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, "TZ": "UTC"},
    ))
    process = None
    publisher = None
    try:
        process = await asyncio.shield(spawn)
        publisher = asyncio.create_task(_publish_segments(hass, process, root, suffix))
        started()
        next_frame_at = 0
        while frame is not None:
            now = time.monotonic()
            if now >= next_frame_at:
                next_frame_at = now + 0.19
                if publisher.done():
                    await publisher
                    raise RuntimeError("FFmpeg closed its recording output")
                process.stdin.write(frame)
                await asyncio.wait_for(process.stdin.drain(), timeout=10)
            try:
                frame = await asyncio.wait_for(frames.get(), timeout=10)
            except TimeoutError:
                break
    finally:
        if process is None:
            with contextlib.suppress(OSError):
                process = await spawn
        if process is not None:
            await _stop_process(process)
        if publisher is not None:
            await publisher

    if process.returncode:
        raise RuntimeError(f"FFmpeg exited with status {process.returncode}")
