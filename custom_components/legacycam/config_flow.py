"""Camera registration and per-camera recording and motion options."""

from uuid import uuid4

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector, EntitySelectorConfig, SelectSelector, SelectSelectorConfig,
    TextSelector, TextSelectorConfig, TextSelectorType,
)

from .const import (
    CONF_ACCESS_TOKEN,
    CONF_IP,
    CONF_MOTION_DURATION_HOURS,
    CONF_MOTION_FLASH_HOLD_SECONDS,
    CONF_MOTION_SAMPLE_INTERVAL,
    CONF_MOTION_THRESHOLD,
    CONF_MOTION_TIMEOUT_ENABLED,
    CONF_NAME,
    CONF_RECORDING_DURATION_HOURS,
    CONF_RECORDING_PATH,
    CONF_RECORDING_RETENTION_HOURS,
    CONF_RECORDING_SEGMENT_SECONDS,
    CONF_RECORDING_TIMEOUT_ENABLED,
    CONF_SHOW_TIMESTAMP,
    CONF_SNAPSHOT_INTERVAL,
    CONF_SOURCE_CAMERA,
    CONF_TUYA_ENTRY,
    DEFAULT_MOTION_DURATION_HOURS,
    DEFAULT_MOTION_FLASH_HOLD_SECONDS,
    DEFAULT_MOTION_SAMPLE_INTERVAL,
    DEFAULT_MOTION_THRESHOLD,
    DEFAULT_NAME,
    DEFAULT_RECORDING_PATH,
    DEFAULT_RECORDING_RETENTION_HOURS,
    DEFAULT_RECORDING_SEGMENT_SECONDS,
    DEFAULT_SNAPSHOT_INTERVAL,
    DOMAIN,
    LEGACY_RECORDING_PATH,
)
from .recording import is_public_root, recording_root
from .tuya_video import authorize, camera_entries, local_settings, reader_path
from .util import configured_ip, configured_token, test_camera, validate_address, validate_token

_PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


class LegacyCamConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return LegacyCamOptionsFlow()

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(step_id="user", menu_options=["iphone", "home_assistant", "tuya_local"])

    async def async_step_tuya_local(self, user_input=None):
        entries = camera_entries(self.hass)
        if not entries:
            return self.async_abort(reason="no_tuya_camera")
        try:
            await self.hass.async_add_executor_job(reader_path)
        except OSError:
            return self.async_abort(reason="missing_tuya_reader")

        errors = {}
        values = user_input or {}
        if user_input is not None:
            source = entries.get(values[CONF_TUYA_ENTRY])
            if source is None:
                errors["base"] = "invalid_source"
            else:
                await self.async_set_unique_id(f"tuya_local:{source.entry_id}")
                self._abort_if_unique_id_configured()
                try:
                    video = await authorize(self.hass, local_settings(source)["DeviceID"], values)
                except Exception:
                    # Third-party errors may include account or session details.
                    errors["base"] = "tuya_auth"
                else:
                    name = values.get(CONF_NAME, "").strip() or f"LegacyCam {source.title}"
                    return self.async_create_entry(
                        title=name,
                        data={CONF_NAME: name, CONF_TUYA_ENTRY: source.entry_id, "entity_key": uuid4().hex, **video},
                    )

        return self.async_show_form(
            step_id="tuya_local",
            data_schema=vol.Schema({
                vol.Required(CONF_TUYA_ENTRY, default=values.get(CONF_TUYA_ENTRY, next(iter(entries)))): SelectSelector(
                    SelectSelectorConfig(options=[
                        {"value": key, "label": f"{entry.title} ({local_settings(entry)['Host']})"}
                        for key, entry in entries.items()
                    ])
                ),
                vol.Optional(CONF_NAME): str,
                vol.Required("email"): str,
                vol.Required("password"): _PASSWORD,
                vol.Required("country_code", default=values.get("country_code", "39")): vol.Match(r"^\+?[0-9]{1,4}$"),
                vol.Required("region", default=values.get("region", "eu")): SelectSelector(
                    SelectSelectorConfig(options=["eu", "we", "us", "cn", "in"])
                ),
            }),
            errors=errors,
        )

    async def async_step_home_assistant(self, user_input=None):
        registry = er.async_get(self.hass)
        errors = {}
        if user_input is not None:
            source = user_input[CONF_SOURCE_CAMERA]
            item = registry.async_get(source)
            state = self.hass.states.get(source)
            if not source.startswith("camera.") or not state or (item and item.platform == DOMAIN):
                errors[CONF_SOURCE_CAMERA] = "invalid_source"
            else:
                # Registry IDs survive entity renames. YAML-only cameras may have no registry entry.
                reference = item.id if item else source
                await self.async_set_unique_id(f"source:{reference}")
                self._abort_if_unique_id_configured()
                name = user_input.get(CONF_NAME, "").strip() or f"LegacyCam {state.name}"
                return self.async_create_entry(
                    title=name,
                    data={CONF_NAME: name, CONF_SOURCE_CAMERA: reference, "entity_key": uuid4().hex},
                )

        excluded = [
            item.entity_id for item in registry.entities.values()
            if item.platform == DOMAIN and item.domain == "camera"
        ]
        return self.async_show_form(
            step_id="home_assistant",
            data_schema=vol.Schema({
                vol.Required(CONF_SOURCE_CAMERA): EntitySelector(
                    EntitySelectorConfig(domain="camera", exclude_entities=excluded)
                ),
                vol.Optional(CONF_NAME): str,
            }),
            errors=errors,
        )

    async def async_step_iphone(self, user_input=None):
        errors = {}
        values = user_input or {}
        if user_input is not None:
            try:
                ip = validate_address(values[CONF_IP])
                token = validate_token(values.get(CONF_ACCESS_TOKEN, ""))
            except vol.Invalid as err:
                errors["base"] = "invalid_token" if "token" in str(err) else "invalid_address"
            else:
                await self.async_set_unique_id(ip)
                self._abort_if_unique_id_configured()
                if any(configured_ip(entry).lower().rstrip(".") == ip for entry in self._async_current_entries()):
                    return self.async_abort(reason="already_configured")
                error = await test_camera(ip, token)
                if error:
                    errors["base"] = error
                else:
                    name = values[CONF_NAME].strip() or DEFAULT_NAME
                    return self.async_create_entry(
                        title=name,
                        data={CONF_NAME: name, CONF_IP: ip, CONF_ACCESS_TOKEN: token, "entity_key": uuid4().hex},
                    )

        return self.async_show_form(
            step_id="iphone",
            data_schema=vol.Schema({
                vol.Required(CONF_NAME, default=values.get(CONF_NAME, DEFAULT_NAME)): str,
                vol.Required(CONF_IP, default=values.get(CONF_IP, "")): str,
                vol.Optional(CONF_ACCESS_TOKEN): _PASSWORD,
            }),
            errors=errors,
        )


