"""Write completed recording segments and look them up by time range."""

import asyncio
import contextlib
from datetime import datetime, timezone
from io import BytesIO
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from PIL import Image

from .review import ClipDetections, review_path

CLIP_NAME = re.compile(r"legacycam_(\d{8}_\d{6})(?:_[0-9a-f]{12})?(?P<motion>_●)?(?:_(?P<people>\d{1,2})p(?P<faces>\d{1,2})f)?\.mp4")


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
                "motion": bool(match["motion"]),
                "people": int(match["people"] or 0),
                "faces": int(match["faces"] or 0),
            })
    return sorted(clips, key=lambda clip: (clip["start"], clip["name"]), reverse=True)


def prune_clips(root, retention_hours):
    cutoff = time.time() - retention_hours * 3600
    for path in root.glob("legacycam_*.mp4"):
        if CLIP_NAME.fullmatch(path.name) and not path.is_symlink():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < cutoff:
                    path.unlink()
                    review_path(path).unlink(missing_ok=True)
    for path in root.glob("legacycam_*.review.json*"):
        filename = path.name.split(".review.json")[0] + ".mp4"
        if CLIP_NAME.fullmatch(filename) and not (root / filename).is_file():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < time.time() - 300:
                    path.unlink()
    for path in root.glob("legacycam_*.mp4.part"):
        if CLIP_NAME.fullmatch(path.name.removesuffix(".part")) and not path.is_symlink():
            with contextlib.suppress(FileNotFoundError):
                if path.stat().st_mtime < min(cutoff, time.time() - 3600):
                    path.unlink()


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


def _frame_size(frame):
    with Image.open(BytesIO(frame)) as image:
        return image.size


async def record_stream(
    hass, frames, root, ffmpeg, segment_seconds, started, *,
    max_resolution=None, speed="1x", motion_state=lambda: (False, 0), first_frame=None, detection_observers=None,
):
    """Write one clip and return the first frame of the next clip at a size change."""
    frame = first_frame
    while frame is None:
        frame = await frames.get()

    frame_size = await hass.async_add_executor_job(_frame_size, frame)
    next_clip_frame = None
    motion, initial_motion_sequence = motion_state()
    deadline = time.monotonic() + segment_seconds
    await hass.async_add_executor_job(root.mkdir, 0o700, True, True)
    date = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    stem = f"legacycam_{date}_{uuid4().hex[:12]}"
    partial = root / f"{stem}.mp4.part"
    filters = _scale_args(max_resolution)
    timing = []
    if speed != "1x":
        speed_filter = f"settb=1/1000,setpts=(PTS-STARTPTS)/{float(speed[:-1])}"
        filters = ["-vf", f"{filters[1]},{speed_filter}" if filters else speed_filter]
        timing = ["-enc_time_base", "1:1000"]

    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-use_wallclock_as_timestamps", "1", "-probesize", "32", "-analyzeduration", "1",
        "-f", "image2pipe", "-vcodec", "mjpeg", "-framerate", "5", "-i", "pipe:0",
        "-map", "0:v:0", "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        *filters, *timing, "-fps_mode", "vfr", "-movflags", "+faststart", "-f", "mp4", str(partial),
        stdin=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    ))
    process = None
    sent = False
    detections = ClipDetections()
    observer = detections.observe
    try:
        process = await asyncio.shield(spawn)
        started()
        next_frame_at = 0
        while frame is not None:
            now = time.monotonic()
            if now >= next_frame_at:
                if sent and await hass.async_add_executor_job(_frame_size, frame) != frame_size:
                    next_clip_frame = frame
                    break
                next_frame_at = now + 0.19
                process.stdin.write(frame)
                if not sent and detection_observers is not None:
                    detections.started_at = now
                    detection_observers.add(observer)
                sent = True
                await asyncio.wait_for(process.stdin.drain(), timeout=10)
            try:
                async with asyncio.timeout(min(10, max(0, deadline - time.monotonic()))):
                    frame = await frames.get()
            except TimeoutError:
                break
            if time.monotonic() >= deadline:
                break
    finally:
        if detection_observers is not None:
            detection_observers.discard(observer)
        motion = motion or motion_state()[1] != initial_motion_sequence
        if process is None:
            with contextlib.suppress(OSError):
                process = await spawn
        if process is not None:
            await _stop_process(process)
            if sent and process.returncode == 0:
                marker = "_●" if motion else ""
                clip = root / f"{stem}{marker}{detections.suffix}.mp4"
                await hass.async_add_executor_job(partial.replace, clip)
                await hass.async_add_executor_job(detections.write, clip)
            else:
                await hass.async_add_executor_job(partial.unlink, True)

    if process.returncode:
        raise RuntimeError(f"FFmpeg exited with status {process.returncode}")
    return next_clip_frame
