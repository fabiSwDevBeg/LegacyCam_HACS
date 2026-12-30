"""Smoke test using Home Assistant Core, FFmpeg and a simulated LegacyCam on localhost."""

import asyncio
from base64 import b64encode
from importlib.metadata import version
from io import BytesIO
import os
from pathlib import Path
import shutil
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch
import wave

import aiohttp
import av
from PIL import Image

from homeassistant import bootstrap, loader
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.components import camera as ha_camera
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import entity_registry as er

from harness import clip_size, configure_options, start_flow, wait_for
from simulate_camera import DEFAULT_TOKEN, SimulatedCamera, jpeg_frame, part


def assert_timestamp(frame):
    # The white timestamp is the only bright part of the simulated red frame.
    with Image.open(BytesIO(frame)) as image:
        bounds = image.convert("L").point(lambda level: 255 if level > 200 else 0).getbbox()
        assert bounds is not None, "Missing timestamp"
        left, top, right, bottom = bounds
        assert image.width // 2 < left < right <= image.width
        assert image.height * 9 // 10 < top < bottom <= image.height


async def check_recording_speeds(hass):
    from custom_components.legacycam.recording import record_stream

    async def record(speed):
        output = Path(hass.config.config_dir) / speed
        queue = asyncio.Queue()
        frame = jpeg_frame("blue")

        async def feed_frames():
            for _ in range(24):
                queue.put_nowait(frame)
                await asyncio.sleep(0.21)
            queue.put_nowait(None)

        await asyncio.gather(
            feed_frames(),
            record_stream(hass, queue, output, "ffmpeg", 10, lambda: None, speed=speed),
        )
        clip, = output.glob("*.mp4")
        assert "●" not in clip.name
        with av.open(str(clip)) as container:
            return float(container.duration) / av.time_base

    speeds = ("1x", "0.5x", "2x", "3x")
    durations = await asyncio.gather(*(record(speed) for speed in speeds))
    for speed, duration in zip(speeds, durations):
        assert abs(duration - durations[0] / float(speed[:-1])) < 0.8, (speed, durations)
    print("Verified MP4 playback durations at all four speeds.")


class SourceCamera(ha_camera.Camera):
    _attr_name = "Kitchen"
    _attr_unique_id = "kitchen-smoke"
    _attr_should_poll = False
    jpeg = jpeg_frame("red")
    url = None

    async def async_camera_image(self, width=None, height=None):
        return self.jpeg

    async def stream_source(self):
        return self.url


async def check_options_http(hass, auth, entry, *, try_invalid_url=False):
    """Use the same schema serialization as the Home Assistant frontend."""
    async with aiohttp.ClientSession(base_url="http://127.0.0.1:8123", headers=auth) as client:
        endpoint = "/api/config/config_entries/options/flow"
        async with client.post(endpoint, json={"handler": entry.entry_id}) as response:
            assert response.status == 200, await response.text()
            flow = await response.json()
        assert flow["step_id"] == "init"
        sections = {field["name"]: field for field in flow["data_schema"]}
        assert {"video", "motion", "recording", "overlays", "notifications"} <= sections.keys()
        for name in ("overlays", "notifications"):
            group = sections[name]
            assert group["type"] == "expandable"
            assert "default" not in group, group  # An empty group default masks its fields.
            for field in group["schema"]:
                if field["name"] in entry.options:
                    assert field["default"] == entry.options[field["name"]], field
        if try_invalid_url:
            options = {name: {} for name in sections}
            options["motion"]["detector_url"] = "rtsp://legacycam-detector/detect"
            async with client.post(f"{endpoint}/{flow['flow_id']}", json=options) as response:
                assert response.status == 200, await response.text()
                result = await response.json()
            assert result["errors"] == {"base": "invalid_detector_url"}
        hass.config_entries.options.async_abort(flow["flow_id"])


async def check_ios_microphone(camera, camera_entity, auth, hass):
    async with aiohttp.ClientSession() as client, client.ws_connect("http://127.0.0.1:8123/api/websocket") as ws:
        assert (await ws.receive_json(timeout=3))["type"] == "auth_required"
        await ws.send_json({"type": "auth", "access_token": auth["Authorization"].split()[1]})
        assert (await ws.receive_json(timeout=3))["type"] == "auth_ok"
        subscribe = {"type": "legacycam/audio/subscribe", "entity_id": camera_entity}
        await ws.send_json({"id": 1, **subscribe})
        assert (await ws.receive_json(timeout=3))["error"]["code"] == "unavailable"
        camera.microphone = True
        await wait_for(lambda: hass.states.get(camera_entity).attributes["legacycam_audio"])
        await ws.send_json({"id": 2, **subscribe})
        assert (await ws.receive_json(timeout=3))["success"]
        event = await ws.receive_json(timeout=3)
        assert event["event"] == {"rate": 8000, "channels": 1, "pcm": b64encode(b"\x01\x00" * 160).decode()}

        # A second card and the video clients all receive media from the same phone socket.
        await ws.send_json({"id": 3, **subscribe})
        async with asyncio.timeout(3):
            while True:
                event = await ws.receive_json()
                if event["id"] == 3 and event["type"] == "event":
                    assert event["event"]["rate"] == 8000
                    break
        assert camera.requests.count(b"/stream") == 1
        assert camera.max_streams == 1
        camera.microphone = False
        async with asyncio.timeout(3):
            while True:
                event = await ws.receive_json()
                if event.get("event") == {"closed": True}:
                    break
        await wait_for(lambda: not hass.states.get(camera_entity).attributes["legacycam_audio"])
        assert camera.requests.count(b"/stream") == 1


