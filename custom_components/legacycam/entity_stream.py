"""Feed a LegacyCam device from a Home Assistant camera."""

import asyncio
from io import BytesIO
import logging
import time

from homeassistant.components import camera
from homeassistant.const import STATE_OFF, STATE_UNAVAILABLE
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from .const import CONF_SNAPSHOT_INTERVAL, CONF_SOURCE_CAMERA, DEFAULT_SNAPSHOT_INTERVAL, DOMAIN
from .stream import LegacyCamStreamHub

_LOGGER = logging.getLogger(__name__)


def _jpeg(content):
    """Validate snapshots and normalize formats such as PNG for the MJPEG feed."""
    from PIL import Image

    with Image.open(BytesIO(content)) as image:
        if image.format == "JPEG":
            image.verify()
            return content
        output = BytesIO()
        image.convert("RGB").save(output, "JPEG", quality=90)
        return output.getvalue()


def _video_frames(url):
    """Decode live video off the event loop, at the recorder's five frames per second."""
    import av

    options = {"rtsp_transport": "tcp"} if url.startswith(("rtsp:", "rtsps:")) else {}
    options["protocol_whitelist"] = "rtsp,rtp,tcp,udp,http,https,tls,crypto"
    with av.open(url, options=options, timeout=(5, 5)) as container:
        next_frame = 0
        for frame in container.decode(video=0):
            now = time.monotonic()
            if now < next_frame:
                continue
            next_frame = now + 0.2
            output = BytesIO()
            frame.to_image().save(output, "JPEG", quality=85)
            yield output.getvalue()


class CameraEntityStreamHub(LegacyCamStreamHub):
    """Share one producer across all dashboards, motion detection and recording."""

    def __init__(self, hass, entry, *, show_timestamp):
        self.entry = entry
        self._registry = er.async_get(hass)
        super().__init__(hass, entry.title, "", show_timestamp=show_timestamp)

    @property
    def entity_id(self):
        return er.async_resolve_entity_id(self._registry, self.entry.data[CONF_SOURCE_CAMERA])

    def _available(self, source):
        if not source or not source.startswith("camera."):
            return False
        item = self._registry.async_get(source)
        if item and item.platform == DOMAIN:
            return False
        state = self.hass.states.get(source)
        return state is not None and state.state not in (STATE_OFF, STATE_UNAVAILABLE)

    async def _read_video(self, source, url):
        frames = _video_frames(url)
        try:
            while self.entity_id == source and self._available(source):
                # Closing a generator while next() is running in a worker is unsafe.
                pending = self.hass.async_add_executor_job(next, frames, None)
                try:
                    frame = await asyncio.shield(pending)
                except asyncio.CancelledError:
                    await asyncio.gather(pending, return_exceptions=True)
                    raise
                if frame is None:
                    raise EOFError
                if self._available(source) and self.entity_id == source:
                    await self._publish_frame(frame)
        finally:
            await self.hass.async_add_executor_job(frames.close)

    async def _snapshot(self, source):
        try:
            image = await camera.async_get_image(self.hass, source, timeout=6)
            content = image.content
        except (HomeAssistantError, NotImplementedError, TimeoutError):
            # Some integrations only expose the Home Assistant stream provider.
            entity = camera.get_camera_from_entity_id(self.hass, source)
            async with asyncio.timeout(6):
                content = await camera.async_get_stream_image(entity)
        if not content:
            raise ValueError("No image")
        frame = await self.hass.async_add_executor_job(_jpeg, content)
        if self.entity_id == source and self._available(source):
            await self._publish_frame(frame)

    def _offline(self):
        self.health_known = True
        self._last_frame_at = None
        self._latest_frame = self._latest_timestamped_frame = None
        self._set_online(False)

    async def _run(self):
        next_video_attempt = 0
        retry = 1
        try:
            while True:
                source = self.entity_id
                if not self._available(source):
                    self._offline()
                    next_video_attempt = 0
                    retry = 1
                    await asyncio.sleep(2)
                    continue
                if time.monotonic() >= next_video_attempt:
                    try:
                        async with asyncio.timeout(6):
                            url = await camera.async_get_stream_source(self.hass, source)
                        if url and url.startswith(("rtsp://", "rtsps://", "http://", "https://")):
                            await self._read_video(source, url)
                            continue
                    except Exception as err:
                        # Camera URLs and exception messages may contain credentials.
                        _LOGGER.debug("Using snapshots for %s (%s)", source, type(err).__name__)
                    next_video_attempt = time.monotonic() + 300
                try:
                    await self._snapshot(source)
                except Exception as err:
                    if retry == 1:
                        _LOGGER.warning("No image from %s (%s), retrying", source, type(err).__name__)
                    self._offline()
                    # A stream-only source may come back before the next periodic probe.
                    next_video_attempt = 0
                    await asyncio.sleep(retry)
                    retry = min(30, retry * 2)
                    continue
                retry = 1
                interval = self.entry.options.get(CONF_SNAPSHOT_INTERVAL, DEFAULT_SNAPSHOT_INTERVAL)
                await asyncio.sleep(interval if self._subscribers or self._raw_subscribers else 5)
        finally:
            self._offline()
