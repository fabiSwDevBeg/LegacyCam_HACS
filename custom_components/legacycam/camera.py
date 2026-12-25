import asyncio

from aiohttp import web
from homeassistant.components.camera import Camera
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_NAME,
    DEFAULT_NAME,
    DOMAIN,
    OVERLAYS,
)
from .util import device_info, entity_key


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    ip = entity_key(entry)
    name = entry.data.get(CONF_NAME, DEFAULT_NAME)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    async_add_entities([LegacyCamCamera(coordinator, ip, name)])


class LegacyCamCamera(CoordinatorEntity, Camera):

    def __init__(self, coordinator, ip, name):
        CoordinatorEntity.__init__(self, coordinator)
        Camera.__init__(self)
        self._ip = ip
        self._name = name
        self.content_type = "image/jpeg"
        self._attr_brand = "LegacyCam"

    @property
    def name(self):
        return self._name

    @property
    def unique_id(self):
        return f"legacycam_{self._ip}"

    @property
    def device_info(self):
        return device_info(self.coordinator.entry, self._name)

    @property
    def available(self):
        return self.coordinator.stream.connected

    @property
    def extra_state_attributes(self):
        registry = er.async_get(self.hass)
        attributes = {
            f"show_{kind}_entity": registry.async_get_entity_id("switch", DOMAIN, f"legacycam_show_{kind}_{self._ip}")
            for kind in OVERLAYS
        }
        if self.coordinator.tuya_entry:
            attributes["night_vision_entity"] = self.coordinator.stream.night_vision_entity
            attributes["legacycam_tuya_speaker"] = True
        attributes["legacycam_audio"] = self.coordinator.stream.audio_available
        return attributes

    async def stream_source(self):
        return None

    async def async_camera_image(self, width=None, height=None):
        try:
            return await self.coordinator.stream.async_get_frame(timeout=15)
        except asyncio.TimeoutError:
            return None

    async def handle_async_mjpeg_stream(self, request: web.Request):
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "multipart/x-mixed-replace; boundary=frame",
                "Cache-Control": "no-cache, no-store",
                "Pragma": "no-cache",
            },
        )
        await response.prepare(request)
        queue = self.coordinator.stream.subscribe()

        try:
            while True:
                frame = await queue.get()
                if frame is None:
                    break
                await response.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(frame)).encode()
                    + b"\r\n\r\n"
                    + frame
                    + b"\r\n"
                )
        except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
            raise
        finally:
            self.coordinator.stream.unsubscribe(queue)

        return response
