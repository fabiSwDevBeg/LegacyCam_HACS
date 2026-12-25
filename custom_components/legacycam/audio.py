"""Live audio from the Tuya media session, subject to camera permissions."""

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import DOMAIN
from .tuya_video import TuyaStreamHub


@websocket_api.websocket_command({
    vol.Required("type"): "legacycam/audio/subscribe",
    vol.Required("entity_id"): cv.entity_id,
})
@callback
def async_subscribe_audio(hass, connection, msg):
    subscription = msg["id"]
    entity_id = msg["entity_id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_READ):
        connection.send_error(subscription, "unauthorized", "Camera access denied")
        return
    entity = er.async_get(hass).async_get(entity_id)
    if entity is None or entity.domain != "camera" or entity.platform != DOMAIN:
        connection.send_error(subscription, "not_supported", "Select a LegacyCam Tuya camera")
        return
    runtime = hass.data[DOMAIN].get(entity.config_entry_id)
    stream = runtime["coordinator"].stream if runtime else None
    if not isinstance(stream, TuyaStreamHub) or not stream.connected or not stream._can_stream():
        connection.send_error(subscription, "unavailable", "Tuya camera audio is unavailable")
        return
    if len(stream.audio_listeners) >= 8:
        connection.send_error(subscription, "busy", "Too many audio listeners")
        return

    def forward(packet):
        if connection.user.permissions.check_entity(entity_id, POLICY_READ):
            connection.send_event(subscription, packet)
        else:
            stream.audio_listeners.discard(forward)
            connection.send_event(subscription, {"closed": True})

    stream.audio_listeners.add(forward)
    connection.subscriptions[subscription] = lambda: stream.audio_listeners.discard(forward)
    connection.send_result(subscription)
