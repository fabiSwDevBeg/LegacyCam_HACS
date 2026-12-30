"""Play Home Assistant announcements and local audio on a Tuya camera."""

import asyncio
from contextlib import suppress
import logging
from pathlib import Path
import stat

from homeassistant.components import media_source, tts
from homeassistant.components.media_player import (
    BrowseError,
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.components.media_source.error import Unresolvable
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .tuya_talk import TalkSession
from .util import device_info, entity_key

_LOGGER = logging.getLogger(__name__)
_TTS_SOURCE = "media-source://tts/"
_LOCAL_SOURCE = "media-source://media_source"
_MAX_INPUT = 20 * 1024 * 1024
_BYTES_PER_SECOND = 32000
_MAX_SECONDS = 60
_PACKET_BYTES = 640


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities([LegacyCamSpeaker(coordinator, entry)])


class LegacyCamSpeaker(CoordinatorEntity, MediaPlayerEntity):
    _attr_has_entity_name = True
    _attr_translation_key = "speaker"
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.STOP |
        MediaPlayerEntityFeature.BROWSE_MEDIA
    )
    _attr_state = MediaPlayerState.IDLE

    def __init__(self, coordinator, entry):
        super().__init__(coordinator)
        self._attr_unique_id = f"legacycam_speaker_{entity_key(entry)}"
        self._attr_device_info = device_info(entry, entry.title)
        self._play_task = None

    @property
    def available(self):
        return self.coordinator.stream.audio_available

    async def async_browse_media(self, media_content_type=None, media_content_id=None):
        source_id = media_content_id or _LOCAL_SOURCE
        if source_id != _LOCAL_SOURCE and not source_id.startswith(_LOCAL_SOURCE + "/"):
            raise BrowseError("Choose audio from Home Assistant's local media library")
        return await media_source.async_browse_media(
            self.hass, source_id,
            content_filter=lambda item: item.can_expand or item.media_content_type.startswith("audio/"),
        )

    async def async_play_media(self, media_type, media_id, **kwargs):
        if not self.available:
            raise HomeAssistantError("LegacyCam speaker is unavailable")
        if self._play_task is not None or self.coordinator.stream.talk_session is not None:
            raise HomeAssistantError("LegacyCam speaker is already in use")
        ready = asyncio.get_running_loop().create_future()
        self._attr_state = MediaPlayerState.BUFFERING
        self.async_write_ha_state()
        self._play_task = self.hass.async_create_background_task(
            self._play(media_id, ready), "LegacyCam media playback",
        )
        self._play_task.add_done_callback(lambda _: ready.cancel())
        await ready

    async def async_media_stop(self):
        if (task := self._play_task) is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if self._play_task is task:
                self._play_task = None
                self._attr_state = MediaPlayerState.IDLE
                self.async_write_ha_state()

    async def async_will_remove_from_hass(self):
        await self.async_media_stop()
        await super().async_will_remove_from_hass()

    async def _play(self, media_id, ready):
        stream = self.coordinator.stream
        talk = None
        relay = None
        try:
            pcm = await _decode_audio(await self._read_media(media_id))
            if not self.available or stream.talk_session is not None:
                raise HomeAssistantError("LegacyCam speaker became unavailable or is already in use")
            talk = stream.talk_session = TalkSession(stream, None, self.entity_id)
            relay = self.hass.async_create_background_task(talk.run(), "LegacyCam media speaker")
            await talk.ready.wait()
            if not talk.started or talk.closed.is_set():
                raise HomeAssistantError("The camera did not open its speaker")
            self._attr_state = MediaPlayerState.PLAYING
            self.async_write_ha_state()
            if not ready.done():
                ready.set_result(None)
            for offset in range(0, len(pcm), _PACKET_BYTES):
                packet = pcm[offset:offset + _PACKET_BYTES].ljust(_PACKET_BYTES, b"\0")
                if not talk.write(packet):
                    break
                await asyncio.sleep(len(packet) / _BYTES_PER_SECOND)
            if not talk.closed.is_set():
                await asyncio.sleep(0.1)
        except (HomeAssistantError, Unresolvable, OSError, TimeoutError, ValueError) as err:
            if not ready.done():
                ready.set_exception(err if isinstance(err, HomeAssistantError) else
                                    HomeAssistantError("LegacyCam could not load or decode the audio"))
            else:
                _LOGGER.warning("LegacyCam media playback ended for %s", self.entity_id)
        finally:
            if not ready.done():
                ready.cancel()
            if talk is not None:
                talk.close()
                await relay
            self._play_task = None
            self._attr_state = MediaPlayerState.IDLE
            self.async_write_ha_state()

    async def _read_media(self, media_id):
        async with asyncio.timeout(30):
            if media_id.startswith(_TTS_SOURCE):
                _, data = await tts.async_get_media_source_audio(self.hass, media_id)
                return data
            if media_id.startswith(_LOCAL_SOURCE + "/"):
                media = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
                if media.path is not None and media.mime_type.startswith("audio/"):
                    return await self.hass.async_add_executor_job(
                        _read_local_audio, media.path, tuple(self.hass.config.media_dirs.values()),
                    )
        raise HomeAssistantError("Choose a TTS announcement or an audio file from Home Assistant's local media library")


def _read_local_audio(path, media_dirs):
    path = path.resolve(strict=True)
    if not any(path.is_relative_to(Path(directory).resolve()) for directory in media_dirs):
        raise HomeAssistantError("Audio must be inside a configured media directory")
    if not stat.S_ISREG(path.stat().st_mode):
        raise HomeAssistantError("Choose a regular audio file")
    with path.open("rb") as source:
        return source.read(_MAX_INPUT + 1)


async def _decode_audio(data):
    if not data or len(data) > _MAX_INPUT:
        raise HomeAssistantError("Choose audio smaller than 20 MB")
    process = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
        "-protocol_whitelist", "pipe", "-i", "pipe:0", "-map", "0:a:0",
        "-t", str(_MAX_SECONDS + 1), "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(20):
            pcm, _ = await process.communicate(data)
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode or not pcm:
        raise HomeAssistantError("Could not decode the audio")
    if len(pcm) > _MAX_SECONDS * _BYTES_PER_SECOND:
        raise HomeAssistantError("Choose audio up to 60 seconds")
    return pcm
