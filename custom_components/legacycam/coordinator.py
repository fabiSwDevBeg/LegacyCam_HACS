"""Runtime state shared by all Home Assistant entities for a camera."""

import asyncio
import contextlib
from datetime import timedelta
import io
import logging
import shutil
import time

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_MOTION_DURATION_HOURS,
    CONF_MOTION_FLASH_HOLD_SECONDS,
    CONF_MOTION_SAMPLE_INTERVAL,
    CONF_MOTION_THRESHOLD,
    CONF_MOTION_TIMEOUT_ENABLED,
    CONF_RECORDING_DURATION_HOURS,
    CONF_RECORDING_MAX_RESOLUTION,
    CONF_RECORDING_PATH,
    resolution_scope,
    CONF_RECORDING_RETENTION_HOURS,
    CONF_RECORDING_SEGMENT_SECONDS,
    CONF_RECORDING_TIMEOUT_ENABLED,
    CONF_SHOW_TIMESTAMP,
    CONF_ROTATION,
    CONF_RECORDING_SPEED,
    RECORDING_SPEEDS,
    ROTATIONS,
    CONF_SOURCE_CAMERA,
    CONF_TUYA_ENTRY,
    DEFAULT_MOTION_DURATION_HOURS,
    DEFAULT_MOTION_FLASH_HOLD_SECONDS,
    DEFAULT_MOTION_SAMPLE_INTERVAL,
    DEFAULT_MOTION_THRESHOLD,
    DEFAULT_RECORDING_DURATION_HOURS,
    DEFAULT_RECORDING_MAX_RESOLUTION,
    DEFAULT_RECORDING_PATH,
    DEFAULT_RECORDING_RETENTION_HOURS,
    DEFAULT_RECORDING_SEGMENT_SECONDS,
    DOMAIN,
    DEFAULT_DETECTOR_URL,
    OVERLAYS,
    LEGACY_RECORDING_PATH,
    RECORDING_RESOLUTIONS,
    UPDATE_INTERVAL_SECONDS,
)
from .entity_stream import CameraEntityStreamHub
from .recording import is_public_root, prune_clips, record_stream, recording_root
from .stream import LegacyCamStreamHub
from .tuya_video import TuyaStreamHub
from .util import configured_ip, configured_token
from .vision import detect_objects
from .review import ReviewFeedback
from .notifications import CameraNotifications

_LOGGER = logging.getLogger(__name__)
_FLASH_EXPOSURE_SETTLE_SECONDS = 2


