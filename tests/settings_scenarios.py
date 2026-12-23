"""One real HA camera entry, with a controllable upstream and real MP4 encoders."""

import asyncio
from io import BytesIO
from pathlib import Path
import shutil
import tempfile

from PIL import Image

from homeassistant import bootstrap, loader
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from harness import clip_size, configure_options, start_flow, wait_for
from simulate_camera import DEFAULT_TOKEN, SimulatedCamera


async def change_options(hass, coordinator, **values):
    entry = coordinator.entry
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    update = await configure_options(hass, flow, values)
    assert update["type"] is FlowResultType.CREATE_ENTRY, update
    await hass.async_block_till_done()


async def clips(hass, folder):
    return {
        await hass.async_add_executor_job(clip_size, clip)
        for clip in folder.glob("*.mp4")
    }


async def changed_settings(hass, coordinator, original):
    stream = coordinator.stream
    recorder = coordinator.recording_path
    await coordinator.async_set_motion_detection_enabled(True)
    await coordinator.async_set_recording_enabled(True)
    await wait_for(lambda: any(recorder.glob("*.mp4.part")))
    started = coordinator._recording_started_at
    writer = coordinator._recording_task

    # Quality/FPS changes from iOS keep the capture socket and existing clip.
    original.configure_video(size=(352, 288), quality=42, fps=8)
    await change_options(hass, coordinator, show_motion=True, record_motion=True, motion_threshold=12)
    await asyncio.sleep(.6)
    assert coordinator._recording_task is writer
    assert not list(recorder.glob("*.mp4"))

    # Changing camera resolution on the same socket starts a fresh MP4 encoder.
    original.configure_video(size=(640, 480), quality=60, fps=10, color="blue")
    await wait_for(lambda: any(recorder.glob("*.mp4")) and any(recorder.glob("*.mp4.part")))
    assert (352, 288) in await clips(hass, recorder)
    assert original.requests.count(b"/stream") == 1

    # Apply combined recording and appearance options with a recording in flight.
    await change_options(
        hass, coordinator, rotation="90", recording_speed="2x",
        resolution_scope="recording", recording_max_resolution="144p",
        show_timestamp=True, record_motion=False,
    )
    assert coordinator._recording_started_at == started
    assert coordinator.recording_enabled and coordinator.motion_detection_enabled
    assert coordinator._recording_task is not writer
    assert (640, 480) in await clips(hass, recorder)
    with Image.open(BytesIO(await stream.async_get_frame())) as preview:
        assert preview.size == (480, 640)
    await wait_for(lambda: any(recorder.glob("*.mp4.part")))
    await coordinator.async_set_recording_enabled(False)
    assert (144, 192) in await clips(hass, recorder)
    assert original.requests.count(b"/stream") == 1
    print("Verified live JPEG/FPS updates, resolution rollover, and combined recording, motion and video settings.")


async def resolution_scopes(hass, coordinator, original):
    stream = coordinator.stream
    recorder = coordinator.recording_path
    requests = original.requests.count(b"/stream")
    for scope, live_size, saved_size in (
        ("none", (640, 480), (640, 480)),
        ("live", (480, 360), (640, 480)),
        ("recording", (640, 480), (480, 360)),
        ("both", (480, 360), (480, 360)),
    ):
        await change_options(
            hass, coordinator, rotation="0", show_timestamp=False, recording_speed="1x",
            resolution_scope=scope, recording_max_resolution="360p",
        )
        with Image.open(BytesIO(await stream.async_get_frame())) as preview:
            assert preview.size == live_size, (scope, preview.size)
        with Image.open(BytesIO(stream._fresh_frame(raw=True))) as raw:
            assert raw.size == (640, 480)
        previous = set(recorder.glob("*.mp4"))
        await coordinator.async_set_recording_enabled(True)
        await wait_for(lambda: any(recorder.glob("*.mp4.part")))
        await coordinator.async_set_recording_enabled(False)
        clip, = set(recorder.glob("*.mp4")) - previous
        assert await hass.async_add_executor_job(clip_size, clip) == saved_size, scope
        assert original.requests.count(b"/stream") == requests
    print("Verified the four independent resolution scopes, original raw frames and one upstream.")


async def faults(coordinator, original):
    # Error response, malformed JPEG and stalled frames must all recover.
    await coordinator.async_set_recording_enabled(True)
    started = coordinator._recording_started_at
    for fault in ("unavailable", "corrupt", "stall"):
        original.fault = fault
        if fault == "unavailable":
            original.disconnect()
        await wait_for(lambda: not coordinator.stream.connected)
        assert coordinator.recording_enabled
        assert coordinator._recording_started_at == started
        assert coordinator.stream._fresh_frame() is None
        original.fault = None
        await wait_for(lambda: coordinator.stream.connected)
        frame = await coordinator.stream.async_get_frame(timeout=5)
        assert frame.startswith(b"\xff\xd8")
    await coordinator.async_set_recording_enabled(False)
    assert original.max_streams == 1
    print("Verified failed handshake, invalid JPEG, stalled stream, and recording recovery with one upstream.")


async def main():
    original = SimulatedCamera()
    server = await asyncio.start_server(original.handle, "127.0.0.1", 8080)
    with tempfile.TemporaryDirectory() as config:
        shutil.copytree(Path(__file__).parents[1] / "custom_components", Path(config) / "custom_components")
        hass = HomeAssistant(config)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        assert await bootstrap.async_from_config_dict({"frontend": {}, "recorder": {}}, hass)
        await hass.async_start()
        try:
            flow = await start_flow(hass, "iphone")
            result = await hass.config_entries.flow.async_configure(
                flow["flow_id"], {"ip": "127.0.0.1", "access_token": DEFAULT_TOKEN},
            )
            assert result["type"] is FlowResultType.CREATE_ENTRY, result
            coordinator = hass.data["legacycam"][result["result"].entry_id]["coordinator"]
            await wait_for(lambda: coordinator.stream.connected)
            await changed_settings(hass, coordinator, original)
            await resolution_scopes(hass, coordinator, original)
            await faults(coordinator, original)
        finally:
            await hass.async_stop(force=True)
            server.close()
            server.close_clients()
            await server.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
