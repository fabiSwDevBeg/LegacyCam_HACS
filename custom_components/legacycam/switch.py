from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    CONF_NAME,
    DEFAULT_NAME,
    DOMAIN,
    OVERLAYS,
)
from .notifications import ENABLED
from .util import device_info, entity_key


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback):
    ip = entity_key(entry)
    name = entry.data.get(CONF_NAME, DEFAULT_NAME)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities = [
        LegacyCamMotionDetectionSwitch(coordinator, ip, name),
        LegacyCamRecordingSwitch(coordinator, ip, name),
    ]
    if not coordinator.source_camera:
        entities.append(LegacyCamFlashSwitch(coordinator, ip, name))
    entities.append(LegacyCamOptionSwitch(coordinator, ip, name, ENABLED, "Notifications", True))
    entities.extend(
        LegacyCamOptionSwitch(coordinator, ip, name, f"show_{kind}", f"Show {kind.title()}", False)
        for kind in OVERLAYS
    )
    async_add_entities(entities)


class LegacyCamFlashSwitch(CoordinatorEntity, SwitchEntity):

    def __init__(self, coordinator, ip, name):
        super().__init__(coordinator)
        self._ip = ip
        self._device_name = name

    @property
    def name(self):
        return "LegacyCam Flash"

    @property
    def unique_id(self):
        return f"legacycam_flash_{self._ip}"
    
    @property
    def device_info(self):
        return device_info(self.coordinator.entry, self._device_name)

    @property
    def available(self):
        return self.coordinator.stream.controls_available

    @property
    def is_on(self):
        return bool((self.coordinator.data or {}).get("flash"))

    async def async_turn_on(self):
        await self.coordinator.async_set_flash(True)

    async def async_turn_off(self):
        await self.coordinator.async_set_flash(False)


class LegacyCamRuntimeSwitch(CoordinatorEntity, SwitchEntity):

    def __init__(self, coordinator, ip, device_name):
        super().__init__(coordinator)
        self._ip = ip
        self._device_name = device_name

    @property
    def device_info(self):
        return device_info(self.coordinator.entry, self._device_name)

    @property
    def available(self):
        return bool((self.coordinator.data or {}).get("online"))


class LegacyCamMotionDetectionSwitch(LegacyCamRuntimeSwitch):

    @property
    def name(self):
        return "LegacyCam Motion Detection"

    @property
    def unique_id(self):
        return f"legacycam_motion_detection_{self._ip}"

    @property
    def available(self):
        return super().available and self.coordinator.motion_detection_allowed

    @property
    def is_on(self):
        return bool((self.coordinator.data or {}).get("motion_detection"))

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return {
            "timeout_enabled": data.get("motion_timeout_enabled"),
            "duration_hours": data.get("motion_duration_hours"),
            "elapsed_seconds": data.get("motion_elapsed_seconds"),
        }

    async def async_turn_on(self):
        await self.coordinator.async_set_motion_detection_enabled(True)

    async def async_turn_off(self):
        await self.coordinator.async_set_motion_detection_enabled(False)


class LegacyCamRecordingSwitch(RestoreEntity, LegacyCamRuntimeSwitch):

    @property
    def name(self):
        return "LegacyCam Recording"

    @property
    def unique_id(self):
        return f"legacycam_recording_{self._ip}"

    @property
    def available(self):
        return True

    @property
    def is_on(self):
        return bool((self.coordinator.data or {}).get("recording"))

    @property
    def extra_state_attributes(self):
        return {
            "path": (self.coordinator.data or {}).get("recording_path"),
            "error": (self.coordinator.data or {}).get("recording_error"),
            "max_resolution": (self.coordinator.data or {}).get("recording_max_resolution"),
            "timeout_enabled": (self.coordinator.data or {}).get("recording_timeout_enabled"),
            "duration_hours": (self.coordinator.data or {}).get("recording_duration_hours"),
            "elapsed_seconds": (self.coordinator.data or {}).get("recording_elapsed_seconds"),
        }

    async def async_added_to_hass(self):
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        await self.coordinator.async_restore_recording(bool(last_state and last_state.state == "on"))

    async def async_turn_on(self):
        await self.coordinator.async_set_recording_enabled(True)

    async def async_turn_off(self):
        await self.coordinator.async_set_recording_enabled(False)


class LegacyCamOptionSwitch(LegacyCamRuntimeSwitch):
    """Expose a persisted camera option as a switch."""

    def __init__(self, coordinator, ip, device_name, option, name, default):
        super().__init__(coordinator, ip, device_name)
        self._option = option
        self._default = default
        self._attr_name = f"LegacyCam {name}"
        self._attr_unique_id = f"legacycam_{self._option}_{ip}"

    @property
    def available(self):
        return True

    @property
    def is_on(self):
        return self.coordinator.entry.options.get(self._option, self._default)

    async def async_turn_on(self):
        self._set_option(True)

    async def async_turn_off(self):
        self._set_option(False)

    def _set_option(self, enabled):
        entry = self.coordinator.entry
        self.hass.config_entries.async_update_entry(entry, options={**entry.options, self._option: enabled})
        self.async_write_ha_state()
