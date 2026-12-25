"""One camera socket shared by live video, health and torch control."""

import asyncio
from base64 import b64encode
import contextlib
from datetime import datetime, timezone
from io import BytesIO
import json
import logging
from struct import Struct
import time

from .util import open_camera

_LOGGER = logging.getLogger(__name__)
_FRAME_STALE_SECONDS = 8
_MAX_PART_BYTES = 2 * 1024 * 1024
PCM_HEADER = Struct("!III")


def valid_pcm(rate, channels, size):
    return 8000 <= rate <= 48000 and channels in (1, 2) and 0 < size <= 65536 and size % (2 * channels) == 0


class LegacyCamStreamHub:
    """Own the upstream connection and fan frames out to HA consumers."""

    def __init__(self, hass, ip, token, *, show_timestamp=False):
        self.hass = hass
        self.ip = ip
        self.token = token
        self.show_timestamp = show_timestamp
        self.rotation = 0
        self.live_max_resolution = None
        self.motion_detected = False
        self.live_overlays = frozenset()
        self.recording_overlays = frozenset()
        self.detections = {}
        self.detections_at = 0
        self.detection_observers = set()
        self.status = {}
        self._task = None
        self._writer = None
        self._control = False
        self._flash_lock = asyncio.Lock()
        self._flash_reply = None
        self._subscribers = set()
        self._raw_subscribers = set()
        self._recording_subscribers = set()
        self.audio_listeners = set()
        self._latest_frame = None
        self._latest_display_frame = None
        self._latest_recording_frame = None
        self._last_frame_at = None
        self._online = False
        self.connection_generation = 0
        self.health_known = False
        self._state_callback = None

    def set_state_callback(self, callback):
        self._state_callback = callback

    @property
    def connected(self):
        return self._online

    @property
    def controls_available(self):
        return self._control and self.status.get("flash_available", False)

    @property
    def audio_available(self):
        return (self.connected and self._control and self.status.get("microphone_enabled") is True
                and self.status.get("microphone_available") is True)

    def _publish_audio(self, rate, channels, samples):
        if self.audio_available and self.audio_listeners:
            packet = {"rate": rate, "channels": channels, "pcm": b64encode(samples).decode("ascii")}
            for listener in tuple(self.audio_listeners):
                listener(packet)

    def _close_audio(self):
        for listener in tuple(self.audio_listeners):
            listener({"closed": True})
        self.audio_listeners.clear()

    def _fresh_frame(self, *, raw=False, recording=False):
        if (age := self.frame_age) is None or age >= _FRAME_STALE_SECONDS:
            return None
        if raw:
            return self._latest_frame
        return self._latest_recording_frame if recording else self._latest_display_frame

    @property
    def frame_age(self):
        if self._last_frame_at is None:
            return None
        return time.monotonic() - self._last_frame_at

    async def async_start(self):
        if self._task is None:
            self._task = self.hass.async_create_background_task(
                self._run(), f"LegacyCam stream {self.ip}"
            )

    async def async_stop(self):
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._subscribers.clear()
        self._raw_subscribers.clear()
        self._recording_subscribers.clear()
        self._close_audio()

    def subscribe(self, *, raw=False, recording=False):
        queue = asyncio.Queue(maxsize=1)
        subscribers = self._raw_subscribers if raw else (self._recording_subscribers if recording else self._subscribers)
        subscribers.add(queue)
        if (frame := self._fresh_frame(raw=raw, recording=recording)) is not None:
            queue.put_nowait(frame)
        return queue

    def unsubscribe(self, queue):
        self._subscribers.discard(queue)
        self._raw_subscribers.discard(queue)
        self._recording_subscribers.discard(queue)

    async def async_get_frame(self, timeout=15):
        if (frame := self._fresh_frame()) is not None:
            return frame
        queue = self.subscribe()
        try:
            async with asyncio.timeout(timeout):
                while (frame := await queue.get()) is None:
                    pass
                return frame
        finally:
            self.unsubscribe(queue)

    async def async_set_flash(self, enabled):
        async with self._flash_lock:
            writer = self._writer
            if writer is None or not self.controls_available:
                raise ConnectionError("The camera's torch is unavailable")

            reply = asyncio.get_running_loop().create_future()
            self._flash_reply = reply
            try:
                async with asyncio.timeout(6):
                    writer.write(b"flash 1\n" if enabled else b"flash 0\n")
                    await writer.drain()
                    status = await reply
            except (OSError, TimeoutError, asyncio.CancelledError):
                # Any late acknowledgement belongs to this socket.
                writer.close()
                raise
            finally:
                self._flash_reply = None

            if status.get("flash_error") or status.get("flash") != enabled:
                raise ConnectionError(status.get("flash_error") or "Torch state did not change")

    async def _run(self):
        retry_delay = 1
        last_error = None

        while True:
            writer = None
            try:
                async with asyncio.timeout(6):
                    reader, writer = await open_camera(self.ip, self.token, "/stream", upgrade=True)
                    response = (await reader.readline()).split(maxsplit=2)
                    headers = await _read_headers(reader)

                code = response[1] if len(response) > 1 else b""
                self._control = code == b"101" and headers.get(b"upgrade") == b"legacycam/1"
                legacy = (
                    code == b"200" and not self.token
                    and headers.get(b"content-type", b"").startswith(b"multipart/x-mixed-replace")
                )
                if not (self._control or legacy):
                    raise ConnectionError(f"Unexpected camera response ({code.decode('ascii', 'replace')})")

                self._writer = writer
                opened_at = time.monotonic()
                while True:
                    async with asyncio.timeout(9):
                        content_type, payload = await _read_part(reader)
                    if content_type == b"image/jpeg":
                        await self._publish_frame(payload)
                    elif self._control and content_type == b"application/json":
                        self._publish_status(payload, opened_at)
                    elif self._control and content_type == b"application/x-legacycam-pcm" and len(payload) >= PCM_HEADER.size:
                        rate, channels, size = PCM_HEADER.unpack_from(payload)
                        if size == len(payload) - PCM_HEADER.size and valid_pcm(rate, channels, size):
                            self._publish_audio(rate, channels, payload[PCM_HEADER.size:])
                    last_error = None
                    retry_delay = 1
            except (OSError, ValueError, asyncio.IncompleteReadError, TimeoutError) as err:
                message = str(err) or type(err).__name__
                if message != last_error:
                    _LOGGER.warning("LegacyCam %s stream disconnected (%s)", self.ip, message)
                    last_error = message
            finally:
                self._writer = None
                self._control = False
                self.health_known = True
                self.status = {}
                self._last_frame_at = None
                self._latest_frame = None
                self._latest_display_frame = None
                self._set_online(False)
                if self._flash_reply is not None and not self._flash_reply.done():
                    self._flash_reply.set_exception(ConnectionError("Camera disconnected"))
                if self._state_callback:
                    self._state_callback()
                if writer is not None:
                    writer.close()
                    with contextlib.suppress(OSError):
                        await writer.wait_closed()

            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, 30)

    def _set_online(self, online):
        if online == self._online:
            return
        self._online = online
        self.connection_generation += 1
        if not online:
            self._close_audio()
            self.motion_detected = False
            self._fan_out(self._subscribers, None)
            self._fan_out(self._raw_subscribers, None)
            self._fan_out(self._recording_subscribers, None)
            self.detections.clear()
            self.detections_at = 0
        if self._state_callback:
            self._state_callback()

    async def _publish_frame(self, frame):
        if not frame.startswith(b"\xff\xd8") or not frame.endswith(b"\xff\xd9"):
            raise ValueError("Invalid JPEG part")
        received_at = time.monotonic()
        orientation = self.rotation, self.show_timestamp, self.live_overlays, self.recording_overlays, self.live_max_resolution
        live = self._active_overlays(self.live_overlays)
        recording = self._active_overlays(self.recording_overlays)
        rendered, recorded = await self._render_variants(frame, self.rotation, live, recording)
        self.health_known = True
        self._latest_frame = frame
        self._last_frame_at = received_at
        self._set_online(True)
        if orientation == (self.rotation, self.show_timestamp, self.live_overlays, self.recording_overlays, self.live_max_resolution):
            self._latest_display_frame = rendered
            self._latest_recording_frame = recorded
            self._fan_out(self._subscribers, rendered)
            self._fan_out(self._recording_subscribers, recorded)
        self._fan_out(self._raw_subscribers, frame)

    def set_detections(self, detections, captured=0, samples=()):
        """Notify subscribers only when the detector counts or availability change."""
        previous_counts = self.detection_counts()
        self.detections = detections
        self.detections_at = captured
        for observer in self.detection_observers:
            observer(detections, samples, captured)
        if self._state_callback and previous_counts != self.detection_counts():
            self._state_callback()

    def detection_counts(self):
        if not self.connected:
            return {}
        return {kind: len(boxes) for kind, boxes in self.detections.items()}

    def _active_overlays(self, enabled):
        boxes = ()
        if time.monotonic() - self.detections_at < 2.5:
            boxes = tuple((kind, box) for kind in sorted(enabled) for box in self.detections.get(kind, ()))
        return self.motion_detected and "motion" in enabled, boxes

    async def _render_variants(self, frame, rotation, live, recording):
        timestamp = None
        if self.show_timestamp:
            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        if not rotation and not timestamp and not any(live) and not any(recording) and not self.live_max_resolution:
            return frame, frame
        return await self.hass.async_add_executor_job(
            _render_variants, frame, rotation, timestamp, live, recording, self.live_max_resolution,
        )

    def set_orientation(self, rotation, show_timestamp):
        if (rotation, show_timestamp) != (self.rotation, self.show_timestamp):
            self._latest_display_frame = self._latest_recording_frame = None
        self.rotation = rotation
        self.show_timestamp = show_timestamp

    def set_live_resolution(self, value):
        if value != self.live_max_resolution:
            self._latest_display_frame = None
            self.live_max_resolution = value

    def set_overlays(self, live, recording):
        if (live, recording) != (self.live_overlays, self.recording_overlays):
            self._latest_display_frame = self._latest_recording_frame = None
        self.live_overlays, self.recording_overlays = live, recording

    async def async_render_frame(self, frame, rotation):
        overlays = self._active_overlays(self.live_overlays)
        if rotation != self.rotation:
            overlays = overlays[0], ()
        rendered, _ = await self._render_variants(frame, rotation, overlays, overlays)
        return rendered

    def _publish_status(self, payload, opened_at):
        status = json.loads(payload)
        if not isinstance(status, dict):
            raise ValueError("Invalid camera status")
        if status.pop("flash_result", False):
            if self._flash_reply is not None and not self._flash_reply.done():
                self._flash_reply.set_result(status)
        self.status = status
        if self.audio_listeners and not self.audio_available:
            self._close_audio()
        if status.get("camera_running") is False or time.monotonic() - opened_at >= _FRAME_STALE_SECONDS:
            self.health_known = True
        self._set_online(self._fresh_frame(raw=True) is not None)
        if self._state_callback:
            self._state_callback()

    @staticmethod
    def _fan_out(subscribers, frame):
        for queue in subscribers:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(frame)


