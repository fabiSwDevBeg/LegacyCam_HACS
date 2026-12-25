"""Per-camera notifications through the Home Assistant Companion App."""

import logging
import time

from homeassistant.exceptions import HomeAssistantError

_LOGGER = logging.getLogger(__name__)
ENABLED = "notify_enabled"
INTERVAL = "notify_interval"
EVENTS = ("motion", "people", "faces")


def mobile_targets(hass, configured=()):
    registered = hass.services.async_services().get("notify", {})
    return sorted(name for name in set(registered) | set(configured) if name.startswith("mobile_app_"))


class CameraNotifications:
    def __init__(self, coordinator):
        self.camera = coordinator
        self.last = dict.fromkeys(EVENTS, 0)
        self.last_sent = {}

    def update(self, data):
        if not data["online"]:
            return
        options = self.camera.entry.options
        enabled = options.get(ENABLED, True)
        counts = {"motion": int(data["motion_detection"] and data["motion_detected"]), **data["detection_counts"]}
        now = time.monotonic()
        recipients = {}
        for event, count in counts.items():
            previous = self.last[event]
            self.last[event] = count
            targets = options.get(f"notify_{event}_targets", ())
            earliest = self.last_sent.get(event, float("-inf")) + options.get(INTERVAL, 0)
            if enabled and targets and count > previous and now >= earliest:
                self.last_sent[event] = now
                for target in targets:
                    recipients.setdefault(target, {})[event] = count
        if recipients:
            self.camera._background_task(self._send(recipients), "notification")

    async def _send(self, recipients):
        hass = self.camera.hass
        italian = hass.config.language.startswith("it")
        labels = {
            "motion": "Movimento rilevato" if italian else "Motion detected",
            "people": "Persone rilevate" if italian else "People detected",
            "faces": "Volti rilevati" if italian else "Faces detected",
        }
        for target, events in recipients.items():
            if not self.camera.entry.options.get(ENABLED, True):
                break
            message = " · ".join(labels[event] if event == "motion" else f"{labels[event]} ({count})"
                                 for event, count in events.items())
            data = {"title": self.camera.entry.title, "message": message}
            if target.startswith("mobile_app_") and hass.services.has_service("notify", target):
                try:
                    await hass.services.async_call("notify", target, data, blocking=True)
                except HomeAssistantError:
                    _LOGGER.warning("LegacyCam could not send a mobile notification via %s", target)
