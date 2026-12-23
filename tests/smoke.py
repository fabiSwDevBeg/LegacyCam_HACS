"""Smoke test using Home Assistant Core, FFmpeg and a simulated LegacyCam on localhost."""

import asyncio
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
import shutil
import tempfile
import time

import aiohttp
from PIL import Image

from homeassistant import bootstrap, loader
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.const import __version__
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er

from simulate_camera import DEFAULT_TOKEN, SimulatedCamera, jpeg_frame


def assert_timestamp(frame):
    # The white timestamp is the only bright part of the simulated red frame.
    with Image.open(BytesIO(frame)) as image:
        bounds = image.convert("L").point(lambda level: 255 if level > 200 else 0).getbbox()
        assert bounds is not None, "Missing timestamp"
        left, top, right, bottom = bounds
        assert image.width // 2 < left < right <= image.width
        assert image.height * 9 // 10 < top < bottom <= image.height


async def wait_for(predicate):
    async with asyncio.timeout(12):
        while not predicate():
            await asyncio.sleep(0.1)


async def main():
    assert (__version__, version("home-assistant-frontend")) == ("2026.12.2", "20261125.5")
    camera = SimulatedCamera()
    server = await asyncio.start_server(camera.handle, "127.0.0.1", 8080)
    with tempfile.TemporaryDirectory() as config:
        shutil.copytree(Path(__file__).parents[1] / "custom_components", Path(config) / "custom_components")
        hass = HomeAssistant(config)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        assert await bootstrap.async_from_config_dict({"frontend": {}, "recorder": {}}, hass)
        await hass.async_start()
        try:
            flow = await hass.config_entries.flow.async_init("legacycam", context={"source": "user"})
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"name": "Smoke Camera", "ip": "127.0.0.1", "access_token": "wrong_token_000000"}
            )
            assert result["errors"] == {"base": "invalid_auth"}, result
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"name": "Smoke Camera", "ip": "127.0.0.1", "access_token": DEFAULT_TOKEN}
            )
            assert result["type"] is FlowResultType.CREATE_ENTRY, result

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
                        await coordinator.async_set_flash(True)
                        assert camera.flash

                options = await hass.config_entries.options.async_init(entry.entry_id)
                updated = await hass.config_entries.options.async_configure(
                    options["flow_id"], {"show_timestamp": True}
                )
                assert updated["type"] is FlowResultType.CREATE_ENTRY, updated
                await wait_for(lambda: coordinator.stream.show_timestamp)
                async with client.get(f"/api/camera_proxy/{camera_entity}", headers=auth) as response:
                    response.raise_for_status()
                    assert_timestamp(await response.read())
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
                updated = await hass.config_entries.options.async_configure(
                    options["flow_id"], {"motion_timeout_enabled": enabled, "motion_duration_hours": 1}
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
            updated = await hass.config_entries.options.async_configure(
                options["flow_id"], {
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
            updated = await hass.config_entries.options.async_configure(
                options["flow_id"], {"motion_duration_hours": 1}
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
            print("Verified one socket, video fan-out, torch, motion, recording and timestamps in snapshots, live video and clips.")
        finally:
            await hass.async_stop(force=True)
            camera.disconnect()
            server.close()
            await server.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
