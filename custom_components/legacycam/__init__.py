"""LegacyCam integration setup."""

from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import HomeAssistant

from .audio import async_subscribe_audio
from .const import CONF_TUYA_ENTRY, DOMAIN
from .coordinator import LegacyCamCoordinator
from .panel import async_setup_panel
from .tuya_talk import async_talk_audio, async_talk_start
from .util import configured_ip, configured_token

PLATFORMS = [Platform.CAMERA, Platform.SWITCH, Platform.SENSOR, Platform.BINARY_SENSOR]


def _platforms(entry):
    return [*PLATFORMS, Platform.MEDIA_PLAYER] if CONF_TUYA_ENTRY in entry.data else PLATFORMS


async def async_setup(hass, config):
    hass.data.setdefault(DOMAIN, {})
    websocket_api.async_register_command(hass, async_subscribe_audio)
    websocket_api.async_register_command(hass, async_talk_start)
    websocket_api.async_register_command(hass, async_talk_audio)
    await async_setup_panel(hass)
    return True


async def async_migrate_entry(hass, entry):
    if entry.version == 1:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, "entity_key": configured_ip(entry)}, version=2
        )
    return entry.version == 2


async def _async_update_listener(hass, entry):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    ip = configured_ip(entry)
    if ip != coordinator.ip or configured_token(entry) != coordinator.token:
        await hass.config_entries.async_reload(entry.entry_id)
        return
    await coordinator.async_options_updated()


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry):
    if entry.unique_id is None:
        hass.config_entries.async_update_entry(entry, unique_id=configured_ip(entry))

    coordinator = LegacyCamCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data[DOMAIN][entry.entry_id] = {"coordinator": coordinator}

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, coordinator.async_shutdown))
    await coordinator.async_start()
    try:
        await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
        coordinator._publish_runtime_state()
    except Exception:
        await coordinator.async_shutdown()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    if not await hass.config_entries.async_unload_platforms(entry, _platforms(entry)):
        return False

    coordinator = hass.data[DOMAIN].pop(entry.entry_id)["coordinator"]
    await coordinator.async_shutdown()
    return True
