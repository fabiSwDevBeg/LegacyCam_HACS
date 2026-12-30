"""On-demand LAN talkback for Tuya cameras with the Avent transport."""

import asyncio
from base64 import b64decode
import contextlib
import logging
from struct import pack
import socket

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import DOMAIN
from .stream import PCM_HEADER
from .tuya_video import TuyaStreamHub, local_settings, reader_path

_LOGGER = logging.getLogger(__name__)
_FIRST_AUDIO_TIMEOUT = 10
_AUDIO_IDLE_TIMEOUT = 4


class TalkSession:
    def __init__(self, stream, connection, entity_id, subscription=None):
        self.stream = stream
        self.connection = connection
        self.entity_id = entity_id
        self.subscription = subscription
        self.closed = asyncio.Event()
        self.ready = asyncio.Event()
        self.writer = None
        self.started = False
        self.last_packet = None
        self.close_reason = None

    def allowed(self):
        return (self.stream.audio_available and (self.connection is None or
                self.connection.user.permissions.check_entity(self.entity_id, POLICY_CONTROL)))

    def close(self, reason=None):
        if reason and not self.closed.is_set():
            self.close_reason = reason
        self.closed.set()
        if self.writer is not None and not self.writer.is_closing():
            self.writer.write(b"\x00\x02")
            self.writer.close()

    def write(self, pcm):
        if self.closed.is_set() or not self.started or not self.allowed():
            self.close()
            return False
        self.last_packet = asyncio.get_running_loop().time()
        if self.writer.transport.get_write_buffer_size() < 8192:
            self.writer.write(pack("!H", len(pcm)) + pcm)
        return True

    async def run(self):
        process = None
        reason = "speaker_start_failed"
        try:
            hass = self.stream.hass
            program = await hass.async_add_executor_job(reader_path)
            settings = local_settings(self.stream.source)
            parent, child = socket.socketpair()
            try:
                with child:
                    fd = child.fileno()
                    process = await asyncio.create_subprocess_exec(
                        str(program), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
                        stderr=asyncio.subprocess.PIPE, pass_fds=(fd,),
                    )
                reader, self.writer = await asyncio.open_connection(sock=parent)
            except BaseException:
                parent.close()
                raise
            if self.closed.is_set() or not self.allowed():
                raise ConnectionError
            process.stdin.write(self.stream.reader_config(settings, fd, talkback=True))
            await process.stdin.drain()
            process.stdin.close()
            self.writer.write(b"\x00\x01")
            async with asyncio.timeout(30):
                reply = PCM_HEADER.unpack(await reader.readexactly(PCM_HEADER.size))
            if reply != (0, 1, 0) or not self.allowed():
                raise ConnectionError
            clock = asyncio.get_running_loop().time
            opened = clock()
            self.started = True
            self.ready.set()
            if self.connection is not None:
                self.connection.send_result(self.subscription)
            while not self.closed.is_set():
                if not self.allowed():
                    reason = "camera_unavailable"
                    break
                if process.returncode is not None:
                    reason = "speaker_disconnected"
                    break
                if self.last_packet is None and clock() - opened > _FIRST_AUDIO_TIMEOUT:
                    reason = "no_browser_audio"
                    break
                if self.last_packet is not None and clock() - self.last_packet > _AUDIO_IDLE_TIMEOUT:
                    reason = "browser_audio_stopped"
                    break
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.closed.wait(), 0.5)
        except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
            if self.connection is not None and not self.closed.is_set():
                self.connection.send_error(self.subscription, reason, "Tuya camera did not open its speaker")
        finally:
            interrupted = not self.closed.is_set() or self.close_reason is not None
            reason = self.close_reason or reason
            self.close()
            self.ready.set()
            if self.connection is not None:
                if self.started and interrupted:
                    self.connection.send_event(self.subscription, {"closed": True, "reason": reason})
                self.connection.subscriptions.pop(self.subscription, None)
            if process is not None:
                try:
                    _, diagnostics = await asyncio.wait_for(process.communicate(), timeout=2)
                except TimeoutError:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                    _, diagnostics = await process.communicate()
                if interrupted:
                    details = next(
                        (line.removeprefix("LegacyCam talkback: ") for line in diagnostics.decode(errors="replace").splitlines()
                         if line.startswith("LegacyCam talkback: ")),
                        "",
                    )
                    _LOGGER.warning("LegacyCam talkback for %s ended (%s) %s", self.entity_id, reason, details)
            self.stream.talk_session = None


def _tuya_stream(hass, entity_id):
    entry = er.async_get(hass).async_get(entity_id)
    if not entry or entry.platform != DOMAIN or entry.domain != "camera":
        return None
    runtime = hass.data[DOMAIN].get(entry.config_entry_id)
    stream = runtime["coordinator"].stream if runtime else None
    return stream if isinstance(stream, TuyaStreamHub) else None


@websocket_api.websocket_command({
    vol.Required("type"): "legacycam/tuya_talk/start",
    vol.Required("entity_id"): cv.entity_id,
})
@callback
def async_talk_start(hass, connection, msg):
    entity_id = msg["entity_id"]
    subscription = msg["id"]
    if not connection.user.permissions.check_entity(entity_id, POLICY_CONTROL):
        connection.send_error(subscription, "unauthorized", "Camera control permission required")
        return
    stream = _tuya_stream(hass, entity_id)
    if stream is None or not stream.audio_available:
        connection.send_error(subscription, "unavailable", "Tuya camera is unavailable")
        return
    if stream.talk_session is not None:
        connection.send_error(subscription, "busy", "A conversation is already open")
        return
    talk = stream.talk_session = TalkSession(stream, connection, entity_id, subscription)
    connection.subscriptions[subscription] = talk.close
    hass.async_create_background_task(talk.run(), "LegacyCam Tuya speaker")


@websocket_api.websocket_command({
    vol.Required("type"): "legacycam/tuya_talk/audio",
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("pcm"): vol.All(str, vol.Length(min=8, max=5464)),
})
@callback
def async_talk_audio(hass, connection, msg):
    stream = _tuya_stream(hass, msg["entity_id"])
    talk = stream.talk_session if stream is not None else None
    if talk is None or talk.connection is not connection:
        connection.send_error(msg["id"], "unavailable", "No conversation is open")
        return
    try:
        pcm = b64decode(msg["pcm"], validate=True)
    except ValueError:
        pcm = b""
    if not 4 <= len(pcm) <= 4096 or len(pcm) % 2:
        connection.send_error(msg["id"], "invalid_format", "Expected 16 kHz PCM")
    elif talk.write(pcm):
        connection.send_result(msg["id"])
    else:
        connection.send_error(msg["id"], "unavailable", "Conversation closed")