class LegacyCamOptionsFlow(config_entries.OptionsFlow):
    async def async_step_init(self, user_input=None):
        entry = self.config_entry
        is_source = CONF_SOURCE_CAMERA in entry.data or CONF_TUYA_ENTRY in entry.data
        values = {**entry.options, **(user_input or {})}
        current_ip = configured_ip(entry)
        current_token = configured_token(entry)
        errors = {}

        if user_input is not None:
            try:
                ip = "" if is_source else validate_address(user_input[CONF_IP])
                token = "" if is_source else validate_token(user_input.get(CONF_ACCESS_TOKEN) or current_token)
            except vol.Invalid as err:
                errors["base"] = "invalid_token" if "token" in str(err) else "invalid_address"
            else:
                errors = await self._validate_options(user_input, ip, token, current_ip)
                if not errors:
                    options = {**entry.options, **user_input}
                    if not is_source:
                        options.update({CONF_IP: ip, CONF_ACCESS_TOKEN: token})
                    # Keep pointing to the existing shared archive after switching to private storage.
                    options.setdefault("legacy_recording_path", entry.options.get(CONF_RECORDING_PATH, LEGACY_RECORDING_PATH))
                    if ip != current_ip:
                        self.hass.config_entries.async_update_entry(entry, unique_id=ip, options=options)
                    return self.async_create_entry(title="", data=options)

        path = values.get(CONF_RECORDING_PATH, DEFAULT_RECORDING_PATH)
        if path == LEGACY_RECORDING_PATH or path.startswith("www/"):
            path = DEFAULT_RECORDING_PATH
        connection = {
            vol.Required(
                CONF_SNAPSHOT_INTERVAL,
                default=values.get(CONF_SNAPSHOT_INTERVAL, DEFAULT_SNAPSHOT_INTERVAL),
            ): vol.All(vol.Coerce(float), vol.Range(min=0.2, max=5)),
        } if is_source else {
            vol.Required(CONF_IP, default=values.get(CONF_IP, current_ip)): str,
            vol.Optional(CONF_ACCESS_TOKEN): _PASSWORD,
        }
        if CONF_TUYA_ENTRY in entry.data:
            connection = {}
        torch = {} if is_source else {
            vol.Required(
                CONF_MOTION_FLASH_HOLD_SECONDS,
                default=values.get(CONF_MOTION_FLASH_HOLD_SECONDS, DEFAULT_MOTION_FLASH_HOLD_SECONDS),
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        }
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                **connection,
                vol.Required(CONF_SHOW_TIMESTAMP, default=values.get(CONF_SHOW_TIMESTAMP, False)): bool,
                vol.Required(
                    CONF_RECORDING_SEGMENT_SECONDS,
                    default=values.get(CONF_RECORDING_SEGMENT_SECONDS, DEFAULT_RECORDING_SEGMENT_SECONDS),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=300)),
                vol.Required(
                    CONF_RECORDING_TIMEOUT_ENABLED,
                    default=values.get(CONF_RECORDING_TIMEOUT_ENABLED, bool(values.get(CONF_RECORDING_DURATION_HOURS))),
                ): bool,
                vol.Required(
                    CONF_RECORDING_DURATION_HOURS,
                    default=values.get(CONF_RECORDING_DURATION_HOURS, 0),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=8760)),
                vol.Required(
                    CONF_RECORDING_RETENTION_HOURS,
                    default=values.get(CONF_RECORDING_RETENTION_HOURS, DEFAULT_RECORDING_RETENTION_HOURS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=87600)),
                vol.Required(CONF_RECORDING_PATH, default=path): str,
                vol.Required(
                    CONF_MOTION_TIMEOUT_ENABLED,
                    default=values.get(CONF_MOTION_TIMEOUT_ENABLED, False),
                ): bool,
                vol.Required(
                    CONF_MOTION_DURATION_HOURS,
                    default=values.get(CONF_MOTION_DURATION_HOURS, DEFAULT_MOTION_DURATION_HOURS),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=8760)),
                vol.Required(
                    CONF_MOTION_THRESHOLD,
                    default=values.get(CONF_MOTION_THRESHOLD, DEFAULT_MOTION_THRESHOLD),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=100)),
                vol.Required(
                    CONF_MOTION_SAMPLE_INTERVAL,
                    default=values.get(CONF_MOTION_SAMPLE_INTERVAL, DEFAULT_MOTION_SAMPLE_INTERVAL),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.2, max=10)),
                **torch,
            }),
            errors=errors,
        )

    async def _validate_options(self, values, ip, token, current_ip):
        duplicate = ip and any(
            entry.entry_id != self.config_entry.entry_id
            and configured_ip(entry).lower().rstrip(".") == ip
            for entry in self.hass.config_entries.async_entries(DOMAIN)
        )
        if duplicate:
            return {"base": "already_configured"}

        config_dir = self.hass.config.config_dir
        try:
            path = await self.hass.async_add_executor_job(recording_root, config_dir, values[CONF_RECORDING_PATH])
            is_public = await self.hass.async_add_executor_job(is_public_root, config_dir, path)
        except (OSError, RuntimeError, ValueError):
            return {CONF_RECORDING_PATH: "invalid_path"}
        if not values[CONF_RECORDING_PATH].strip() or is_public:
            return {CONF_RECORDING_PATH: "invalid_path"}

        if ip != current_ip.lower().rstrip("."):
            if error := await test_camera(ip, token):
                return {"base": error}
        return {}
