"""Helpers shared by the Home Assistant integration test scenarios."""

import asyncio

import av

from homeassistant.data_entry_flow import FlowResultType


async def wait_for(predicate, *, timeout=20):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.1)


def clip_size(path):
    with av.open(str(path)) as clip:
        frame = next(clip.decode(video=0))
        return frame.width, frame.height


async def start_flow(hass, mode):
    menu = await hass.config_entries.flow.async_init("legacycam", context={"source": "user"})
    assert menu["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(menu["flow_id"], {"next_step_id": mode})


async def configure_options(hass, flow, values):
    fields = {"connection": {}, "video": {}, "recording": {}, "motion": {}, "overlays": {}, "notifications": {}}
    for key, value in values.items():
        if key.startswith("notify_"):
            group = "notifications"
        elif key.startswith(("show_", "record_")) and key != "show_timestamp":
            group = "overlays"
        elif key.startswith("recording_") or key == "resolution_scope":
            group = "recording"
        elif key.startswith(("motion_", "detect_")) or key in ("detector_url", "allow_motion_detection"):
            group = "motion"
        elif key in ("rotation", "show_timestamp"):
            group = "video"
        else:
            group = "connection"
        fields[group][key] = value
    available = {str(key) for key in flow["data_schema"].schema}
    return await hass.config_entries.options.async_configure(
        flow["flow_id"], {key: fields[key] for key in available}
    )


