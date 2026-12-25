"""Authenticated Home Assistant panel and recording playback."""

import asyncio
from contextlib import suppress
from datetime import timedelta
import math
from pathlib import Path

from aiohttp import web

from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.components.http.auth import async_sign_path
from homeassistant.components.http.const import KEY_HASS_USER
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, ROTATIONS
from .recording import CLIP_NAME, clip_path, list_clips
from .review import KINDS, MAX_CALIBRATION_PAIRS, analyze_detections, read_samples, review_page, review_summary
from .util import entity_key

_API = "/api/legacycam"
_PAGE_SIZE = 50


async def async_setup_panel(hass):
    module_url = "/api/legacycam/panel.js"
    await hass.http.async_register_static_paths([
        StaticPathConfig(module_url, str(Path(__file__).parent / "frontend" / "panel.js"), False)
    ])
    hass.http.register_view(CamerasView(hass))
    hass.http.register_view(RecordingsView(hass))
    hass.http.register_view(ClipView(hass))
    hass.http.register_view(RotationPreviewView(hass))
    hass.http.register_view(SecurityView(hass))
    hass.http.register_view(CalibrationView(hass))
    hass.http.register_view(PositiveCropView(hass))
    await async_register_panel(
        hass,
        frontend_url_path="legacycam",
        webcomponent_name="legacycam-panel",
        sidebar_title="LegacyCam",
        sidebar_icon="mdi:cctv",
        module_url=f"{module_url}?v=1.8.8",
        require_admin=True,
    )

    await async_register_panel(
        hass,
        frontend_url_path="legacycam-security",
        webcomponent_name="legacycam-security-panel",
        sidebar_title="LegacyCam Security",
        sidebar_icon="mdi:shield-search",
        module_url=f"{module_url}?v=1.8.8",
        require_admin=True,
    )


class LegacyCamView(HomeAssistantView):
    def __init__(self, hass):
        self.hass = hass

    @staticmethod
    def require_admin(request):
        if not request[KEY_HASS_USER].is_admin:
            raise web.HTTPForbidden()

    def camera(self, entry_id):
        camera = self.hass.data[DOMAIN].get(entry_id)
        if camera is None:
            raise web.HTTPNotFound()
        return camera["coordinator"]

    def root(self, entry_id, scope):
        camera = self.camera(entry_id)
        if scope == "camera":
            return camera.recording_path
        if scope == "archive":
            return camera.legacy_recording_path
        raise web.HTTPNotFound()


class CamerasView(LegacyCamView):
    url = f"{_API}/cameras"
    name = "api:legacycam:cameras"

    async def get(self, request):
        self.require_admin(request)
        registry = er.async_get(self.hass)
        cameras = []
        archives = {}
        for entry_id, item in self.hass.data[DOMAIN].items():
            camera = item["coordinator"]
            key = entity_key(camera.entry)
            cameras.append({
                "id": entry_id,
                "name": camera.entry.title,
                "camera_entity": registry.async_get_entity_id("camera", DOMAIN, f"legacycam_{key}"),
                "rotation": camera.rotation,
                "address": camera.address,
                "connectivity": registry.async_get_entity_id("binary_sensor", DOMAIN, f"legacycam_online_{key}"),
                "recording": registry.async_get_entity_id("switch", DOMAIN, f"legacycam_recording_{key}"),
            })
            archives.setdefault(camera.legacy_recording_path, (entry_id, camera.legacy_recording_path.name))

        def existing_archives():
            return [
                {"id": entry_id, "name": name}
                for root, (entry_id, name) in archives.items()
                if any(CLIP_NAME.fullmatch(path.name) for path in root.glob("legacycam_*.mp4"))
            ]

        return self.json({
            "cameras": cameras,
            "archives": await self.hass.async_add_executor_job(existing_archives),
        })