async def check_tuya(hass, auth_headers):
    from custom_components.legacycam import config_flow, tuya_talk, tuya_video

    if (Path(tuya_video.__file__).parent / "bin").is_dir():
        program = await hass.async_add_executor_job(tuya_video.reader_path)
        proc = await asyncio.create_subprocess_exec(str(program), stdin=asyncio.subprocess.PIPE)
        await proc.communicate(b"{}")
        assert proc.returncode == 2

    source = SimpleNamespace(
        domain="tuya_local", title="LSC", entry_id="test-source", disabled_by=None,
        data={"host": "192.168.1.10", "device_id": "device", "local_key": "0123456789abcdef",
              "protocol_version": 3.52}, options={},
    )
    assert tuya_video.local_settings(source)["Version"] == "3.5"
    source.options = {"host": "192.168.1.11"}
    assert tuya_video.local_settings(source)["Host"] == "192.168.1.11"
    night = SimpleNamespace(domain="select", translation_key="night_vision", entity_id="select.kitchen_night")
    privacy = SimpleNamespace(domain="switch", translation_key=None, unique_id="test_camera_privacy",
                              entity_id="switch.kitchen_privacy")
    hass.states.async_set(privacy.entity_id, "on")
    original = er.async_entries_for_config_entry

    def entities(registry, key):
        return [night, privacy] if key == source.entry_id else original(registry, key)

    # Simulate both outputs of the LAN helper. No cloud login or live keys.
    helper = Path(hass.config.config_dir) / "fake-reader"
    helper.write_text(
        '#!/usr/bin/env python3\n'
        'import json, os, struct, sys, time\n'
        'from pathlib import Path\n'
        'with Path(__file__ + ".sessions").open("a") as log:\n'
        '    log.write("session\\n")\n'
        'config = json.load(sys.stdin)\n'
        'fd = config["AudioFD"]\n'
        'if config.get("Talkback"):\n'
        '    with os.fdopen(fd, "rb") as control:\n'
        '        assert control.read(2) == b"\\x00\\x01"\n'
        '        os.write(fd, struct.pack("!III", 0, 1, 0))\n'
        '        with Path(__file__ + ".voice").open("wb") as voice:\n'
        '            while (size := struct.unpack("!H", control.read(2))[0]) != 2:\n'
        '                voice.write(control.read(size))\n'
        '                voice.flush()\n'
        '    sys.exit(0)\n'
        'if os.fork() == 0:\n'
        '    os.close(1)\n'
        '    packet = struct.pack("!III", 8000, 1, 320) + b"\\x01\\x00" * 160\n'
        '    try:\n'
        '        while True:\n'
        '            os.write(fd, packet)\n'
        '            time.sleep(0.02)\n'
        '    except BrokenPipeError:\n'
        '        os._exit(0)\n'
        'os.close(fd)\n'
        'os.execlp("ffmpeg", "ffmpeg", "-v", "error", "-re", "-f", "lavfi", "-i",\n'
        '          "color=red:s=320x240:r=8", "-c:v", "libx264", "-tune",\n'
        '          "zerolatency", "-f", "h264", "pipe:1")\n'
    )
    helper.chmod(0o700)
    real_get_entry = hass.config_entries.async_get_entry

    def get_entry(manager, entry_id):
        return source if entry_id == source.entry_id else real_get_entry(entry_id)

    with (
        patch.object(type(hass.config_entries), "async_get_entry", get_entry),
        patch.object(er, "async_entries_for_config_entry", entities),
        patch.object(config_flow, "camera_entries", return_value={source.entry_id: source}),
        patch.object(config_flow, "authorize", return_value={"tuya_uid": "uid", "video_password": "video"}) as auth,
        patch.object(tuya_video.TuyaStreamHub, "source", source),
        patch.object(config_flow, "reader_path", return_value=helper),
        patch.object(tuya_video, "reader_path", return_value=helper),
        patch.object(tuya_talk, "reader_path", return_value=helper),
    ):
        flow = await start_flow(hass, "tuya_local")
        configure = hass.config_entries.flow.async_configure
        await configure(flow["flow_id"], {"next_step_id": "tuya_existing"})
        video = await configure(flow["flow_id"], {"tuya_entry": source.entry_id})
        assert video["step_id"] == "tuya_video"
        result = await configure(flow["flow_id"], {
            "email": "test@example.org", "password": "transient",
            "region": "eu", "country_code": "39",
        })
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        entry = result["result"]
        await check_options_http(hass, auth_headers, entry)
        assert not {"email", "password", "local_key", "device_id", "host"} & entry.data.keys()
        coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
        assert not coordinator.stream._can_stream()
        hass.states.async_set(privacy.entity_id, "off")
        await wait_for(lambda: coordinator.stream.connected)
        key = entry.data["entity_key"]
        camera = er.async_get(hass).async_get_entity_id("camera", "legacycam", f"legacycam_{key}")
        assert hass.states.get(camera).attributes["night_vision_entity"] == night.entity_id
        assert hass.states.get(camera).attributes["legacycam_audio"] is True
        async with (
            aiohttp.ClientSession() as client,
            client.ws_connect("http://127.0.0.1:8123/api/websocket") as ws,
        ):
            assert (await ws.receive_json())["type"] == "auth_required"
            await ws.send_json({"type": "auth", "access_token": auth_headers["Authorization"].split()[1]})
            assert (await ws.receive_json())["type"] == "auth_ok"
            assert not coordinator.stream.audio_listeners
            await ws.send_json({"id": 1, "type": "legacycam/audio/subscribe", "entity_id": camera})
            assert (await ws.receive_json())["success"]
            message = await ws.receive_json(timeout=3)
            assert message["event"] == {"rate": 8000, "channels": 1, "pcm": b64encode(b"\x01\x00" * 160).decode()}
            assert len(coordinator.stream.audio_listeners) == 1
            await ws.send_json({"id": 2, "type": "legacycam/tuya_talk/start", "entity_id": camera})
            async def result_for(request_id):
                async with asyncio.timeout(5):
                    while True:
                        event = await ws.receive_json()
                        if event["type"] == "result" and event["id"] == request_id:
                            return event
            assert (await result_for(2))["success"]
            command = {"type": "legacycam/tuya_talk/audio", "entity_id": camera}
            pcm = b"\x01\x00" * 640
            await ws.send_json({"id": 3, **command, "pcm": b64encode(pcm).decode()})
            assert (await result_for(3))["success"]
            voice = helper.with_suffix(".voice")
            await wait_for(lambda: voice.exists() and voice.stat().st_size == len(pcm))
            assert voice.read_bytes() == pcm
            await ws.send_json({"id": 4, "type": "unsubscribe_events", "subscription": 2})
            assert (await result_for(4))["success"]
            await wait_for(lambda: coordinator.stream.talk_session is None)
        await wait_for(lambda: not coordinator.stream.audio_listeners)
        with Image.open(BytesIO(await coordinator.stream.async_get_frame())) as image:
            assert image.getpixel((0, 0))[0] > 230
        await coordinator.async_set_motion_detection_enabled(True)
        await coordinator.async_set_recording_enabled(True)
        viewer_one = coordinator.stream.subscribe()
        viewer_two = coordinator.stream.subscribe()
        try:
            assert await viewer_one.get() and await viewer_two.get()
            assert helper.with_suffix(".sessions").read_text().splitlines() == ["session", "session"]
        finally:
            coordinator.stream.unsubscribe(viewer_one)
            coordinator.stream.unsubscribe(viewer_two)
        await coordinator.async_set_recording_enabled(False)
        player = er.async_get(hass).async_get_entity_id("media_player", "legacycam", f"legacycam_speaker_{key}")
        assert hass.states.get(player).state == "idle"
        media = Path(hass.config.media_dirs["local"]) / "test-announcement.wav"
        media.parent.mkdir(exist_ok=True, parents=True)
        with wave.open(str(media), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x01" * 16000)
        await hass.services.async_call("media_player", "play_media", {
            "entity_id": player, "media_content_type": "music",
            "media_content_id": f"media-source://media_source/local/{media.name}",
        }, blocking=True)
        assert hass.states.get(player).state == "playing"
        await wait_for(lambda: voice.exists() and voice.stat().st_size >= 640 and voice.read_bytes()[:2] == b"\x00\x01")
        await hass.services.async_call("media_player", "media_stop", {"entity_id": player}, blocking=True)
        assert hass.states.get(player).state == "idle"
        assert coordinator.stream.talk_session is None

        from homeassistant.components import tts

        with patch.object(tts, "async_get_media_source_audio", return_value=("wav", media.read_bytes())) as speak:
            tts_id = "media-source://tts/test-announcement"
            await hass.services.async_call("media_player", "play_media", {
                "entity_id": player, "media_content_type": "music", "media_content_id": tts_id,
            }, blocking=True)
            speak.assert_awaited_once_with(hass, tts_id)
            await wait_for(lambda: hass.states.get(player).state == "idle")
        assert coordinator.stream.connected
        assert coordinator.stream.talk_session is None
        options = await hass.config_entries.options.async_init(entry.entry_id)
        await configure_options(hass, options, {"motion_duration_hours": 3})
        assert not {"ip", "access_token", "motion_flash_hold_seconds", "snapshot_interval"} & entry.options.keys()
        hass.states.async_set(privacy.entity_id, "on")
        await wait_for(lambda: not coordinator.stream.connected)
        assert coordinator.stream._fresh_frame() is None
        await hass.config_entries.async_reload(entry.entry_id)
        auth.assert_awaited_once()
        assert await hass.config_entries.async_unload(entry.entry_id)
        flow = await start_flow(hass, "tuya_local")
        await configure(flow["flow_id"], {"next_step_id": "tuya_existing"})
        duplicate = await configure(flow["flow_id"], {"tuya_entry": source.entry_id})
        assert duplicate["reason"] == "already_configured"
    if not (Path(hass.config.config_dir) / "custom_components/tuya_local").exists():
        missing = await start_flow(hass, "tuya_local")
        assert missing.get("reason") == "missing_tuya_local", missing
    print("Verified Tuya configuration, LAN video and talkback, TTS and local media playback, privacy and night vision.")


async def check_source(hass, auth, iphone):
    source = SourceCamera()
    await hass.data[ha_camera.DATA_COMPONENT].async_add_entities([source])
    flows = hass.config_entries.flow
    flow = await start_flow(hass, "home_assistant")
    try:
        await flows.async_configure(flow["flow_id"], {"source_camera": iphone})
    except InvalidData:
        pass
    else:
        raise AssertionError("LegacyCam accepted another LegacyCam as input")
    result = await flows.async_configure(flow["flow_id"], {"source_camera": source.entity_id})
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    entry = result["result"]
    flow = await start_flow(hass, "home_assistant")
    duplicate = await flows.async_configure(flow["flow_id"], {"source_camera": source.entity_id})
    assert duplicate["reason"] == "already_configured", duplicate
    registry = er.async_get(hass)
    key = entry.data["entity_key"]
    camera = registry.async_get_entity_id("camera", "legacycam", f"legacycam_{key}")
    motion = registry.async_get_entity_id("switch", "legacycam", f"legacycam_motion_detection_{key}")
    detected = registry.async_get_entity_id("binary_sensor", "legacycam", f"legacycam_motion_{key}")
    assert not registry.async_get_entity_id("switch", "legacycam", f"legacycam_flash_{key}")
    assert registry.async_get(camera).device_id == registry.async_get(motion).device_id
    notifications = []
    face_only_notifications = []

    async def notify_test_phone(service):
        notifications.append(service.data["message"])

    async def notify_faces_only(service):
        face_only_notifications.append(service.data["message"])

    hass.services.async_register("notify", "mobile_app_legacycam_test", notify_test_phone)
    hass.services.async_register("notify", "mobile_app_legacycam_faces", notify_faces_only)
    options = await hass.config_entries.options.async_init(entry.entry_id)
    updated = await configure_options(hass, options, {
        "snapshot_interval": 0.25, "motion_sample_interval": 0.2, "recording_retention_hours": 1,
        "notify_motion_targets": ["mobile_app_legacycam_test"],
        "notify_faces_targets": ["mobile_app_legacycam_test", "mobile_app_legacycam_faces"],
        "notify_people_targets": ["mobile_app_legacycam_test"],
    })
    assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
    assert not {"ip", "access_token", "motion_flash_hold_seconds"} & entry.options.keys()
    assert entry.options["resolution_scope"] == "none"
    assert entry.options["recording_max_resolution"] == "720p"
    coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
    await wait_for(lambda: coordinator.stream.connected)
    async with aiohttp.ClientSession(base_url="http://127.0.0.1:8123", headers=auth) as client:
        async with client.get("/api/legacycam/cameras") as response:
            cam = next(c for c in (await response.json())["cameras"] if c["id"] == entry.entry_id)
            assert cam["address"] == source.entity_id
            assert hass.states.get(cam["connectivity"]).state == "on"
        async with client.get(f"/api/camera_proxy/{camera}") as response:
            assert await response.read() == source.jpeg
        async with client.get(f"/api/camera_proxy_stream/{camera}") as preview:
            assert await preview.content.readline() == b"--frame\r\n"
            for switch in (motion, cam["recording"]):
                await hass.services.async_call("switch", "turn_on", {"entity_id": switch}, blocking=True)
            await asyncio.sleep(0.5)
            source.jpeg = jpeg_frame("black")
            await wait_for(lambda: hass.states.get(detected).state == "on")
            await wait_for(lambda: any("Motion detected" in item for item in notifications))
            await wait_for(lambda: any(coordinator.recording_path.glob("*.mp4.part")))
            started = coordinator._recording_started_at
            recording_task = coordinator._recording_task
            options = await hass.config_entries.options.async_init(entry.entry_id)
            await configure_options(hass, options, {"recording_max_resolution": "144p"}
            )
            await hass.async_block_till_done()
            assert coordinator._recording_task is recording_task
            assert coordinator.recording_max_resolution is None
            options = await hass.config_entries.options.async_init(entry.entry_id)
            await configure_options(hass, options, {"resolution_scope": "recording"}
            )
            await wait_for(lambda: hass.states.get(cam["recording"]).attributes.get("max_resolution") == "144p")
            assert coordinator._recording_started_at == started
            await wait_for(lambda: coordinator._recording_task not in (None, recording_task))
            original, = coordinator.recording_path.glob("*.mp4")
            assert original.name.endswith("_●_0p0f.mp4")
            endpoint = f"/api/legacycam/recordings/{entry.entry_id}/camera"
            async with client.get(endpoint, params={"start": time.time() - 60, "end": time.time()}) as response:
                response.raise_for_status()
                assert (await response.json())["clips"][0]["motion"] is True
            async with client.get(endpoint, params={"clip": original.name}) as response:
                response.raise_for_status()
                signed = (await response.json())["url"]
            async with client.get(signed, headers={"Range": "bytes=0-31"}) as response:
                assert response.status == 206, await response.text()
            async with client.get(f"/api/legacycam/preview/{entry.entry_id}?rotation=90") as response:
                response.raise_for_status()
                with Image.open(BytesIO(await response.read())) as preview_image:
                    assert preview_image.size == (288, 352)
            assert await hass.async_add_executor_job(clip_size, original) == (352, 288)
            async with client.get(f"/api/camera_proxy/{camera}") as response:
                assert await response.read() == source.jpeg
            await asyncio.sleep(1)
            await hass.services.async_call("switch", "turn_off", {"entity_id": cam["recording"]}, blocking=True)
            clip, = set(coordinator.recording_path.glob("*.mp4")) - {original}
            assert await hass.async_add_executor_job(clip_size, clip) == (176, 144)
            assert b"ftyp" in clip.read_bytes()[:32]
            old = clip.with_name("legacycam_20000101_010101.mp4")
            old.touch()
            os.utime(old, (1, 1))
            source._attr_available = False
            source.async_write_ha_state()
            await wait_for(lambda: not coordinator.stream.connected)
            source._attr_available = True
            source.async_write_ha_state()
            await wait_for(lambda: coordinator.stream.connected)
    # A stream-only source must work without the snapshot endpoint.
    original_connections = 0

    from aiohttp import web

    vision_requests = []
    vision_response = {"faces": [[0.1, 0.1, 0.5, 0.5]], "people": [[0.5, 0.3, 0.8, 0.8]]}
    vision_status = 200

    async def fake_detector(request):
        assert request.query["kinds"] == "faces,people"
        assert (await request.read()).startswith(b"\xff\xd8")
        vision_requests.append(True)
        return web.json_response(vision_response, status=vision_status)

    app = web.Application()
    app.router.add_post("/detect", fake_detector)
    detector = web.AppRunner(app)
    await detector.setup()
    site = web.TCPSite(detector, "127.0.0.1", 0)
    await site.start()
    port = detector.addresses[0][1]

    async def serve_video(reader, writer):
        nonlocal original_connections
        original_connections += 1
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\n\r\n")
            while True:
                writer.write(part("image/jpeg", jpeg_frame("blue")))
                await writer.drain()
                await asyncio.sleep(0.1)
        except ConnectionError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(serve_video, "127.0.0.1", 0)
    try:
        source.url = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/video"
        source.jpeg = None
        await hass.config_entries.async_reload(entry.entry_id)
        coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
        await wait_for(lambda: not old.exists())
        assert coordinator.recording_max_resolution == "144p"
        assert clip.exists()
        await wait_for(lambda: coordinator.stream.connected)
        with Image.open(BytesIO(await coordinator.stream.async_get_frame())) as image:
            assert image.getpixel((0, 0))[2] > 230
        options = await hass.config_entries.options.async_init(entry.entry_id)
        result = await configure_options(hass, options, {
            "detector_url": f"http://127.0.0.1:{port}/detect",
            "detect_faces": True, "detect_people": True,
            "show_faces": True, "record_people": True,
        })
        assert result["type"] is FlowResultType.CREATE_ENTRY, result
        await wait_for(lambda: bool(coordinator.stream.detections.get("faces")))
        await wait_for(lambda: any("People detected (1)" in item and "Faces detected (1)" in item for item in notifications))
        assert sum("Faces detected" in item for item in notifications) == 1
        await wait_for(lambda: len(face_only_notifications) == 1)
        assert face_only_notifications == ["Faces detected (1)"]
        await coordinator.async_set_motion_detection_enabled(True)
        await coordinator.async_set_recording_enabled(True)
        async with aiohttp.ClientSession(base_url="http://127.0.0.1:8123", headers=auth) as client:
            async with (
                client.get(f"/api/camera_proxy_stream/{camera}") as first,
                client.get(f"/api/camera_proxy_stream/{camera}") as second,
            ):
                assert await first.content.readline() == await second.content.readline() == b"--frame\r\n"
                assert original_connections == 1
                assert vision_requests
                def pixel(frame, x, y):
                    with Image.open(BytesIO(frame)) as image:
                        return image.getpixel((x, y))
                await asyncio.sleep(.4)
                live = coordinator.stream._fresh_frame()
                saved = coordinator.stream._fresh_frame(recording=True)
                assert live != saved
                assert pixel(live, 35, 29)[1] > 100  # Cyan face rectangle.
                assert pixel(saved, 35, 29)[1] < 60
                assert pixel(saved, 220, 86)[1] > 100  # Green person rectangle.
                assert pixel(live, 220, 86)[1] < 60

        faces = registry.async_get_entity_id("sensor", "legacycam", f"legacycam_faces_found_{key}")
        people = registry.async_get_entity_id("sensor", "legacycam", f"legacycam_people_found_{key}")
        assert hass.states.get(faces).state == hass.states.get(people).state == "1"
        # Observe a detector update with the recorder actively accepting frames.
        observed = len(vision_requests)
        await wait_for(lambda: len(vision_requests) > observed + 1)
        vision_response = {"faces": [], "people": []}
        await wait_for(lambda: hass.states.get(faces).state == hass.states.get(people).state == "0")
        notification_switch = registry.async_get_entity_id("switch", "legacycam", f"legacycam_notify_enabled_{key}")
        assert hass.states.get(notification_switch).state == "on"
        await hass.services.async_call("switch", "turn_off", {"entity_id": notification_switch}, blocking=True)
        assert hass.states.get(notification_switch).state == "off"
        assert entry.options["notify_enabled"] is False
        assert entry.options["notify_faces_targets"] == ["mobile_app_legacycam_test", "mobile_app_legacycam_faces"]
        await check_options_http(hass, auth, entry)
        vision_status = 503
        await wait_for(lambda: hass.states.get(faces).state == hass.states.get(people).state == "unavailable")
        vision_response = {"faces": [[0.1, 0.1, 0.5, 0.5]], "people": []}
        vision_status = 200
        await wait_for(lambda: hass.states.get(faces).state == "1" and hass.states.get(people).state == "0")
        await hass.async_block_till_done()
        assert len(face_only_notifications) == 1
        await hass.services.async_call("switch", "turn_on", {"entity_id": notification_switch}, blocking=True)
        assert hass.states.get(notification_switch).state == "on"
        await hass.async_block_till_done()
        assert len(face_only_notifications) == 1  # Resuming does not replay detections.
        vision_response = {"faces": [], "people": []}
        await wait_for(lambda: hass.states.get(faces).state == "0")
        vision_response = {"faces": [[0.1, 0.1, 0.5, 0.5]], "people": []}
        await wait_for(lambda: len(face_only_notifications) == 2)
        await coordinator.async_set_recording_enabled(False)
        endpoint = f"/api/legacycam/security/{entry.entry_id}"
        async with aiohttp.ClientSession(base_url="http://127.0.0.1:8123", headers=auth) as client:
            async with client.get(endpoint) as response:
                response.raise_for_status()
                result = await response.json()
            cards = {card["kind"]: card for card in result["cards"]}
            assert cards.keys() == {"people", "faces"}
            person = cards["people"]
            face = cards["faces"]
            assert person["clip"].endswith("_1p1f.mp4")
            assert face["image"] and person["image"]
            clips_url = f"/api/legacycam/recordings/{entry.entry_id}/camera"
            async with client.get(clips_url, params={"start": time.time() - 180, "end": time.time()}) as response:
                response.raise_for_status()
                annotated = next(clip for clip in (await response.json())["clips"] if clip["name"] == person["clip"])
                assert annotated["people"] == annotated["faces"] == 1
            async def submit(card, label):
                async with client.post(endpoint, json={
                    "clip": card["clip"], "index": card["index"], "label": label,
                }) as response:
                    response.raise_for_status()
            await submit(person, "false")
            await submit(face, "true")
            from custom_components.legacycam.review import ReviewFeedback, matching_label, review_path

            persisted = ReviewFeedback(hass, f"legacycam.{entry.entry_id}.vision_feedback")
            await persisted.async_load()
            assert {example["label"] for example in persisted.examples} == {"true", "false"}
            # Model another clip with the same view to check both similarity labels.
            original = coordinator.recording_path / person["clip"]
            duplicate = original.with_name("20260101_010101_aaaaaaaaaaaa_1p1f.mp4")
            duplicate = duplicate.with_name("legacycam_" + duplicate.name)
            duplicate.touch()
            shutil.copyfile(review_path(original), review_path(duplicate))
            confirmed = {"kind": "faces", "box": [0.1, 0.1, 0.4, 0.4],
                         "signature": bytes(60 + (i * 13) % 80 for i in range(300)), "label": "true"}
            brightened = {**confirmed, "signature": bytes(value + 25 for value in confirmed["signature"])}
            assert matching_label(brightened, [confirmed]) is None
            assert matching_label(brightened, [confirmed], for_review=True) == "true"
            different_region = {**brightened, "box": [0.6, 0.6, 0.9, 0.9]}
            assert matching_label(different_region, [confirmed], for_review=True) is None
            async with client.get(endpoint) as response:
                response.raise_for_status()
                assert not (await response.json())["cards"]
            async with client.get(endpoint, params={"reviewed": "1"}) as response:
                response.raise_for_status()
                shown = (await response.json())["cards"]
                assert {item["similar"] for item in shown if item["clip"] == duplicate.name} == {"true", "false"}
            vision_response = {"faces": [[0.1, 0.1, 0.5, 0.5]], "people": [[0.5, 0.3, 0.8, 0.8]]}
            request_count = len(vision_requests)
            await wait_for(lambda: len(vision_requests) > request_count + 1)
            assert hass.states.get(faces).state == "1"
            assert hass.states.get(people).state == "0"
            await submit(person, None)
            await wait_for(lambda: hass.states.get(people).state == "1")
            payload = {"clip": original.name, "kind": "faces", "time": 0, "box": [0.1, 0.1, 0.5, 0.7]}
            async with client.post(endpoint + "/positive", json={**payload, "box": [0, 0, 0, 0]}) as response:
                assert response.status == 400
            async with client.post(endpoint + "/positive", json=payload) as response:
                assert response.status == 200, await response.text()
                manual_index = (await response.json())["index"]
            async with client.get(endpoint, params={"reviewed": "1"}) as response:
                response.raise_for_status()
                cards = (await response.json())["cards"]
                manual = next(item for item in cards if item["clip"] == original.name and item["index"] == manual_index)
                assert manual["kind"] == "faces" and manual["label"] == "true" and manual["image"]
            from custom_components.legacycam import calibration as calibration_module

            calibration_url = endpoint + "/calibration"
            async def calibrate(action, *, status=200, **options):
                async with client.post(calibration_url, json={"action": action, **options}) as response:
                    assert response.status == status, await response.text()
                    if status == 200:
                        return await response.json()

            capture = coordinator.review.calibration
            with patch.object(calibration_module, "_SECONDS", 5), patch.object(calibration_module, "_MIN_FRAMES", 3):
                vision_response = {"faces": [], "people": [[0.05, 0.6, 0.25, 0.95]]}
                assert (await calibrate("empty"))["remaining"] == 5
                await wait_for(lambda: capture.status(coordinator.calibration_context)["ready"], timeout=8)
                vision_response = {"faces": [[0.1, 0.1, 0.5, 0.5]], "people": [[0.5, 0.3, 0.8, 0.8]]}
                await calibrate("person")
                await wait_for(lambda: capture.status(coordinator.calibration_context)["ready"], timeout=8)
                first_pair = await calibrate("save")
                assert first_pair["saved"] >= 3
                assert first_pair["slot"] == 1
            await persisted.async_load()
            calibrated = [item for item in persisted.examples if "rotation" in item]
            assert {(item["kind"], item["label"]) for item in calibrated} == {
                ("people", "false"), ("people", "true"), ("faces", "true"),
            }
            assert any(item["clip"] == original.name for item in persisted.examples)
            assert coordinator.motion_detection_enabled

            # Upgrade a saved 1.8.7 calibration in place and fill the remaining slots.
            await coordinator.review._save(tuple(
                {key: value for key, value in item.items() if key != "calibration_slot"}
                for item in persisted.examples
            ))
            await coordinator.review.async_load()
            async with client.get(calibration_url) as response:
                state = await response.json()
                assert state["saved_slots"] == [1] and state["max_slots"] == 5
            with patch.object(capture, "examples", return_value=calibrated):
                for slot in range(2, 6):
                    assert (await calibrate("save"))["slot"] == slot
                await calibrate("save", status=409)
                await calibrate("save", slot=6, status=409)
                await calibrate("save", slot=2, status=409)
            replaced = {**calibrated[0], "signature": b"\x7f" * 300}
            with patch.object(capture, "examples", return_value=[replaced]):
                assert (await calibrate("save", slot=2, replace=True))["saved"] == 1
            await persisted.async_load()
            assert persisted.calibration_slots == [1, 2, 3, 4, 5]
            assert len([item for item in persisted.examples if item.get("calibration_slot") == 2]) == 1
            assert any(item["clip"] == original.name for item in persisted.examples)

        options = await hass.config_entries.options.async_init(entry.entry_id)
        await configure_options(hass, options, {"detect_faces": False, "detect_people": False})
        await wait_for(lambda: hass.states.get(faces).state == hass.states.get(people).state == "unavailable")
        assert original_connections == 1
        await coordinator.async_set_recording_enabled(False)
        assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        server.close()
        server.close_clients()
        await server.wait_closed()
        await detector.cleanup()
    print("Verified review, two-stage calibration on the shared stream, and per-camera notifications.")


def check_review_summary():
    from custom_components.legacycam.review import _encode, _write_samples, review_page, review_summary

    sample = {"kind": "people", "box": [0.1, 0.1, 0.4, 0.4], "signature": bytes(range(150)) * 2,
              "score": 0.49, "image": "example"}
    different = {**sample, "signature": bytes(reversed(sample["signature"])), "score": 0.61}
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        for timestamp, crop in [
            ("20261225_100100", sample), ("20261225_100120", {**sample, "score": 0.58}),
            ("20261225_100200", sample), ("20261225_090100", different),
        ]:
            clip = root / f"legacycam_{timestamp}_aaaaaaaaaaaa_1p0f.mp4"
            clip.touch()
            _write_samples(clip, [_encode(crop)])
        summary, more, _ = review_summary(root, (), 0, 18)
        assert not more
        assert [item["clip"][10:25] for item in summary] == ["20261225_100200", "20261225_090100"]
        details, _, _ = review_page(root, (), False, 0, 18)
        assert len(details) == 4


async def main():
    assert (__version__, version("home-assistant-frontend")) == ("2026.12.2", "20261125.5")
    camera = SimulatedCamera()
    server = await asyncio.start_server(camera.handle, "127.0.0.1", 8080)
    with tempfile.TemporaryDirectory() as config:
        shutil.copytree(Path(__file__).parents[1] / "custom_components", Path(config) / "custom_components")
        hass = HomeAssistant(config)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        (Path(config) / "media").mkdir()
        assert await bootstrap.async_from_config_dict({
            "frontend": {}, "recorder": {}, "config": {},
            "homeassistant": {"media_dirs": {"local": str(Path(config) / "media")}},
        }, hass)
        await hass.async_start()
        try:
            flow = await start_flow(hass, "iphone")
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"name": "Smoke Camera", "ip": "127.0.0.1", "access_token": "wrong_token_000000"}
            )
            assert result["errors"] == {"base": "invalid_auth"}, result
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"name": "Smoke Camera", "ip": "127.0.0.1", "access_token": DEFAULT_TOKEN}
            )
            assert result["type"] is FlowResultType.CREATE_ENTRY, result

            from custom_components.legacycam.stream import _render_frame

            check_review_summary()
            for motion in (False, True):
                sample = _render_frame(jpeg_frame("black"), 90, None if motion else "2026-12-23T12:00:00Z", motion)
                with Image.open(BytesIO(sample)) as image:
                    assert image.size == (288, 352)
                    r, g, b = image.getpixel((1, 100))
                    assert (r > 140 and g > 110 and b < 100) is motion
                if not motion:
                    assert_timestamp(sample)
            entry = result["result"]
            coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
            registry = er.async_get(hass)
            key = entry.data["entity_key"]
            online_sensor = registry.async_get_entity_id("sensor", "legacycam", f"legacycam_online_count_{key}")
            offline_sensor = registry.async_get_entity_id("sensor", "legacycam", f"legacycam_offline_count_{key}")
            camera_entity = registry.async_get_entity_id("camera", "legacycam", f"legacycam_{key}")
            motion = registry.async_get_entity_id("switch", "legacycam", f"legacycam_motion_detection_{key}")
            await wait_for(lambda: coordinator.stream.connected)
            assert camera.requests == [b"/ping", b"/ping", b"/stream"]

            user = await hass.auth.async_create_user("LegacyCam test", group_ids=[GROUP_ID_ADMIN])
            credentials = await hass.auth.async_create_refresh_token(user, client_id="http://127.0.0.1:8123/")
            token = hass.auth.async_create_access_token(credentials)
            auth = {"Authorization": f"Bearer {token}"}
            await check_options_http(hass, auth, entry, try_invalid_url=True)
            async with aiohttp.ClientSession(base_url="http://127.0.0.1:8123") as client:
                async with client.get("/api/legacycam/panel.js") as response:
                    response.raise_for_status()
                    assert 'customElements.define("legacycam-panel"' in await response.text()
                async with client.get("/api/legacycam/cameras", headers=auth) as response:
                    response.raise_for_status()
                    cam, = (await response.json())["cameras"]
                assert hass.states.get(cam["connectivity"]).state == "on"
                assert hass.states.get(online_sensor).state == "1"
                async with client.get(f"/api/camera_proxy/{camera_entity}", headers=auth) as response:
                    response.raise_for_status()
                    assert await response.read() == camera.jpeg
                async with client.get(f"/api/camera_proxy_stream/{camera_entity}", headers=auth) as preview:
                    preview.raise_for_status()
                    async with client.get(f"/api/camera_proxy_stream/{camera_entity}", headers=auth) as viewer:
                        viewer.raise_for_status()
                        assert await preview.content.readline() == b"--frame\r\n"
                        assert await viewer.content.readline() == b"--frame\r\n"
                        await check_ios_microphone(camera, camera_entity, auth, hass)
                        await coordinator.async_set_flash(True)
                        assert camera.flash

                options = await hass.config_entries.options.async_init(entry.entry_id)
                updated = await configure_options(hass, options, {"show_timestamp": True, "rotation": "90"}
                )
                assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
                await wait_for(lambda: coordinator.stream.show_timestamp)
                async with client.get(f"/api/camera_proxy/{camera_entity}", headers=auth) as response:
                    response.raise_for_status()
                    snapshot = await response.read()
                    with Image.open(BytesIO(snapshot)) as image:
                        assert image.size == (288, 352)
                    assert_timestamp(snapshot)
                async with client.get(f"/api/camera_proxy_stream/{camera_entity}", headers=auth) as response:
                    response.raise_for_status()
                    assert await response.content.readline() == b"--frame\r\n"
                    assert await response.content.readline() == b"Content-Type: image/jpeg\r\n"
                    _, length = (await response.content.readline()).split(b":", 1)
                    assert await response.content.readline() == b"\r\n"
                    assert_timestamp(await response.content.readexactly(int(length)))

                await hass.services.async_call("switch", "turn_on", {"entity_id": cam["recording"]}, blocking=True)
                assert hass.states.get(cam["recording"]).state == "on"
                await asyncio.sleep(2)
                camera.disconnect()
                await wait_for(lambda: not coordinator.stream.connected)
                assert hass.states.get(cam["recording"]).state == "on"
                await wait_for(lambda: coordinator.stream.connected)
                assert hass.states.get(offline_sensor).state == "1"
                async with client.get("/api/legacycam/cameras") as response:
                    assert response.status == 401
                endpoint = f"/api/legacycam/recordings/{entry.entry_id}/camera"
                await wait_for(lambda: any(coordinator.recording_path.glob("*.mp4")))
                async with client.get(endpoint, params={"start": time.time() - 60, "end": time.time()}, headers=auth) as response:
                    response.raise_for_status()
                    clip = (await response.json())["clips"][0]
                decoder = await asyncio.create_subprocess_exec(
                    "ffmpeg", "-v", "error", "-i", str(coordinator.recording_path / clip["name"]),
                    "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "pipe:1",
                    stdout=asyncio.subprocess.PIPE,
                )
                decoded, _ = await decoder.communicate()
                assert decoder.returncode == 0
                assert_timestamp(decoded)
                async with client.get(endpoint, params={"clip": clip["name"]}, headers=auth) as response:
                    response.raise_for_status()
                    signed = (await response.json())["url"]
                async with client.get(signed, headers={"Range": "bytes=0-31"}) as response:
                    assert response.status == 206
                    assert b"ftyp" in await response.read()
                async with client.get(signed.split("?")[0]) as response:
                    assert response.status == 401
                viewer_user = await hass.auth.async_create_user("Viewer", group_ids=[GROUP_ID_USER])
                viewer_refresh_token = await hass.auth.async_create_refresh_token(
                    viewer_user, client_id="http://127.0.0.1:8123/"
                )
                viewer_token = hass.auth.async_create_access_token(viewer_refresh_token)
                async with client.get(endpoint, headers={"Authorization": f"Bearer {viewer_token}"}) as response:
                    assert response.status == 403

            assert hass.states.get(motion).attributes["timeout_enabled"] is False
            await hass.services.async_call("switch", "turn_on", {"entity_id": motion}, blocking=True)
            motion_start = coordinator._motion_started_at
            await hass.config_entries.async_reload(entry.entry_id)
            coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
            assert coordinator.recording_enabled and not coordinator.recording_timeout_enabled
            await wait_for(lambda: coordinator.stream.connected)
            assert hass.states.get(offline_sensor).state == "1"
            assert hass.states.get(cam["recording"]).state == "on"
            assert hass.states.get(motion).state == "on"
            assert coordinator._motion_started_at == motion_start

            # Editing the motion timer must not interrupt a clip or change the activation time.
            recording_task = coordinator._recording_task
            for enabled in (True, False):
                options = await hass.config_entries.options.async_init(entry.entry_id)
                updated = await configure_options(hass, options, {"motion_timeout_enabled": enabled, "motion_duration_hours": 1}
                )
                assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
                await wait_for(lambda: hass.states.get(motion).attributes["timeout_enabled"] is enabled)
                assert (coordinator._cancel_motion_timeout is not None) is enabled
                assert coordinator._motion_started_at == motion_start
                assert coordinator._recording_task is recording_task
                assert entry.options["motion_duration_hours"] == 1

            # Simulate a recording started over an hour ago before enabling its timeout.
            await coordinator._async_save_recording(True, time.time() - 3601)
            options = await hass.config_entries.options.async_init(entry.entry_id)
            updated = await configure_options(hass, options, {
                    "recording_timeout_enabled": True, "recording_duration_hours": 1,
                    "motion_timeout_enabled": True, "motion_duration_hours": 0,
                }
            )
            assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
            await wait_for(lambda: hass.states.get(cam["recording"]).state == "off")
            assert hass.states.get(motion).state == "on"
            assert hass.states.get(motion).attributes["timeout_enabled"] is True
            assert coordinator._cancel_motion_timeout is None

            hass.config_entries.async_update_entry(entry, options={
                **entry.options, "motion_sample_interval": 0.2, "motion_flash_hold_seconds": 1,
            })
            camera.illuminated_jpeg = jpeg_frame("white")
            await coordinator.async_set_flash(False)
            camera.flash_commands.clear()
            await asyncio.sleep(2.6)
            still_frame = camera.jpeg
            camera.jpeg = jpeg_frame("black")
            await wait_for(lambda: camera.flash)
            await wait_for(lambda: not camera.flash)
            await asyncio.sleep(2.6)
            assert camera.flash_commands == [True, False], camera.flash_commands

            camera.jpeg = still_frame
            await wait_for(lambda: coordinator._motion_flash_owned)
            assert camera.flash_commands == [True, False, True], camera.flash_commands
            # Applying a shorter timeout must stop motion and release its torch immediately.
            await coordinator._async_save_motion(time.time() - 3601)
            options = await hass.config_entries.options.async_init(entry.entry_id)
            updated = await configure_options(hass, options, {"motion_duration_hours": 1}
            )
            assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
            await wait_for(lambda: hass.states.get(motion).state == "off" and not camera.flash)
            assert not coordinator.motion_detected and coordinator.motion_score == 0
            assert coordinator._motion_task is None

            # Reload with only a few seconds left and let the scheduled callback fire.
            await coordinator.async_set_motion_detection_enabled(True)
            await coordinator._async_save_motion(time.time() - 3595)
            await hass.config_entries.async_reload(entry.entry_id)
            coordinator = hass.data["legacycam"][entry.entry_id]["coordinator"]
            await wait_for(lambda: coordinator.stream.connected)
            assert hass.states.get(motion).state == "on"
            assert hass.states.get(motion).attributes["duration_hours"] == 1
            assert hass.states.get(motion).attributes["elapsed_seconds"] >= 3595
            await wait_for(lambda: hass.states.get(motion).state == "off")
            assert hass.states.get(motion).attributes["elapsed_seconds"] == 0
            assert coordinator._cancel_motion_timeout is None
            assert camera.max_streams == 1
            assert camera.requests.count(b"/stream") == 4
            assert set(camera.requests) == {b"/stream", b"/ping"}
            await check_source(hass, auth, camera_entity)
            await check_tuya(hass, auth)
            await check_recording_speeds(hass)
            print("Verified one socket, video fan-out, torch, motion, recording and timestamps in snapshots, live video and clips.")
        finally:
            await hass.async_stop(force=True)
            camera.disconnect()
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