class LegacyCamCoordinator(DataUpdateCoordinator):
    def __init__(self, hass, entry):
        self.ip = configured_ip(entry)
        self.token = configured_token(entry)
        self.entry = entry
        self.notifications = CameraNotifications(self)
        self.tuya_entry = entry.data.get(CONF_TUYA_ENTRY)
        self.source_camera = entry.data.get(CONF_SOURCE_CAMERA) or self.tuya_entry
        show_timestamp = entry.options.get(CONF_SHOW_TIMESTAMP, False)
        if self.tuya_entry:
            self.stream = TuyaStreamHub(hass, entry, show_timestamp=show_timestamp)
        elif self.source_camera:
            self.stream = CameraEntityStreamHub(hass, entry, show_timestamp=show_timestamp)
        else:
            self.stream = LegacyCamStreamHub(hass, self.ip, self.token, show_timestamp=show_timestamp)
        self.stream.rotation = self.rotation
        self.stream.set_live_resolution(self.live_max_resolution)
        self.stream.set_state_callback(self._publish_runtime_state)

        key = f"{DOMAIN}.{entry.entry_id}"
        self.review = ReviewFeedback(hass, f"{key}.vision_feedback")
        self._motion_store = Store(hass, 1, f"{key}.motion")
        self._recording_store = Store(hass, 1, f"{key}.recording")
        self._connectivity_store = Store(hass, 1, f"{key}.connectivity")
        self.connectivity = {"last_online": None, "online_count": 0, "offline_count": 0}

        self._motion_started_at = None
        self._motion_lock = asyncio.Lock()
        self._cancel_motion_timeout = None
        self.motion_detected = False
        self._motion_sequence = 0
        self.motion_score = 0
        self.recording_enabled = False
        self.recording_error = ""
        self.recording_path = None
        self.legacy_recording_path = None

        self._recording_saved = False
        self._recording_started_at = None
        self._recording_lock = asyncio.Lock()
        self._cancel_timeout = None
        self._motion_task = None
        self._recording_task = None
        self._active_segment_seconds = None
        self._active_resolution = None
        self._active_speed = None
        self._retention_task = None
        self._vision_task = None
        self._vision_config = None
        self._vision_lock = asyncio.Lock()
        self._motion_flash_owned = False
        self._flash_until = 0
        self._last_flash_state = None
        self._motion_settle_until = 0
        self._stopping = False

        super().__init__(
            hass,
            logger=_LOGGER,
            name=f"LegacyCam {self.address}",
            config_entry=entry,
            update_interval=timedelta(seconds=UPDATE_INTERVAL_SECONDS),
            always_update=False,
        )

    @property
    def address(self):
        if self.tuya_entry:
            return self.stream.address
        if self.source_camera:
            return self.stream.entity_id or self.entry.title
        return self.ip

    async def _async_setup(self):
        if saved := await self._connectivity_store.async_load():
            self.connectivity.update(saved)

        await self._async_configure_paths()
        if saved := await self._motion_store.async_load():
            self._motion_started_at = saved.get("started_at")
            await self._async_apply_motion_deadline()
        saved = await self._recording_store.async_load()
        if saved is not None:
            self._recording_saved = True
            self.recording_enabled = saved["enabled"]
            self._recording_started_at = saved.get("started_at")
            await self._async_apply_deadline()

    async def async_start(self):
        await self.review.async_load()
        await self._async_update_vision()
        await self.stream.async_start()
        if not self.motion_detection_allowed and self.motion_detection_enabled:
            await self._async_save_motion(None)
        if self.motion_detection_enabled:
            self._motion_task = self._background_task(self._motion_loop(), "motion")
        self._start_recording()
        self._retention_task = self._background_task(self._retention_loop(), "retention")

    async def async_shutdown(self, _event=None):
        if self._stopping:
            return
        self._stopping = True
        async with self._recording_lock:
            self._clear_deadline()
            await self._cancel_task("_recording_task")
            await self._cancel_task("_retention_task")
        async with self._motion_lock:
            self._clear_motion_deadline()
            await self._async_stop_motion()
        async with self._vision_lock:
            await self._cancel_task("_vision_task")
        await self.stream.async_stop()
        if self.connectivity["last_online"] is not None:
            await self._connectivity_store.async_save(dict(self.connectivity))

    async def _async_update_vision(self):
        async with self._vision_lock:
            if self._stopping:
                return
            options = self.entry.options
            kinds = tuple(kind for kind in ("faces", "people") if options.get(f"detect_{kind}"))
            config = options.get("detector_url", DEFAULT_DETECTOR_URL), self.rotation, kinds
            if config != self._vision_config:
                self.review.calibration.cancel()
                await self._cancel_task("_vision_task")
                self._vision_config = config
                if kinds:
                    self._vision_task = self._background_task(
                        detect_objects(self.stream, config[0], kinds, self.review), "vision"
                    )
            self.stream.set_overlays(
                frozenset(kind for kind in OVERLAYS if options.get(f"show_{kind}")),
                frozenset(kind for kind in OVERLAYS if options.get(f"record_{kind}")),
            )

    @property
    def calibration_context(self):
        if self.stream.connected and self._vision_config and len(self._vision_config[2]) == 2:
            return self.stream.connection_generation, self.rotation, self._vision_config
        return None

    async def async_options_updated(self):
        await self._async_update_vision()
        async with self._motion_lock:
            if self._stopping:
                return
            if not self.motion_detection_allowed and self.motion_detection_enabled:
                await self._async_save_motion(None)
                await self._async_stop_motion()
            await self._async_apply_motion_deadline()
        async with self._recording_lock:
            previous_path = self.recording_path
            await self._async_configure_paths()
            await self._async_apply_deadline()
            show_timestamp = self.entry.options.get(CONF_SHOW_TIMESTAMP, False)
            # Keep the current clip open when only motion settings change.
            if (
                not self.recording_enabled
                or previous_path != self.recording_path
                or self._active_segment_seconds != self.recording_segment_seconds
                or self._active_resolution != self.recording_max_resolution
                or self._active_speed != self.recording_speed
                or self.stream.rotation != self.rotation
                or self.stream.show_timestamp != show_timestamp
            ):
                await self._cancel_task("_recording_task")
                self.stream.set_orientation(self.rotation, show_timestamp)
                self._start_recording()
            self.stream.set_live_resolution(self.live_max_resolution)
            self._publish_runtime_state()

    async def _async_configure_paths(self):
        def resolve_paths():
            config_dir = self.hass.config.config_dir
            previous = self.entry.options.get(
                "legacy_recording_path", self.entry.options.get(CONF_RECORDING_PATH, LEGACY_RECORDING_PATH)
            )
            archive = recording_root(config_dir, previous or LEGACY_RECORDING_PATH)
            root = recording_root(config_dir, self.entry.options.get(CONF_RECORDING_PATH) or DEFAULT_RECORDING_PATH)
            if is_public_root(config_dir, root):
                root = recording_root(config_dir, DEFAULT_RECORDING_PATH)
            if is_public_root(config_dir, root):
                raise ValueError("Recording directory resolves to Home Assistant's public www directory")
            return root / self.entry.entry_id, archive

        self.recording_path, self.legacy_recording_path = await self.hass.async_add_executor_job(resolve_paths)

    def _background_task(self, coroutine, operation):
        return self.hass.async_create_background_task(coroutine, f"LegacyCam {operation} {self.address}")

    async def async_restore_recording(self, was_enabled):
        if not self._recording_saved:
            await self.async_set_recording_enabled(was_enabled)

    async def async_set_recording_enabled(self, enabled):
        async with self._recording_lock:
            if self._stopping or (enabled == self.recording_enabled and self._recording_saved):
                return

            await self._async_save_recording(enabled, time.time() if enabled else None)
            await self._async_apply_deadline()
            await self._cancel_task("_recording_task")
            self.recording_error = ""
            self._start_recording()
            self._publish_runtime_state()

    async def _async_save_recording(self, enabled, started_at):
        await self._recording_store.async_save({"enabled": enabled, "started_at": started_at})
        self._recording_saved = True
        self.recording_enabled = enabled
        self._recording_started_at = started_at

    def _clear_deadline(self):
        if self._cancel_timeout is not None:
            self._cancel_timeout()
            self._cancel_timeout = None

    async def _async_apply_deadline(self):
        self._clear_deadline()
        if not (self.recording_enabled and self.recording_duration_hours and self._recording_started_at):
            return
        remaining = self.recording_duration_hours * 3600 - (time.time() - self._recording_started_at)
        if remaining <= 0:
            await self._async_save_recording(False, None)
        else:
            self._cancel_timeout = async_call_later(self.hass, remaining, self._async_timeout_recording)

    async def _async_timeout_recording(self, _now):
        async with self._recording_lock:
            if self._stopping:
                return
            await self._async_apply_deadline()
            if not self.recording_enabled:
                await self._cancel_task("_recording_task")
                self.recording_error = ""
                self._publish_runtime_state()

    def _start_recording(self):
        if self.recording_enabled and not self._stopping:
            self._active_segment_seconds = self.recording_segment_seconds
            self._active_resolution = self.recording_max_resolution
            self._active_speed = self.recording_speed
            self._recording_task = self._background_task(self._recording_loop(), "recording")

    async def _recording_loop(self):
        queue = self.stream.subscribe(recording=True)
        first_frame = None
        try:
            while self.recording_enabled:
                try:
                    ffmpeg = await self.hass.async_add_executor_job(shutil.which, "ffmpeg")
                    if ffmpeg is None:
                        raise RuntimeError("FFmpeg was not found on the Home Assistant server")
                    first_frame = await record_stream(
                        self.hass, queue, self.recording_path, ffmpeg,
                        self._active_segment_seconds, self._recording_started,
                        max_resolution=self._active_resolution, speed=self._active_speed,
                        motion_state=self._recording_motion_state, first_frame=first_frame,
                        detection_observers=self.stream.detection_observers,
                    )
                except Exception as err:
                    first_frame = None
                    error = str(err) or type(err).__name__
                    if error != self.recording_error:
                        _LOGGER.warning("LegacyCam recording %s: %s", self.address, error)
                    self.recording_error = error
                    self._publish_runtime_state()
                    await asyncio.sleep(10)
        finally:
            self.stream.unsubscribe(queue)

    def _recording_motion_state(self):
        return self.stream.motion_detected, self._motion_sequence

    def _recording_started(self):
        self.recording_error = ""
        self._publish_runtime_state()

    async def _retention_loop(self):
        while True:
            try:
                await self.hass.async_add_executor_job(
                    prune_clips, self.recording_path, self.recording_retention_hours
                )
            except OSError as err:
                _LOGGER.warning("LegacyCam recording retention %s: %s", self.address, err)
            await asyncio.sleep(300)

    async def _async_update_data(self):
        return self._runtime_data()

    def _runtime_data(self):
        status = self.stream.status
        return {
            "online": self.stream.connected,
            "flash": bool(status.get("flash")),
            "uptime": status.get("uptime"),
            "version": status.get("version"),
            "stream_clients": status.get("stream_clients", int(self.stream.connected)),
            "motion_detection": self.motion_detection_enabled,
            "motion_timeout_enabled": self.motion_timeout_enabled,
            "motion_duration_hours": self.motion_duration_hours,
            "motion_elapsed_seconds": self.motion_elapsed_seconds,
            "motion_detected": self.motion_detected,
            "motion_score": self.motion_score,
            "detection_counts": self.stream.detection_counts(),
            "recording": self.recording_enabled,
            "recording_path": str(self.recording_path),
            "recording_error": self.recording_error,
            "recording_max_resolution": self.recording_max_resolution,
            "recording_duration_hours": self.recording_duration_hours,
            "recording_timeout_enabled": self.recording_timeout_enabled,
            "recording_elapsed_seconds": self.recording_elapsed_seconds,
            **self.connectivity,
        }

    def _publish_runtime_state(self):
        if self._stopping:
            return
        if (flash := self.stream.status.get("flash")) is not None:
            if self._last_flash_state is not None and flash != self._last_flash_state:
                self._motion_settle_until = time.monotonic() + _FLASH_EXPOSURE_SETTLE_SECONDS
            self._last_flash_state = flash
        online = self.stream.connected
        previous = self.connectivity["last_online"]
        if self.stream.health_known and online != previous and (previous is not None or online):
            counter = "online_count" if online else "offline_count"
            self.connectivity[counter] += 1
            self.connectivity["last_online"] = online
            self._connectivity_store.async_delay_save(lambda: dict(self.connectivity), 5)
        data = self._runtime_data()
        self.async_set_updated_data(data)
        self.notifications.update(data)

    async def async_set_flash(self, enabled):
        try:
            await self.stream.async_set_flash(enabled)
        except (OSError, TimeoutError) as err:
            raise HomeAssistantError(f"LegacyCam torch: {err or type(err).__name__}") from err

    async def async_set_motion_detection_enabled(self, enabled):
        async with self._motion_lock:
            if enabled and not self.motion_detection_allowed:
                raise HomeAssistantError("Motion detection is disabled in the camera options")
            if self._stopping or enabled == self.motion_detection_enabled:
                return
            await self._async_save_motion(time.time() if enabled else None)
            await self._async_apply_motion_deadline()
            if self.motion_detection_enabled:
                self._motion_task = self._background_task(self._motion_loop(), "motion")
            else:
                await self._async_stop_motion()
            self._publish_runtime_state()

    async def _async_save_motion(self, started_at):
        await self._motion_store.async_save({"started_at": started_at})
        self._motion_started_at = started_at

    def _clear_motion_deadline(self):
        if self._cancel_motion_timeout is not None:
            self._cancel_motion_timeout()
            self._cancel_motion_timeout = None

    async def _async_apply_motion_deadline(self):
        self._clear_motion_deadline()
        if not self.motion_detection_enabled or not self.motion_duration_hours:
            return
        remaining = self.motion_duration_hours * 3600 - (time.time() - self._motion_started_at)
        if remaining <= 0:
            await self._async_save_motion(None)
            await self._async_stop_motion()
        else:
            self._cancel_motion_timeout = async_call_later(self.hass, remaining, self._async_timeout_motion)

    async def _async_timeout_motion(self, _now):
        async with self._motion_lock:
            if self._stopping:
                return
            await self._async_apply_motion_deadline()
            self._publish_runtime_state()

    async def _async_stop_motion(self):
        await self._cancel_task("_motion_task")
        self.motion_detected = False
        self.stream.motion_detected = False
        self.motion_score = 0
        if self._motion_flash_owned:
            with contextlib.suppress(HomeAssistantError):
                await self.async_set_flash(False)
            self._motion_flash_owned = False

    async def _motion_loop(self):
        previous = None
        last_sample = 0
        settled_after = self._motion_settle_until
        queue = self.stream.subscribe(raw=True)
        try:
            while self.motion_detection_enabled:
                frame = await queue.get()
                if frame is None:
                    previous = None
                    self.motion_detected = False
                    self.motion_score = 0
                    self._publish_runtime_state()
                    continue
                now = time.monotonic()
                if now - last_sample < self.motion_sample_interval:
                    continue
                last_sample = now
                # The old exposure is no longer a valid motion baseline after a torch change.
                settle_until = self._motion_settle_until
                if settle_until != settled_after:
                    previous = None
                    settled_after = settle_until
                if now < settle_until:
                    await self._handle_motion_score(0)
                    continue
                signature = await self.hass.async_add_executor_job(_frame_signature, frame)
                if signature is None or settle_until != self._motion_settle_until:
                    continue
                if previous is not None:
                    await self._handle_motion_score(_frame_difference(previous, signature))
                previous = signature
        finally:
            self.stream.unsubscribe(queue)

    async def _handle_motion_score(self, score):
        detected = score >= self.motion_threshold
        changed = detected != self.motion_detected or int(score) != self.motion_score
        self.motion_score = int(score)
        self.motion_detected = detected
        self.stream.motion_detected = detected

        if detected:
            self._motion_sequence += 1
            self._flash_until = time.monotonic() + self.motion_flash_hold_seconds
            if self.stream.controls_available and not self._motion_flash_owned and not self.stream.status.get("flash"):
                with contextlib.suppress(HomeAssistantError):
                    await self.async_set_flash(True)
                    self._motion_flash_owned = True
        elif self._motion_flash_owned and time.monotonic() >= self._flash_until:
            with contextlib.suppress(HomeAssistantError):
                await self.async_set_flash(False)
                self._motion_flash_owned = False

        if changed:
            self._publish_runtime_state()

    async def _cancel_task(self, attribute):
        task = getattr(self, attribute)
        setattr(self, attribute, None)
        if task:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @property
    def recording_segment_seconds(self):
        return self.entry.options.get(CONF_RECORDING_SEGMENT_SECONDS, DEFAULT_RECORDING_SEGMENT_SECONDS)

    @property
    def rotation(self):
        value = str(self.entry.options.get(CONF_ROTATION, "0"))
        return int(value) if value in ROTATIONS else 0

    @property
    def recording_speed(self):
        value = self.entry.options.get(CONF_RECORDING_SPEED, "1x")
        return value if value in RECORDING_SPEEDS else "1x"

    @property
    def recording_max_resolution(self):
        if resolution_scope(self.entry.options) in ("recording", "both"):
            return self._selected_max_resolution
        return None

    @property
    def live_max_resolution(self):
        if resolution_scope(self.entry.options) in ("live", "both"):
            return self._selected_max_resolution
        return None

    @property
    def _selected_max_resolution(self):
        value = self.entry.options.get(CONF_RECORDING_MAX_RESOLUTION, DEFAULT_RECORDING_MAX_RESOLUTION)
        return value if value in RECORDING_RESOLUTIONS else DEFAULT_RECORDING_MAX_RESOLUTION

    @property
    def recording_timeout_enabled(self):
        return self.entry.options.get(
            CONF_RECORDING_TIMEOUT_ENABLED,
            bool(self.entry.options.get(CONF_RECORDING_DURATION_HOURS)),
        )

    @property
    def recording_duration_hours(self):
        if self.recording_timeout_enabled:
            return self.entry.options.get(CONF_RECORDING_DURATION_HOURS, DEFAULT_RECORDING_DURATION_HOURS)
        return 0

    @property
    def recording_elapsed_seconds(self):
        if self._recording_started_at is None:
            return 0
        return max(0, int(time.time() - self._recording_started_at))

    @property
    def recording_retention_hours(self):
        return self.entry.options.get(CONF_RECORDING_RETENTION_HOURS, DEFAULT_RECORDING_RETENTION_HOURS)

    @property
    def motion_detection_allowed(self):
        return self.entry.options.get("allow_motion_detection", True)

    @property
    def motion_detection_enabled(self):
        return self._motion_started_at is not None

    @property
    def motion_timeout_enabled(self):
        return self.entry.options.get(CONF_MOTION_TIMEOUT_ENABLED, False)

    @property
    def motion_duration_hours(self):
        if self.motion_timeout_enabled:
            return self.entry.options.get(CONF_MOTION_DURATION_HOURS, DEFAULT_MOTION_DURATION_HOURS)
        return 0

    @property
    def motion_elapsed_seconds(self):
        if self._motion_started_at is None:
            return 0
        return max(0, int(time.time() - self._motion_started_at))

    @property
    def motion_threshold(self):
        return self.entry.options.get(CONF_MOTION_THRESHOLD, DEFAULT_MOTION_THRESHOLD)

    @property
    def motion_sample_interval(self):
        return self.entry.options.get(CONF_MOTION_SAMPLE_INTERVAL, DEFAULT_MOTION_SAMPLE_INTERVAL)

    @property
    def motion_flash_hold_seconds(self):
        return self.entry.options.get(CONF_MOTION_FLASH_HOLD_SECONDS, DEFAULT_MOTION_FLASH_HOLD_SECONDS)


def _frame_signature(frame):
    try:
        from PIL import Image

        with Image.open(io.BytesIO(frame)) as image:
            grayscale = image.convert("L").resize((32, 24))
            return grayscale.tobytes()
    except Exception as err:
        _LOGGER.debug("LegacyCam frame decode failed: %s", err)
        return None


def _frame_difference(previous, current):
    if len(previous) != len(current) or not previous:
        return 0

    total = sum(abs(a - b) for a, b in zip(previous, current))
    return (total / len(previous)) / 255 * 100
