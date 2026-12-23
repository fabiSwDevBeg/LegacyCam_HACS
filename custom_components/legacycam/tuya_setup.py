"""Delegate Smart Life pairing to the installed make-all/tuya-local flow."""

from contextlib import suppress

import voluptuous as vol

from homeassistant.data_entry_flow import AbortFlow, FlowResultType, UnknownFlow, UnknownHandler

from .tuya_video import TUYA_DOMAIN, validate_local_settings

# Only forward known forms. Tuya Local's "local" form includes the secret key.
_FORMS = {
    "cloud": ("tuya_cloud", {"user_code"}),
    "scan": ("tuya_scan", {"QR"}),
    "choose_device": ("tuya_device", {"device_id", "hub_id"}),
    "select_type": ("tuya_profile", {"type"}),
    "select_type_auto_detected": ("tuya_profile", {"type"}),
    "choose_entities": ("tuya_name", {"name"}),
}


class TuyaSetup:
    """Own a separate HA flow so Tuya Local handles login, discovery and storage."""

    def __init__(self, parent):
        self.parent = parent
        self.manager = parent.hass.config_entries.flow
        self.flow_id = None
        self.step = None
        self.local_schema = None

    def close(self):
        if self.flow_id:
            with suppress(UnknownFlow):
                self.manager.async_abort(self.flow_id)
            self.flow_id = None
        self.local_schema = None

    async def advance(self, values):
        try:
            return await self._advance(values)
        except AbortFlow:
            raise
        except UnknownHandler:
            return self.parent.async_abort(reason="missing_tuya_local")
        except Exception:
            # Vendor exceptions can include credentials or cloud responses.
            return self.parent.async_abort(reason="tuya_setup_failed")

    async def _advance(self, values):
        if self.flow_id is None:
            result = await self.manager.async_init(TUYA_DOMAIN, context={"source": "user"})
            self.flow_id = result.get("flow_id")
            if result["type"] is not FlowResultType.FORM or result["step_id"] != "user":
                return self.parent.async_abort(reason="tuya_setup_failed")
            values = {"setup_mode": "cloud"}
        elif self.step == "choose_device":
            values = {**values, "hub_id": "None"}
        elif self.step == "local":
            values = self.local_schema({**values, "protocol_version": "auto"})
            try:
                validate_local_settings(values)
            except ValueError:
                return self._address("tuya_address")

        result = await self.manager.async_configure(self.flow_id, values)
        # Tuya Local clears the cloud's WAN address before its own LAN search.
        if result.get("step_id") == "search":
            result = await self.manager.async_configure(self.flow_id, {})
        if result.get("step_id") == "local" and not result.get("errors"):
            defaults = result["data_schema"]({})
            if defaults.get("host"):
                validate_local_settings(defaults)
                result = await self.manager.async_configure(self.flow_id, defaults)

        if result["type"] is FlowResultType.CREATE_ENTRY:
            self.flow_id = None
            self.local_schema = None
            return await self.parent.async_link_tuya(result["result"])
        if result["type"] is FlowResultType.ABORT:
            self.flow_id = None
            reason = result["reason"]
            if reason not in ("already_configured", "no_devices", "not_supported"):
                reason = "tuya_setup_failed"
            return self.parent.async_abort(reason=reason)
        if result["type"] is not FlowResultType.FORM:
            return self.parent.async_abort(reason="tuya_setup_failed")

        self.step = result["step_id"]
        schema = result["data_schema"]
        if self.step == "local":
            self.local_schema = schema
            return self._address("tuya_connection" if result.get("errors") else None)
        self.local_schema = None
        if self.step not in _FORMS:
            return self.parent.async_abort(reason="tuya_setup_failed")
        step_id, fields = _FORMS[self.step]
        if set(schema.schema) != fields:
            return self.parent.async_abort(reason="tuya_setup_failed")
        if self.step == "choose_device":
            # The LAN reader cannot address children behind a hub.
            schema = vol.Schema({vol.Required("device_id"): schema.schema["device_id"]})
        errors = {}
        if result.get("errors"):
            errors["base"] = "tuya_direct" if self.step == "choose_device" else "tuya_login"
        return self.parent.async_show_form(step_id=step_id, data_schema=schema, errors=errors)

    def _address(self, error):
        return self.parent.async_show_form(
            step_id="tuya_address",
            data_schema=vol.Schema({vol.Required("host"): str}),
            errors={"base": error} if error else {},
        )
