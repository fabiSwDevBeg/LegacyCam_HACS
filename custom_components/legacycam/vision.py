"""Run face and person detection on JPEGs from the shared stream."""

import asyncio
import logging
import time

from aiohttp import ClientSession, ClientTimeout, TCPConnector, ThreadedResolver

from .review import analyze_detections

_LOGGER = logging.getLogger(__name__)


async def detect_objects(stream, url, kinds, review):
    """Sample the hub at 1 Hz with one request in flight."""
    queue = stream.subscribe(raw=True)
    failed = False
    try:
        connector = TCPConnector(resolver=ThreadedResolver(), limit=1)
        async with ClientSession(connector=connector, timeout=ClientTimeout(total=3)) as session:
            while True:
                try:
                    async with asyncio.timeout(3):
                        frame = await queue.get()
                except TimeoutError:
                    frame = None
                if frame is None:
                    stream.set_detections({})
                    continue
                captured = time.monotonic()
                rotation = stream.rotation
                generation = stream.connection_generation
                samples = ()
                calibration = review.calibration
                calibrating = calibration.collecting(captured)
                try:
                    async with session.post(
                        url, data=frame, headers={"Content-Type": "image/jpeg"},
                        params={"kinds": ",".join(kinds), "rotation": str(rotation)},
                        allow_redirects=False,
                    ) as response:
                        response.raise_for_status()
                        if response.status != 200:
                            raise ValueError("Unexpected detector response")
                        detections, scores = _boxes(await response.json(), kinds)
                    if review.examples or stream.detection_observers or calibrating:
                        detections, samples, training = await stream.hass.async_add_executor_job(
                            analyze_detections, frame, rotation, detections, review.examples,
                            bool(stream.detection_observers), scores, calibrating,
                        )
                        if calibrating and stream.connected and generation == stream.connection_generation:
                            calibration.observe(training, captured, generation, rotation)
                except Exception:
                    detections = {}
                    if not failed:
                        _LOGGER.warning("LegacyCam detection service unavailable for %s", stream.ip)
                    failed = True
                else:
                    failed = False
                if stream.connected and rotation == stream.rotation and generation == stream.connection_generation:
                    stream.set_detections(detections, captured, samples)
                await asyncio.sleep(max(0, 1 - (time.monotonic() - captured)))
    finally:
        stream.set_detections({})
        stream.unsubscribe(queue)


def _boxes(payload, kinds):
    output = {}
    scores = {}
    raw_scores = payload.get("scores")
    for kind in kinds:
        valid = []
        valid_scores = []
        boxes = payload[kind]
        confidence = raw_scores.get(kind) if isinstance(raw_scores, dict) else None
        if not isinstance(boxes, list):
            raise ValueError("Invalid detection list")
        for index, box in enumerate(boxes[:32]):
            if len(box) == 4 and all(isinstance(point, (float, int)) and 0 <= point <= 1 for point in box):
                x1, y1, x2, y2 = box
                if x1 < x2 and y1 < y2:
                    valid.append((x1, y1, x2, y2))
                    score = confidence[index] if isinstance(confidence, list) and index < len(confidence) else None
                    valid_scores.append(score if type(score) in (float, int) and 0 <= score <= 1 else None)
        output[kind] = valid
        scores[kind] = valid_scores
    return output, scores
