"""Camera registration and per-camera recording and motion options."""

from urllib.parse import urlsplit
from uuid import uuid4

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    EntitySelector, EntitySelectorConfig, SelectSelector, SelectSelectorConfig,
    SelectSelectorMode, TextSelector, TextSelectorConfig, TextSelectorType,
)

from .notifications import ENABLED, EVENTS, INTERVAL, mobile_targets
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
    CONF_RECORDING_MAX_RESOLUTION,
    CONF_RECORDING_PATH,
    CONF_RESOLUTION_SCOPE,
    RESOLUTION_SCOPES,
    resolution_scope,
    CONF_RECORDING_RETENTION_HOURS,
    CONF_RECORDING_SEGMENT_SECONDS,
    CONF_RECORDING_TIMEOUT_ENABLED,
    CONF_SHOW_TIMESTAMP,
    CONF_ROTATION,
    CONF_RECORDING_SPEED,
    RECORDING_SPEEDS,
    ROTATIONS,
    CONF_SNAPSHOT_INTERVAL,
    CONF_SOURCE_CAMERA,
    CONF_TUYA_ENTRY,
    DEFAULT_MOTION_DURATION_HOURS,
    DEFAULT_MOTION_FLASH_HOLD_SECONDS,
    DEFAULT_MOTION_SAMPLE_INTERVAL,
    DEFAULT_MOTION_THRESHOLD,
    DEFAULT_NAME,
    DEFAULT_RECORDING_MAX_RESOLUTION,
    DEFAULT_RECORDING_PATH,
    DEFAULT_RECORDING_RETENTION_HOURS,
    DEFAULT_RECORDING_SEGMENT_SECONDS,
    DEFAULT_SNAPSHOT_INTERVAL,
    DOMAIN,
    DEFAULT_DETECTOR_URL,
    OVERLAYS,
    LEGACY_RECORDING_PATH,
    RECORDING_RESOLUTIONS,
)
from .recording import is_public_root, recording_root
from .tuya_setup import TuyaSetup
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

    _tuya_setup = None

    @callback
    def async_remove(self):
        if self._tuya_setup:
            self._tuya_setup.close()
        super().async_remove()

    async def async_step_tuya_local(self, user_input=None):
        try:
            await self.hass.async_add_executor_job(reader_path)
        except OSError:
            return self.async_abort(reason="missing_tuya_reader")
        if not camera_entries(self.hass):
            return await self.async_step_tuya_import()
        return self.async_show_menu(
            step_id="tuya_local", menu_options=["tuya_existing", "tuya_import"]
        )

    async def async_step_tuya_import(self, user_input=None):
        if self._tuya_setup is None:
            self._tuya_setup = TuyaSetup(self)
        return await self._tuya_setup.advance(user_input)

    async_step_tuya_cloud = async_step_tuya_import
    async_step_tuya_scan = async_step_tuya_import
    async_step_tuya_device = async_step_tuya_import
    async_step_tuya_address = async_step_tuya_import
    async_step_tuya_profile = async_step_tuya_import
    async_step_tuya_name = async_step_tuya_import

    async def async_step_tuya_existing(self, user_input=None):
        entries = camera_entries(self.hass)
        if not entries:
            return self.async_abort(reason="no_tuya_camera")
        if user_input is not None:
            return await self.async_link_tuya(entries.get(user_input[CONF_TUYA_ENTRY]))
        return self.async_show_form(
            step_id="tuya_existing",
            data_schema=vol.Schema({
                vol.Required(CONF_TUYA_ENTRY, default=next(iter(entries))): SelectSelector(
                    SelectSelectorConfig(options=[
                        {"value": key, "label": f"{entry.title} ({local_settings(entry)['Host']})"}
                        for key, entry in entries.items()
                    ])
                ),
            }),
        )

    async def async_link_tuya(self, source):
        try:
            local_settings(source)
        except ValueError:
            return self.async_abort(reason="no_tuya_camera")
        self._tuya_entry_id = source.entry_id
        await self.async_set_unique_id(f"tuya_local:{source.entry_id}")
        self._abort_if_unique_id_configured()
        return await self.async_step_tuya_video()

    async def async_step_tuya_video(self, user_input=None):
        source = self.hass.config_entries.async_get_entry(self._tuya_entry_id)
        try:
            settings = local_settings(source)
        except ValueError:
            return self.async_abort(reason="no_tuya_camera")
        errors = {}
        values = user_input or {}
        if user_input is not None:
            try:
                video = await authorize(self.hass, settings["DeviceID"], values)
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
            step_id="tuya_video",
            description_placeholders={"camera": source.title},
            data_schema=vol.Schema({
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
        if user_input is not None:
            user_input = {key: value for group in user_input.values() for key, value in group.items()}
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
        groups = {}
        if connection:
            groups[vol.Required("connection")] = section(vol.Schema(connection), {"collapsed": True})
        groups.update({
            vol.Required("video"): section(vol.Schema({
                vol.Required(CONF_SHOW_TIMESTAMP, default=values.get(CONF_SHOW_TIMESTAMP, False)): bool,
                vol.Required(CONF_ROTATION, default=str(values.get(CONF_ROTATION, "0"))): SelectSelector(
                    SelectSelectorConfig(options=list(ROTATIONS), mode=SelectSelectorMode.DROPDOWN)
                ),
            }), {"collapsed": False}),
            vol.Required("recording"): section(vol.Schema({
                vol.Required(
                    CONF_RECORDING_SEGMENT_SECONDS,
                    default=values.get(CONF_RECORDING_SEGMENT_SECONDS, DEFAULT_RECORDING_SEGMENT_SECONDS),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=300)),
                vol.Required(CONF_RESOLUTION_SCOPE, default=resolution_scope(values)): SelectSelector(
                    SelectSelectorConfig(
                        options=list(RESOLUTION_SCOPES), mode=SelectSelectorMode.DROPDOWN,
                        translation_key="resolution_scope",
                    )
                ),
                vol.Required(
                    CONF_RECORDING_MAX_RESOLUTION,
                    default=values.get(CONF_RECORDING_MAX_RESOLUTION, DEFAULT_RECORDING_MAX_RESOLUTION),
                ): SelectSelector(SelectSelectorConfig(
                    options=RECORDING_RESOLUTIONS, mode=SelectSelectorMode.DROPDOWN,
                )),
                vol.Required(CONF_RECORDING_SPEED, default=values.get(CONF_RECORDING_SPEED, "1x")): SelectSelector(
                    SelectSelectorConfig(options=list(RECORDING_SPEEDS), mode=SelectSelectorMode.DROPDOWN)
                ),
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
            }), {"collapsed": True}),
            vol.Required("overlays", default=dict): section(vol.Schema({
                **{vol.Required(f"show_{kind}", default=values.get(f"show_{kind}", False)): bool for kind in OVERLAYS},
                **{vol.Required(f"record_{kind}", default=values.get(f"record_{kind}", False)): bool for kind in OVERLAYS},
            }), {"collapsed": True}),
            vol.Required("notifications", default=dict): section(vol.Schema({
                vol.Required(ENABLED, default=values.get(ENABLED, True)): bool,
                **{
                    vol.Required(f"notify_{event}_targets", default=values.get(f"notify_{event}_targets", [])):
                    SelectSelector(SelectSelectorConfig(
                        options=[
                            {"value": name, "label": name.removeprefix("mobile_app_").replace("_", " ")}
                            for name in mobile_targets(self.hass, values.get(f"notify_{event}_targets", []))
                        ],
                        multiple=True, mode=SelectSelectorMode.DROPDOWN,
                    ))
                    for event in EVENTS
                },
                vol.Required(INTERVAL, default=values.get(INTERVAL, 0)): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=3600),
                ),
            }), {"collapsed": True}),
            vol.Required("motion"): section(vol.Schema({
                vol.Required("allow_motion_detection", default=values.get("allow_motion_detection", True)): bool,
                vol.Required("detect_faces", default=values.get("detect_faces", False)): bool,
                vol.Required("detect_people", default=values.get("detect_people", False)): bool,
                vol.Required("detector_url", default=values.get("detector_url", DEFAULT_DETECTOR_URL)): str,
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
            }), {"collapsed": True}),
        })
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(groups),
            errors=errors,
        )

    async def _validate_options(self, values, ip, token, current_ip):
        detector_url = values.get("detector_url", DEFAULT_DETECTOR_URL).strip()
        try:
            url = urlsplit(detector_url)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or url.fragment or url.port == 0 or any(char.isspace() for char in detector_url)):
                raise ValueError
        except ValueError:
            return {"base": "invalid_detector_url"}
        values["detector_url"] = detector_url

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
            return {"recording." + CONF_RECORDING_PATH: "invalid_path"}
        if not values[CONF_RECORDING_PATH].strip() or is_public:
            return {"recording." + CONF_RECORDING_PATH: "invalid_path"}

        if ip != current_ip.lower().rstrip("."):
            if error := await test_camera(ip, token):
                return {"base": error}
        return {}
