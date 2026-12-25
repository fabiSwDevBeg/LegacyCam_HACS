"""One-time Smart Life authorization and a local-only Tuya IPC reader."""

import asyncio
from base64 import b64encode
import contextlib
from io import BytesIO
from ipaddress import IPv4Address, IPv4Network
import json
import logging
import os
from pathlib import Path
import platform
import socket
from struct import Struct
import time

from homeassistant.helpers import entity_registry as er

from .const import CONF_TUYA_ENTRY, CONF_TUYA_UID, CONF_VIDEO_PASSWORD
from .stream import LegacyCamStreamHub

_LOGGER = logging.getLogger(__name__)
TUYA_DOMAIN = "tuya_local"
_NETWORKS = tuple(IPv4Network(s) for s in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
_VERSIONS = {"3.22": "3.3", "3.42": "3.4", "3.52": "3.5"}
_AUDIO_HEADER = Struct("!III")


def validate_local_settings(values):
    """Only allow direct LAN devices supported by the video reader."""
    ip = IPv4Address(values.get("host", ""))
    version = str(values.get("protocol_version", "auto"))
    version = _VERSIONS.get(version, version)
    if not any(ip in network for network in _NETWORKS) or version not in ("auto", "3.3", "3.4", "3.5"):
        raise ValueError("Unsupported host or protocol")
    if not values.get("device_id") or not values.get("local_key") or values.get("device_cid"):
        raise ValueError("A directly connected device is required")
    return {"Host": str(ip), "Version": version, "DeviceID": values["device_id"], "LocalKey": values["local_key"]}


def local_settings(entry):
    """Read the current Tuya Local settings again on every reconnect."""
    if entry is None or entry.domain != TUYA_DOMAIN or entry.disabled_by:
        raise ValueError("Missing Tuya Local entry")
    return validate_local_settings({**entry.data, **entry.options})


def camera_entries(hass):
    result = {}
    registry = er.async_get(hass)
    for entry in hass.config_entries.async_entries(TUYA_DOMAIN):
        try:
            local_settings(entry)
        except ValueError:
            continue
        profile = entry.data.get("type", "").lower()
        if "camera" in profile or "doorbell" in profile or any(
            item.translation_key in ("night_vision", "camera_record", "motion_sensitivity")
            or item.domain == "camera" or item.unique_id.endswith("_camera_privacy")
            for item in er.async_entries_for_config_entry(registry, entry.entry_id)
        ):
            result[entry.entry_id] = entry
    return result


async def authorize(hass, device_id, values):
    """Obtain only the two fields needed for LAN video. No cloud video session."""
    def load_sdk():
        from tuya_ipc_p2p_sdk import TuyaIpcP2pClient
        return TuyaIpcP2pClient

    client_type = await hass.async_add_executor_job(load_sdk)
    async with asyncio.timeout(35), client_type(
        values["email"].strip(), values["password"], values["country_code"].strip().lstrip("+"),
        region=values["region"],
    ) as client:
        uid = await client.async_uid()
        # The SDK normally adds the local key to its result for cloud streaming.
        # It is not needed for this query and stays with Tuya Local.
        config = await client.async_stream_config(device_id, "")
        if not uid or not config.device_password:
            raise ValueError("No P2P credentials")
        return {CONF_TUYA_UID: uid, CONF_VIDEO_PASSWORD: config.device_password}


def reader_path():
    arch = {"aarch64": "arm64", "arm64": "arm64", "x86_64": "amd64"}.get(platform.machine())
    path = Path(__file__).parent / "bin" / f"tuya-video-{arch}"
    if platform.system() != "Linux" or not arch or not path.is_file() or path.is_symlink():
        raise FileNotFoundError("Tuya video helper unavailable")
    if not os.access(path, os.X_OK):
        path.chmod(0o755)
    return path


class _Decoder:
    def __init__(self):
        import av
        self.codec = av.CodecContext.create("h264", "r")
        self.next_frame = 0

    def decode(self, chunk):
        latest = None
        for packet in self.codec.parse(chunk):
            for frame in self.codec.decode(packet):
                latest = frame
        now = time.monotonic()
        if latest is None or now < self.next_frame:
            return None
        self.next_frame = now + 0.2
        output = BytesIO()
        latest.to_image().save(output, "JPEG", quality=85)
        return output.getvalue()


class TuyaStreamHub(LegacyCamStreamHub):
    def __init__(self, hass, entry, *, show_timestamp):
        self.entry = entry
        self.reference = entry.data[CONF_TUYA_ENTRY]
        self.registry = er.async_get(hass)
        self.audio_listeners = set()
        super().__init__(hass, entry.title, "", show_timestamp=show_timestamp)

    @property
    def source(self):
        return self.hass.config_entries.async_get_entry(self.reference)

    @property
    def address(self):
        source = self.source
        if source is None:
            return self.entry.title
        return source.options.get("host") or source.data.get("host")

    def _control_entity(self, domain, key):
        for item in er.async_entries_for_config_entry(self.registry, self.reference):
            if item.domain == domain and (item.translation_key == key or item.unique_id.endswith("_" + key)):
                return item.entity_id
        return None

    @property
    def night_vision_entity(self):
        return self._control_entity("select", "night_vision")

    def _can_stream(self):
        privacy = self._control_entity("switch", "camera_privacy")
        return not privacy or self.hass.states.is_state(privacy, "off")

    async def _read_audio(self, reader):
        while True:
            rate, channels, size = _AUDIO_HEADER.unpack(await reader.readexactly(_AUDIO_HEADER.size))
            if not (8000 <= rate <= 48000 and channels in (1, 2)
                    and 0 < size <= 65536 and size % (2 * channels) == 0):
                return
            samples = await reader.readexactly(size)
            if self.audio_listeners and self.connected and self._can_stream():
                packet = {"rate": rate, "channels": channels, "pcm": b64encode(samples).decode("ascii")}
                for listener in tuple(self.audio_listeners):
                    listener(packet)

    async def _session(self, settings):
        program = await self.hass.async_add_executor_job(reader_path)
        decoder = await self.hass.async_add_executor_job(_Decoder)
        parent, child = socket.socketpair()
        try:
            with child:
                audio_fd = child.fileno()
                process = await asyncio.create_subprocess_exec(
                    str(program), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, pass_fds=(audio_fd,),
                )
        except BaseException:
            parent.close()
            raise
        audio_task = None
        audio_writer = None
        try:
            audio_reader, audio_writer = await asyncio.open_connection(sock=parent)
            audio_task = asyncio.create_task(self._read_audio(audio_reader))
            audio_task.add_done_callback(lambda _: audio_writer.close())
            payload = {
                **settings, "UID": self.entry.data[CONF_TUYA_UID],
                "Password": self.entry.data[CONF_VIDEO_PASSWORD], "AudioFD": audio_fd,
            }
            process.stdin.write(json.dumps(payload).encode())
            await process.stdin.drain()
            process.stdin.close()
            deadline = time.monotonic() + 35
            while self._can_stream() and local_settings(self.source) == settings:
                async with asyncio.timeout_at(deadline):
                    chunk = await process.stdout.read(65536)
                if not chunk:
                    code = await process.wait()
                    raise ConnectionError({2: "settings", 3: "key", 4: "negotiation"}.get(code, "ended"))
                frame = await self.hass.async_add_executor_job(decoder.decode, chunk)
                if frame and self._can_stream():
                    await self._publish_frame(frame)
                    deadline = time.monotonic() + 8
        finally:
            if audio_writer is not None:
                audio_writer.close()
            else:
                parent.close()
            if audio_task is not None:
                audio_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, asyncio.IncompleteReadError, OSError):
                    await audio_task
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.terminate()
                try:
                    await asyncio.wait_for(process.communicate(), timeout=2)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    await process.communicate()

    async def _run(self):
        retry = 2
        while True:
            try:
                settings = local_settings(self.source)
                if not self._can_stream():
                    await asyncio.sleep(2)
                    continue
                await self._session(settings)
            except Exception as err:
                if self.connected:
                    retry = 2
                if retry == 2:
                    reason = str(err) if type(err) is ConnectionError else type(err).__name__
                    _LOGGER.warning("LegacyCam Tuya LAN video unavailable (%s), retrying", reason)
            finally:
                for listener in tuple(self.audio_listeners):
                    listener({"closed": True})
                self.audio_listeners.clear()
                self.health_known = True
                self._last_frame_at = None
                self._latest_frame = self._latest_display_frame = None
                self._set_online(False)
            await asyncio.sleep(retry)
            retry = min(60, retry * 2)