def _render_variants(frame, rotation, timestamp, live, recording, live_resolution=None):
    rendered = _render_frame(frame, rotation, timestamp, *live, max_resolution=live_resolution)
    if live == recording and not live_resolution:
        return rendered, rendered
    return rendered, _render_frame(frame, rotation, timestamp, *recording)


def _render_frame(frame, rotation, timestamp, motion, boxes=(), *, max_resolution=None):
    from PIL import Image, ImageDraw, ImageFont

    decorate = rotation or timestamp or motion or boxes
    if not decorate and not max_resolution:
        return frame

    with Image.open(BytesIO(frame)) as image:
        limit = int(max_resolution.removesuffix("p")) if max_resolution else min(image.size)
        if not decorate and min(image.size) <= limit:
            return frame
        rgb = image.convert("RGB")
        if min(rgb.size) > limit:
            factor = limit / min(rgb.size)
            rgb = rgb.resize(tuple(round(length * factor) for length in rgb.size), Image.Resampling.LANCZOS)
        line = max(2, min(rgb.size) // 95)
        if rotation:
            rgb = rgb.transpose({
                90: Image.Transpose.ROTATE_270,
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_90,
            }[rotation])
        draw = ImageDraw.Draw(rgb)
        for kind, (x1, y1, x2, y2) in boxes:
            draw.rectangle(
                (round(x1 * (rgb.width - 1)), round(y1 * (rgb.height - 1)),
                 round(x2 * (rgb.width - 1)), round(y2 * (rgb.height - 1))),
                outline="#4bdcff" if kind == "faces" else "#52df81", width=line,
            )
        if motion:
            draw.rectangle((0, 0, rgb.width - 1, rgb.height - 1), outline="#d4a017", width=line)
        if timestamp:
            size = max(2, min(22, rgb.width // 32, rgb.height // 4))
            margin = max(line + 2, size // 3)
            draw.text(
                (rgb.width - margin, rgb.height - margin), timestamp,
                font=ImageFont.load_default(size=size), anchor="rb", fill="white",
                stroke_width=1, stroke_fill="black",
            )
        output = BytesIO()
        rgb.save(output, "JPEG", quality=90)
        return output.getvalue()


async def _read_headers(reader):
    headers = {}
    for _ in range(32):
        line = await reader.readline()
        if line == b"\r\n":
            return headers
        name, separator, value = line.partition(b":")
        if not separator:
            raise ValueError("Invalid camera headers")
        headers[name.lower()] = value.strip()
    raise ValueError("Too many camera headers")


async def _read_part(reader):
    if await reader.readline() != b"--frame\r\n":
        raise ValueError("Invalid frame boundary")
    headers = await _read_headers(reader)
    size = int(headers.get(b"content-length", b"0"))
    if not 0 < size <= _MAX_PART_BYTES:
        raise ValueError("Invalid frame length")
    payload = await reader.readexactly(size)
    if await reader.readexactly(2) != b"\r\n":
        raise ValueError("Invalid frame ending")
    return headers.get(b"content-type"), payload
