from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from .const import DOMAIN
from .coordinator import LegacyCamCoordinator
from .util import configured_ip

PLATFORMS = ["camera", "switch", "sensor", "binary_sensor"]


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    if configured_ip(entry) != coordinator.ip:
        hass.config_entries.async_update_entry(entry, unique_id=configured_ip(entry))
        await hass.config_entries.async_reload(entry.entry_id)
        return

    await coordinator.async_options_updated()
    await coordinator.async_request_refresh()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    hass.data.setdefault(DOMAIN, {})
    ip = configured_ip(entry)
    if entry.unique_id is None:
        hass.config_entries.async_update_entry(entry, unique_id=ip)

    coordinator = LegacyCamCoordinator(hass, ip, entry)
    await coordinator.async_config_entry_first_refresh()
    await coordinator.async_start_stream()

    hass.data[DOMAIN][entry.entry_id] = {
        "coordinator": coordinator,
    }

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    data = hass.data[DOMAIN].get(entry.entry_id)
    if data:
        await data["coordinator"].async_shutdown()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id, None)

    return unload_ok
