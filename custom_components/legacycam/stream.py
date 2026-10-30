import asyncio
import logging
import time

import aiohttp
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import ENDPOINT_STREAM
from .util import endpoint_url

_LOGGER = logging.getLogger(__name__)
_FRAME_STALE_SECONDS = 5


class LegacyCamStreamHub:
    """Own one upstream MJPEG connection and fan frames out to HA consumers."""

    def __init__(self, hass, ip):
        self.hass = hass
        self.ip = ip
        self.session = async_get_clientsession(hass)
        self._task = None
        self._subscribers = set()
        self._latest_frame = None
        self._last_frame_at = 0
        self._connected = False
        self._stopping = False
        self._state_callback = None

    def set_state_callback(self, callback):
        self._state_callback = callback

    @property
    def connected(self):
        return self._connected and self.frame_age is not None and self.frame_age < _FRAME_STALE_SECONDS

    @property
    def latest_frame(self):
        if self.frame_age is None or self.frame_age >= _FRAME_STALE_SECONDS:
            return None
        return self._latest_frame

    @property
    def frame_age(self):
        if not self._last_frame_at:
            return None
        return max(0, time.monotonic() - self._last_frame_at)

    async def async_start(self):
        if self._task is None:
            self._stopping = False
            self._task = self.hass.loop.create_task(self._run())

    async def async_stop(self):
        self._stopping = True
        task = self._task
        self._task = None
        self._connected = False
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        for queue in tuple(self._subscribers):
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(None)
        self._subscribers.clear()

    def subscribe(self):
        queue = asyncio.Queue(maxsize=1)
        self._subscribers.add(queue)
        frame = self.latest_frame
        if frame is not None:
            queue.put_nowait(frame)
        return queue

    def unsubscribe(self, queue):
        self._subscribers.discard(queue)

    async def async_get_frame(self, timeout=15):
        frame = self.latest_frame
        if frame is not None:
            return frame

        queue = self.subscribe()
        try:
            return await asyncio.wait_for(queue.get(), timeout=timeout)
        finally:
            self.unsubscribe(queue)

    async def _run(self):
        url = endpoint_url(self.ip, ENDPOINT_STREAM)
        retry_delay = 0.5
        timeout = aiohttp.ClientTimeout(total=None, connect=5, sock_read=2)

        while not self._stopping:
            try:
                async with self.session.get(url, timeout=timeout) as response:
                    if response.status != 200:
                        raise aiohttp.ClientResponseError(
                            response.request_info,
                            response.history,
                            status=response.status,
                            message="LegacyCam stream request failed",
                        )

                    _LOGGER.info("LegacyCam upstream stream connected: %s", url)
                    self._connected = True
                    retry_delay = 0.5
                    buffer = bytearray()

                    async for chunk in response.content.iter_chunked(4096):
                        buffer.extend(chunk)
                        for frame in _extract_jpeg_frames(buffer):
                            self._publish_frame(frame)

                    raise ConnectionError("LegacyCam stream ended")
            except asyncio.CancelledError:
                raise
            except Exception as err:
                was_connected = self._connected
                self._connected = False
                if was_connected and self._state_callback:
                    self._state_callback()
                _LOGGER.warning(
                    "LegacyCam upstream stream disconnected (%s); retrying in %.1fs",
                    err,
                    retry_delay,
                )
                await asyncio.sleep(retry_delay)
                retry_delay = min(retry_delay * 2, 5)

    def _publish_frame(self, frame):
        was_connected = self.connected
        self._latest_frame = frame
        self._last_frame_at = time.monotonic()
        if not was_connected and self.connected and self._state_callback:
            self._state_callback()

        for queue in tuple(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(frame)
            except asyncio.QueueFull:
                pass


def _extract_jpeg_frames(buffer):
    frames = []

    while True:
        start = buffer.find(b"\xff\xd8")
        if start < 0:
            if len(buffer) > 1024 * 1024:
                del buffer[:-2]
            break

        end = buffer.find(b"\xff\xd9", start + 2)
        if end < 0:
            if start > 0:
                del buffer[:start]
            break

        frame_end = end + 2
        frames.append(bytes(buffer[start:frame_end]))
        del buffer[:frame_end]

    return frames
