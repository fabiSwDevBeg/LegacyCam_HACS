"""Offline compatibility test with a read-only copy of make-all/tuya-local."""

import asyncio
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from homeassistant import bootstrap, loader
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType


async def check(hass):
    from custom_components import tuya_local
    from custom_components.tuya_local import cloud, config_flow as native

    flows = hass.config_entries.flow

    async def start():
        menu = await flows.async_init("legacycam", context={"source": "user"})
        return await flows.async_configure(menu["flow_id"], {"next_step_id": "tuya_local"})

    async def submit(step, expected, **values):
        assert step.get("step_id") == expected, step
        assert "test-local-key" not in repr(step)
        return await flows.async_configure(step["flow_id"], values)

    profile = Mock(config_type="lscsmartconnect_outdoorcamera")
    profile.match_quality.return_value = 100
    profile.product_display_entries.return_value = [("LSC", "Camera")]
    device = Mock(_protocol_configured=3.5, _product_ids=set())
    device.async_possible_types = AsyncMock(return_value=[profile])
    device._get_cached_state.return_value = {"105": False}
    with (
        patch.object(cloud, "LoginControl") as login,
        patch.object(cloud, "Manager") as manager,
        patch.object(native, "scan_for_device") as scan,
        patch.object(native, "async_test_connection", return_value=device) as connect,
        patch.object(tuya_local, "async_setup_entry", return_value=True),
    ):
        login.return_value.qr_code.return_value = {
            cloud.TUYA_RESPONSE_SUCCESS: True,
            cloud.TUYA_RESPONSE_RESULT: {cloud.TUYA_RESPONSE_QR_CODE: "test-qr"},
        }
        login.return_value.login_result.return_value = True, {
            cloud.CONF_TERMINAL_ID: "terminal", cloud.CONF_ENDPOINT: "test", "t": 1,
            "uid": "test", "expire_time": 3600, "access_token": "access", "refresh_token": "refresh",
        }
        manager.return_value.device_map = {"ipc": SimpleNamespace(
            category="sp", id="ipc", ip="203.0.113.1", local_key="test-local-key",
            name="LSC", online=True, product_id="camera", product_name="IP Camera",
            uid="test", uuid="test", support_local=True,
        )}
        with patch.object(login.return_value, "qr_code", return_value={cloud.TUYA_RESPONSE_SUCCESS: False}):
            retry = await submit(await start(), "tuya_cloud", user_code="invalid")
            assert retry["errors"]["base"] == "tuya_login"
        qr = await submit(retry, "tuya_cloud", user_code="test-user")
        assert "test-qr" in qr["data_schema"].schema["QR"].config["data"]
        devices = await submit(qr, "tuya_scan")
        scan.return_value = {"ip": None}
        address = await submit(devices, "tuya_device", device_id="ipc")
        invalid = await submit(address, "tuya_address", host="203.0.113.1")
        assert invalid["errors"]["base"] == "tuya_address"
        connect.assert_not_awaited()
        with patch.object(native, "async_test_connection", return_value=None):
            retry = await submit(invalid, "tuya_address", host="192.168.1.24")
            assert retry["errors"]["base"] == "tuya_connection"
        profile_step = await submit(retry, "tuya_address", host="192.168.1.23")
        assert profile_step["step_id"] == "tuya_profile", profile_step
        flows.async_abort(profile_step["flow_id"])
        assert not flows.async_progress_by_handler("tuya_local")

        # The real Tuya Local session cache should skip the second QR.
        scan.return_value = {"ip": "192.168.1.12", "version": 3.5}
        profile_step = await submit(await start(), "tuya_device", device_id="ipc")
        scan.assert_called_with("ipc")
        login.return_value.login_result.assert_called_once()
        name = await submit(profile_step, "tuya_profile", type="lscsmartconnect_outdoorcamera||LSC||Camera")
        video = await submit(name, "tuya_name", name="LSC")
        assert video.get("step_id") == "tuya_video", video
        source, = hass.config_entries.async_entries("tuya_local")
        assert source.data["device_id"] == "ipc" and source.data["local_key"] == "test-local-key"
        assert source.data["protocol_version"] == 3.5 and source.data["host"] == "192.168.1.12"
        assert "test-local-key" not in repr(video)
        flows.async_abort(video["flow_id"])
        assert not hass.config_entries.async_entries("legacycam")
        menu = await start()
        assert menu["type"] is FlowResultType.MENU
        manager.return_value.device_map = {}
        empty = await submit(menu, "tuya_local", next_step_id="tuya_import")
        assert empty["reason"] == "no_devices", empty
        assert not flows.async_progress_by_handler("tuya_local")
        print("Verified native Tuya Local QR, session reuse, LAN search, profile, entry and cancellation.")


async def main():
    with tempfile.TemporaryDirectory() as config:
        components = Path(config) / "custom_components"
        shutil.copytree(Path(__file__).parents[1] / "custom_components", components)
        shutil.copytree("/tuya_local", components / "tuya_local", ignore=shutil.ignore_patterns("__pycache__"))
        hass = HomeAssistant(config)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        assert await bootstrap.async_from_config_dict({"frontend": {}}, hass)
        await hass.async_start()
        try:
            await check(hass)
        finally:
            await hass.async_stop()


asyncio.run(main())
