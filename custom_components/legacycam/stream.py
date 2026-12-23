"""One camera socket shared by live video, health and torch control."""

import asyncio
import contextlib
from datetime import datetime, timezone
from io import BytesIO
import json
import logging
import time

from .util import open_camera

_LOGGER = logging.getLogger(__name__)
_FRAME_STALE_SECONDS = 8
_MAX_PART_BYTES = 2 * 1024 * 1024


class LegacyCamStreamHub:
    """Own the upstream connection and fan frames out to HA consumers."""

    def __init__(self, hass, ip, token, *, show_timestamp=False):
        self.hass = hass
        self.ip = ip
        self.token = token
        self.show_timestamp = show_timestamp
        self.rotation = 0
        self.motion_detected = False
        self.status = {}
        self._task = None
        self._writer = None
        self._control = False
        self._flash_lock = asyncio.Lock()
        self._flash_reply = None
        self._subscribers = set()
        self._raw_subscribers = set()
        self._latest_frame = None
        self._latest_display_frame = None
        self._last_frame_at = None
        self._online = False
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

    def _fresh_frame(self, *, raw=False):
        if (age := self.frame_age) is None or age >= _FRAME_STALE_SECONDS:
            return None
        return self._latest_frame if raw else self._latest_display_frame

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

    def subscribe(self, *, raw=False):
        queue = asyncio.Queue(maxsize=1)
        subscribers = self._raw_subscribers if raw else self._subscribers
        subscribers.add(queue)
        if (frame := self._fresh_frame(raw=raw)) is not None:
            queue.put_nowait(frame)
        return queue

    def unsubscribe(self, queue):
        self._subscribers.discard(queue)
        self._raw_subscribers.discard(queue)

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
        if not online:
            self.motion_detected = False
            self._fan_out(self._subscribers, None)
            self._fan_out(self._raw_subscribers, None)
        if self._state_callback:
            self._state_callback()

    async def _publish_frame(self, frame):
        if not frame.startswith(b"\xff\xd8") or not frame.endswith(b"\xff\xd9"):
            raise ValueError("Invalid JPEG part")
        received_at = time.monotonic()
        orientation = self.rotation, self.show_timestamp
        rendered = await self.async_render_frame(frame, self.rotation)
        self.health_known = True
        self._latest_frame = frame
        self._last_frame_at = received_at
        self._set_online(True)
        if orientation == (self.rotation, self.show_timestamp):
            self._latest_display_frame = rendered
            self._fan_out(self._subscribers, rendered)
        self._fan_out(self._raw_subscribers, frame)

    def set_orientation(self, rotation, show_timestamp):
        if (rotation, show_timestamp) != (self.rotation, self.show_timestamp):
            self._latest_display_frame = None
        self.rotation = rotation
        self.show_timestamp = show_timestamp

    async def async_render_frame(self, frame, rotation):
        if not rotation and not self.show_timestamp:
            return frame
        timestamp = None
        if self.show_timestamp:
            timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        return await self.hass.async_add_executor_job(
            _render_frame, frame, rotation, timestamp, self.motion_detected,
        )

    def _publish_status(self, payload, opened_at):
        status = json.loads(payload)
        if not isinstance(status, dict):
            raise ValueError("Invalid camera status")
        if status.pop("flash_result", False):
            if self._flash_reply is not None and not self._flash_reply.done():
                self._flash_reply.set_result(status)
        self.status = status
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


def _render_frame(frame, rotation, timestamp, motion):
    from PIL import Image, ImageDraw, ImageFont

    with Image.open(BytesIO(frame)) as image:
        rgb = image.convert("RGB")
        if rotation:
            rgb = rgb.transpose({
                90: Image.Transpose.ROTATE_270,
                180: Image.Transpose.ROTATE_180,
                270: Image.Transpose.ROTATE_90,
            }[rotation])
        if timestamp:
            size = max(2, min(22, rgb.width // 32, rgb.height // 4))
            margin = max(2, size // 3)
            draw = ImageDraw.Draw(rgb)
            font = ImageFont.load_default(size=size)
            position = (rgb.width - margin, rgb.height - margin)
            draw.text(position, timestamp, font=font, anchor="rb", fill="white",
                      stroke_width=1, stroke_fill="black")
            if motion:
                left, top, _, bottom = draw.textbbox(position, timestamp, font=font, anchor="rb")
                radius = max(2, size // 5)
                x, y = left - radius - margin, (top + bottom) // 2
                draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                             fill="#ff3434", outline="black")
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
