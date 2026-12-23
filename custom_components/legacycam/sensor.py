from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE
from homeassistant.const import UnitOfTime
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_NAME, DEFAULT_NAME, DOMAIN
from .util import device_info, entity_key


async def async_setup_entry(hass, entry, async_add_entities):
    ip = entity_key(entry)
    name = entry.data.get(CONF_NAME, DEFAULT_NAME)
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]

    entities = [
        LegacyCamMotionScoreSensor(coordinator, ip, name),
        LegacyCamDetectionCount(coordinator, ip, name, "faces"),
        LegacyCamDetectionCount(coordinator, ip, name, "people"),
        LegacyCamConnectionCounter(coordinator, ip, name, "online"),
        LegacyCamConnectionCounter(coordinator, ip, name, "offline"),
    ]
    if not coordinator.source_camera:
        entities.extend([
            LegacyCamUptimeSensor(coordinator, ip, name),
            LegacyCamStreamClientsSensor(coordinator, ip, name),
            LegacyCamVersionSensor(coordinator, ip, name),
        ])
    async_add_entities(entities)


class LegacyCamSensor(CoordinatorEntity, SensorEntity):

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


class LegacyCamUptimeSensor(LegacyCamSensor):

    @property
    def name(self):
        return "LegacyCam Uptime"

    @property
    def unique_id(self):
        return f"legacycam_uptime_{self._ip}"

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("uptime")

    @property
    def native_unit_of_measurement(self):
        return UnitOfTime.SECONDS


class LegacyCamStreamClientsSensor(LegacyCamSensor):

    @property
    def name(self):
        return "LegacyCam Stream Clients"

    @property
    def unique_id(self):
        return f"legacycam_stream_clients_{self._ip}"

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("stream_clients")


class LegacyCamVersionSensor(LegacyCamSensor):

    @property
    def name(self):
        return "LegacyCam Version"

    @property
    def unique_id(self):
        return f"legacycam_version_{self._ip}"

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("version")


class LegacyCamMotionScoreSensor(LegacyCamSensor):

    @property
    def name(self):
        return "LegacyCam Motion Score"

    @property
    def unique_id(self):
        return f"legacycam_motion_score_{self._ip}"

    @property
    def available(self):
        data = self.coordinator.data or {}
        return bool(data.get("online")) and bool(
            data.get("motion_detection")
        )

    @property
    def native_value(self):
        return (self.coordinator.data or {}).get("motion_score")

    @property
    def native_unit_of_measurement(self):
        return PERCENTAGE


class LegacyCamDetectionCount(LegacyCamSensor):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, ip, device_name, kind):
        super().__init__(coordinator, ip, device_name)
        self._kind = kind
        self._attr_name = f"LegacyCam {kind.title()} Found"
        self._attr_unique_id = f"legacycam_{kind}_found_{ip}"

    @property
    def available(self):
        return self.native_value is not None

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        return data.get("detection_counts", {}).get(self._kind)


class LegacyCamConnectionCounter(LegacyCamSensor):
    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, coordinator, ip, device_name, direction):
        super().__init__(coordinator, ip, device_name)
        self._counter = f"{direction}_count"
        self._attr_name = f"LegacyCam {direction.title()} Events"
        self._attr_unique_id = f"legacycam_{self._counter}_{ip}"

    @property
    def available(self):
        return True

    @property
    def native_value(self):
        return self.coordinator.connectivity[self._counter]