class RotationPreviewView(LegacyCamView):
    url = f"{_API}/preview/{{entry_id}}"
    name = "api:legacycam:preview"

    async def get(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        rotation = request.query.get("rotation", str(camera.rotation))
        if rotation not in ROTATIONS:
            raise web.HTTPBadRequest(text="Invalid rotation")
        frame = camera.stream._fresh_frame(raw=True)
        if frame is None:
            raise web.HTTPServiceUnavailable(text="Camera offline")
        image = await camera.stream.async_render_frame(frame, int(rotation))
        return web.Response(body=image, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


class RecordingsView(LegacyCamView):
    url = f"{_API}/recordings/{{entry_id}}/{{scope}}"
    name = "api:legacycam:recordings"

    async def get(self, request, entry_id, scope):
        self.require_admin(request)
        root = self.root(entry_id, scope)

        if filename := request.query.get("clip"):
            clip = await self.hass.async_add_executor_job(clip_path, root, filename)
            if clip is None:
                raise web.HTTPNotFound()
            path = f"{_API}/clip/{entry_id}/{scope}/{filename}"
            return self.json({"url": async_sign_path(self.hass, path, timedelta(hours=1))})

        try:
            start = float(request.query["start"])
            end = float(request.query["end"])
            page = int(request.query.get("page", 0))
            if not (math.isfinite(start) and math.isfinite(end) and start <= end and page >= 0):
                raise ValueError
        except (KeyError, ValueError):
            raise web.HTTPBadRequest(text="Invalid recording range") from None

        clips = await self.hass.async_add_executor_job(list_clips, root, start, end, scope == "archive")
        offset = page * _PAGE_SIZE
        return self.json({
            "clips": clips[offset:offset + _PAGE_SIZE],
            "has_next": offset + _PAGE_SIZE < len(clips),
        })


class ClipView(LegacyCamView):
    url = f"{_API}/clip/{{entry_id}}/{{scope}}/{{filename}}"
    name = "api:legacycam:clip"

    async def get(self, request, entry_id, scope, filename):
        self.require_admin(request)
        root = self.root(entry_id, scope)
        clip = await self.hass.async_add_executor_job(clip_path, root, filename)
        if clip is None:
            raise web.HTTPNotFound()
        return web.FileResponse(clip, headers={"Cache-Control": "private, no-store", "Content-Type": "video/mp4"})

    head = get


class SecurityView(LegacyCamView):
    url = f"{_API}/security/{{entry_id}}"
    name = "api:legacycam:security"

    async def get(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        try:
            page = int(request.query.get("page", 0))
            if page < 0:
                raise ValueError
        except ValueError:
            raise web.HTTPBadRequest(text="Invalid review page") from None
        reviewed = request.query.get("reviewed") == "1"
        if reviewed or request.query.get("mode") == "all":
            cards, more, omitted = await self.hass.async_add_executor_job(
                review_page, camera.recording_path, camera.review.examples, reviewed, page, 18,
            )
        else:
            cards, more, omitted = await self.hass.async_add_executor_job(
                review_summary, camera.recording_path, camera.review.examples, page, 18,
            )
        return self.json(
            {"cards": cards, "has_next": more, "hidden": omitted, "examples": len(camera.review.examples)},
            headers={"Cache-Control": "private, no-store"},
        )

    async def post(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise ValueError
            if payload.get("reset") is True:
                await camera.review.async_clear()
                return self.json({"ok": True})
            filename = payload["clip"]
            index = payload["index"]
            label = payload["label"]
            if not isinstance(filename, str) or type(index) is not int or index < 0:
                raise ValueError
            if label not in (None, "true", "false"):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="Invalid review") from None

        def load_sample():
            clip = clip_path(camera.recording_path, filename)
            if clip is not None:
                samples = read_samples(clip)
                if index < len(samples):
                    return samples[index]
            return None

        sample = await self.hass.async_add_executor_job(load_sample)
        if sample is None:
            raise web.HTTPNotFound()
        await camera.review.async_label(filename, index, sample, label)
        return self.json({"ok": True})


class CalibrationView(LegacyCamView):
    url = f"{_API}/security/{{entry_id}}/calibration"
    name = "api:legacycam:calibration"

    async def get(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        context = camera.calibration_context
        state = camera.review.calibration.status(context)
        return self.json(
            {
                **state, "available": context is not None,
                "saved_slots": camera.review.calibration_slots, "max_slots": MAX_CALIBRATION_PAIRS,
            },
            headers={"Cache-Control": "private, no-store"},
        )

    async def post(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        calibration = camera.review.calibration
        try:
            payload = await request.json()
            action = payload["action"]
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="Invalid calibration action") from None
        if action == "cancel":
            calibration.cancel()
            return self.json(calibration.status(camera.calibration_context))
        context = camera.calibration_context
        if context is None:
            raise web.HTTPConflict(text="Camera and both detectors must be enabled")
        try:
            if action in ("empty", "person"):
                return self.json(calibration.start(action, context))
            if action == "save":
                slot, count = await camera.review.async_save_calibration(
                    context, payload.get("slot"), replace=payload.get("replace") is True,
                )
                return self.json({"saved": count, "slot": slot})
        except ValueError as err:
            raise web.HTTPConflict(text=str(err)) from None
        raise web.HTTPBadRequest(text="Invalid calibration action")


class PositiveCropView(LegacyCamView):
    url = f"{_API}/security/{{entry_id}}/positive"
    name = "api:legacycam:positive_crop"

    def __init__(self, hass):
        super().__init__(hass)
        self._encoders = asyncio.Semaphore(2)

    async def post(self, request, entry_id):
        self.require_admin(request)
        camera = self.camera(entry_id)
        try:
            payload = await request.json()
            filename, kind = payload["clip"], payload["kind"]
            offset, box = payload["time"], payload["box"]
            if not isinstance(filename, str) or kind not in KINDS:
                raise ValueError
            if type(offset) not in (int, float) or not math.isfinite(offset) or not 0 <= offset <= 3600:
                raise ValueError
            if not isinstance(box, list) or len(box) != 4 or any(
                type(point) not in (int, float) or not 0 <= point <= 1 for point in box
            ):
                raise ValueError
            if box[2] - box[0] < 0.02 or box[3] - box[1] < 0.02:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise web.HTTPBadRequest(text="Invalid positive crop") from None

        clip = await self.hass.async_add_executor_job(clip_path, camera.recording_path, filename)
        if clip is None:
            raise web.HTTPNotFound()
        try:
            async with asyncio.timeout(12), self._encoders:
                frame = await self._frame(clip, offset)
            _, samples, _ = await self.hass.async_add_executor_job(
                analyze_detections, frame, 0, {kind: [box]}, (), True,
            )
            index = await camera.review.async_add_positive(self.hass, clip, samples[0])
        except FileNotFoundError:
            raise web.HTTPNotFound() from None
        except TimeoutError:
            raise web.HTTPGatewayTimeout() from None
        except (OSError, ValueError):
            raise web.HTTPUnprocessableEntity(text="Could not save this crop") from None
        return self.json({"ok": True, "index": index})

    async def _frame(self, clip, offset):
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
            "-ss", str(offset), "-i", str(clip), "-frames:v", "1",
            "-vf", "scale=640:640:force_original_aspect_ratio=decrease",
            "-c:v", "mjpeg", "-threads", "1", "-f", "image2pipe", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            jpeg, _ = await process.communicate()
        finally:
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        if process.returncode or not jpeg:
            raise ValueError("No frame at this timestamp")
        return jpeg
