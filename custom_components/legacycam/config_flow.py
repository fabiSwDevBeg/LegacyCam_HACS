import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from .const import (
    CONF_IP,
    CONF_MOTION_FLASH_HOLD_SECONDS,
    CONF_MOTION_SAMPLE_INTERVAL,
    CONF_MOTION_THRESHOLD,
    CONF_NAME,
    CONF_RECORDING_DURATION_HOURS,
    CONF_RECORDING_PATH,
    CONF_RECORDING_RETENTION_HOURS,
    CONF_RECORDING_SEGMENT_SECONDS,
    DEFAULT_MOTION_FLASH_HOLD_SECONDS,
    DEFAULT_MOTION_SAMPLE_INTERVAL,
    DEFAULT_MOTION_THRESHOLD,
    DEFAULT_NAME,
    DEFAULT_RECORDING_DURATION_HOURS,
    DEFAULT_RECORDING_PATH,
    DEFAULT_RECORDING_RETENTION_HOURS,
    DEFAULT_RECORDING_SEGMENT_SECONDS,
    DOMAIN,
)
from .util import test_camera


class LegacyCamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return LegacyCamOptionsFlow()

    async def async_step_user(self, user_input=None):
        errors = {}

        if user_input is not None:

            ip_ok = await test_camera(self.hass, user_input[CONF_IP])

            if not ip_ok:
                errors["base"] = "cannot_connect"
            else:
                await self.async_set_unique_id(user_input[CONF_IP])
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input[CONF_NAME],
                    data=user_input
                )

        schema = vol.Schema({
            vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
            vol.Required(CONF_IP): str,
        })
        
        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors
        )


class LegacyCamOptionsFlow(config_entries.OptionsFlow):

    async def async_step_init(self, user_input=None):
        options = self.config_entry.options
        values = {**options, **(user_input or {})}
        ip = values.get(CONF_IP, self.config_entry.data[CONF_IP])
        errors = {}
        if user_input is not None:
            ip = user_input[CONF_IP]
            current_ip = self.config_entry.options.get(
                CONF_IP,
                self.config_entry.data[CONF_IP],
            )
            duplicate = any(
                entry.entry_id != self.config_entry.entry_id
                and entry.domain == DOMAIN
                and entry.options.get(CONF_IP, entry.data.get(CONF_IP)) == ip
                for entry in self.hass.config_entries.async_entries(DOMAIN)
            )
            if duplicate:
                errors["base"] = "already_configured"
            elif ip != current_ip and not await test_camera(self.hass, ip):
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title="", data=user_input)

        schema = vol.Schema({
            vol.Required(CONF_IP, default=ip): str,
            vol.Required(
                CONF_RECORDING_SEGMENT_SECONDS,
                default=values.get(CONF_RECORDING_SEGMENT_SECONDS, DEFAULT_RECORDING_SEGMENT_SECONDS),
            ): vol.All(vol.Coerce(int), vol.Range(min=5, max=300)),
            vol.Required(
                CONF_RECORDING_DURATION_HOURS,
                default=values.get(CONF_RECORDING_DURATION_HOURS, DEFAULT_RECORDING_DURATION_HOURS),
            ): vol.All(vol.Coerce(int), vol.Range(min=0)),
            vol.Required(
                CONF_RECORDING_RETENTION_HOURS,
                default=values.get(CONF_RECORDING_RETENTION_HOURS, DEFAULT_RECORDING_RETENTION_HOURS),
            ): vol.All(vol.Coerce(int), vol.Range(min=1)),
            vol.Required(
                CONF_RECORDING_PATH,
                default=values.get(CONF_RECORDING_PATH, DEFAULT_RECORDING_PATH),
            ): str,
            vol.Required(
                CONF_MOTION_THRESHOLD,
                default=values.get(CONF_MOTION_THRESHOLD, DEFAULT_MOTION_THRESHOLD),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
            vol.Required(
                CONF_MOTION_SAMPLE_INTERVAL,
                default=values.get(CONF_MOTION_SAMPLE_INTERVAL, DEFAULT_MOTION_SAMPLE_INTERVAL),
            ): vol.All(vol.Coerce(float), vol.Range(min=0.2, max=10)),
            vol.Required(
                CONF_MOTION_FLASH_HOLD_SECONDS,
                default=values.get(CONF_MOTION_FLASH_HOLD_SECONDS, DEFAULT_MOTION_FLASH_HOLD_SECONDS),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        })

        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
        )
