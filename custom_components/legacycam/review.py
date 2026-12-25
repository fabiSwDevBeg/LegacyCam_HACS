"""Private, per-camera examples for reviewing detected faces and people."""

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from base64 import b64decode, b64encode
from io import BytesIO
import json

from PIL import Image

from homeassistant.helpers.storage import Store

from .calibration import Calibration

KINDS = ("people", "faces")
_MAX_EXAMPLES = 120
_MAX_PER_CLIP = 24
MAX_CALIBRATION_PAIRS = 5


def _calibration_slot(item):
    # Calibrations from 1.8.7 stored a single pair without a slot.
    return item.get("calibration_slot", 1) if "rotation" in item else None


def _distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right)) / (255 * len(left))


def _similar(left, right):
    # Color and coarse image structure, with position as a guard for stationary false hits.
    limit = 0.045 if right.get("label") == "false" else 0.055
    if right.get("label") != "true" and any(abs(a - b) > 0.07 for a, b in zip(left["box"], right["box"])):
        return False
    return _distance(left["signature"], right["signature"]) <= limit


def _review_positive_match(sample, example):
    """Allow a little detector-box drift and exposure change in the review queue."""
    if any(abs(a - b) > 0.15 for a, b in zip(sample["box"], example["box"])):
        return False
    left, right = sample["signature"], example["signature"]
    if _distance(left, right) > 0.18:
        return False
    for dx, dy in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
        deltas = []
        for y in range(1, 9):
            start = (y * 10 + 1) * 3
            shifted = start + (dy * 10 + dx) * 3
            deltas.extend(a - b for a, b in zip(left[start:start + 24], right[shifted:shifted + 24]))
        exposure = sum(deltas) / len(deltas)
        if abs(exposure) <= 35 and sum(abs(delta - exposure) for delta in deltas) / len(deltas) <= 16:
            return True
    return False


def matching_label(sample, examples, *, for_review=False):
    if for_review:
        examples = tuple(
            item for item in examples if "rotation" not in item or sample.get("rotation") == item["rotation"]
        )
    candidates = [
        item for item in examples if item["kind"] == sample["kind"] and _similar(sample, item)
    ]
    if candidates:
        nearest = min(candidates, key=lambda item: (
            "rotation" in item, _distance(sample["signature"], item["signature"]), item["label"] == "false",
        ))
        return nearest["label"]
    if for_review and any(
        item["kind"] == sample["kind"] and item["label"] == "true" and _review_positive_match(sample, item)
        for item in examples
    ):
        return "true"
    return None


def analyze_detections(frame, rotation, detections, examples, collect, scores=None, calibration=False):
    """Filter visually similar false hits and retain bounded, cropped JPEGs for review."""
    if not any(detections.values()) or not (examples or collect or calibration):
        return detections, [], []
    with Image.open(BytesIO(frame)) as image:
        oriented = image.convert("RGB")
    if rotation:
        oriented = oriented.transpose({
            90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90,
        }[rotation])
    width, height = oriented.size
    filtered = {kind: [] for kind in detections}
    samples = []
    calibration_samples = []
    examples = tuple(item for item in examples if item.get("rotation", rotation) == rotation)
    for kind, boxes in detections.items():
        for index, box in enumerate(boxes):
            x1, y1, x2, y2 = box
            crop = oriented.crop((int(x1 * width), int(y1 * height), max(int(x1 * width) + 1, round(x2 * width)),
                                  max(int(y1 * height) + 1, round(y2 * height))))
            signature = crop.resize((10, 10), Image.Resampling.BILINEAR).tobytes()
            sample = {"kind": kind, "box": box, "signature": signature, "rotation": rotation}
            if calibration:
                calibration_samples.append(sample)
            if matching_label(sample, examples) == "false":
                continue
            filtered[kind].append(box)
            if collect:
                if scores is not None and (score := scores[kind][index]) is not None:
                    sample = {**sample, "score": score}
                crop.thumbnail((256, 256), Image.Resampling.LANCZOS)
                output = BytesIO()
                crop.save(output, "JPEG", quality=78)
                samples.append({**sample, "image": b64encode(output.getvalue()).decode("ascii")})
    return filtered, samples, calibration_samples


def _encode(item):
    return {**item, "signature": b64encode(item["signature"]).decode("ascii")}


def _decode(item):
    signature = b64decode(item["signature"])
    if len(signature) != 300 or len(item["box"]) != 4 or item["kind"] not in KINDS:
        raise ValueError("Invalid detection descriptor")
    return {**item, "signature": signature}


class ReviewFeedback:
    def __init__(self, hass, storage_key):
        self._store = Store(hass, 1, storage_key, private=True)
        self._lock = asyncio.Lock()
        self.examples = ()
        self.calibration = Calibration(_similar)

    async def async_load(self):
        stored = await self._store.async_load() or {}
        self.examples = tuple(_decode(item) for item in stored.get("examples", []))

    async def async_label(self, filename, index, sample, label):
        async with self._lock:
            await self._save_label(filename, index, sample, label)

    async def async_add_positive(self, hass, clip, sample):
        async with self._lock:
            index = await hass.async_add_executor_job(_append_positive, clip, sample)
            await self._save_label(clip.name, index, sample, "true")
            return index

    async def _save_label(self, filename, index, sample, label):
        next_examples = [
            item for item in self.examples if (item["clip"], item["index"]) != (filename, index)
        ]
        if label is not None:
            next_examples.append({
                "clip": filename, "index": index, "kind": sample["kind"], "box": sample["box"],
                "signature": sample["signature"], "label": label,
            })
        manual = [item for item in next_examples if "rotation" not in item]
        calibrated = [item for item in next_examples if "rotation" in item]
        await self._save((*manual[-_MAX_EXAMPLES:], *calibrated))

    @property
    def calibration_slots(self):
        return sorted({_calibration_slot(item) for item in self.examples if "rotation" in item})

    async def async_save_calibration(self, context, slot=None, *, replace=False):
        async with self._lock:
            examples = self.calibration.examples(context)
            used = self.calibration_slots
            if slot is None:
                slot = next((candidate for candidate in range(1, MAX_CALIBRATION_PAIRS + 1) if candidate not in used), None)
            if type(slot) is not int or not 1 <= slot <= MAX_CALIBRATION_PAIRS:
                raise ValueError("Select a calibration slot from 1 to 5")
            if slot in used and not replace:
                raise ValueError("Confirm replacement of the existing calibration pair")
            retained = tuple(item for item in self.examples if _calibration_slot(item) != slot)
            calibrated = (
                {**sample, "clip": None, "index": index, "rotation": context[1], "calibration_slot": slot}
                for index, sample in enumerate(examples)
            )
            await self._save((*retained, *calibrated))
            self.calibration.cancel()
            return slot, len(examples)

    async def _save(self, examples):
        await self._store.async_save({"examples": [_encode(item) for item in examples]})
        self.examples = tuple(examples)

    async def async_clear(self):
        async with self._lock:
            await self._store.async_save({"examples": []})
            self.examples = ()
            self.calibration.cancel()


class ClipDetections:
    """Collect peak simultaneous counts and representative crops during one clip."""

    def __init__(self):
        self.started_at = 0
        self.peaks = dict.fromkeys(KINDS, 0)
        self.samples = {kind: [] for kind in KINDS}

    def observe(self, detections, samples, captured):
        if captured < self.started_at:
            return
        for kind in KINDS:
            self.peaks[kind] = max(self.peaks[kind], len(detections.get(kind, ())))
        for sample in samples:
            group = self.samples[sample["kind"]]
            if len(group) < _MAX_PER_CLIP and not any(_similar(sample, item) for item in group):
                group.append(sample)

    @property
    def suffix(self):
        return f"_{self.peaks['people']}p{self.peaks['faces']}f"

    def write(self, clip):
        samples = [_encode(item) for kind in KINDS for item in self.samples[kind]]
        if samples:
            _write_samples(clip, samples)


def _write_samples(clip, samples):
    path = review_path(clip)
    partial = path.with_suffix(".json.part")
    partial.write_text(json.dumps(samples, separators=(",", ":")))
    partial.replace(path)


def _append_positive(clip, sample):
    if clip.is_symlink() or not clip.is_file():
        raise FileNotFoundError
    existing = read_samples(clip)
    if len(existing) >= 2 * _MAX_PER_CLIP + 16:
        raise ValueError("Too many examples for this clip")
    _write_samples(clip, [_encode(item) for item in (*existing, sample)])
    return len(existing)



def review_path(clip):
    return clip.with_suffix(".review.json")


def read_samples(clip):
    path = review_path(clip)
    if path.is_symlink() or not path.is_file():
        return ()
    try:
        return tuple(_decode(item) for item in json.loads(path.read_text()))
    except (OSError, ValueError, TypeError, KeyError):
        return ()


def review_page(root, examples, include_similar, page, size):
    clips = sorted(root.glob("legacycam_*.mp4"), reverse=True)
    results = []
    discard = page * size
    omitted = 0
    direct = {(item["clip"], item["index"]): item["label"] for item in examples}
    for clip in clips:
        if clip.is_symlink():
            continue
        try:
            recorded = datetime.strptime(clip.name[10:25], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        for index, sample in enumerate(read_samples(clip)):
            label = direct.get((clip.name, index))
            similar = None if label else matching_label(sample, examples, for_review=True)
            if (label or similar) and not include_similar:
                omitted += 1
                continue
            if discard:
                discard -= 1
                continue
            if len(results) >= size:
                return results, True, omitted
            results.append({
                "clip": clip.name, "index": index, "kind": sample["kind"], "image": sample["image"],
                "label": label, "similar": similar, "start": recorded.timestamp(),
                "score": sample.get("score"),
            })
    return results, False, omitted


def review_summary(root, examples, page, size):
    """Choose representative doubts across recording hours. The full view keeps all crops."""
    by_hour = defaultdict(list)
    for path in sorted(root.glob("legacycam_*.review.json"), reverse=True):
        try:
            hour = datetime.strptime(path.name[10:21], "%Y%m%d_%H").replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if hour not in by_hour and len(by_hour) == 36:
            break
        by_hour[hour].append(path)
    marked = {(item["clip"], item["index"]) for item in examples}
    recent = {kind: [] for kind in KINDS}
    hourly = []
    for paths in by_hour.values():
        candidates = []
        if len(paths) > 8:
            paths = [paths[i * (len(paths) - 1) // 7] for i in range(8)]
        for path in paths:
            clip = path.with_suffix("").with_suffix(".mp4")
            if clip.is_symlink() or not clip.is_file():
                continue
            try:
                start = datetime.strptime(clip.name[10:25], "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            for index, sample in enumerate(read_samples(clip)):
                if (clip.name, index) not in marked:
                    candidates.append((sample, clip.name, index, start))
        chosen = {kind: [] for kind in KINDS}
        for kind in KINDS:
            earlier = recent[kind]
            count = 0
            ordered = sorted(
                (item for item in candidates if item[0]["kind"] == kind),
                key=lambda item: (item[0]["score"] if isinstance(item[0].get("score"), (int, float)) else 0.65, -item[3]),
            )
            for sample, clip, index, start in ordered:
                if any(abs(start - t) < 60 or _review_positive_match(sample, other) for t, other in earlier):
                    continue
                if matching_label(sample, examples, for_review=True):
                    continue
                earlier.append((start, sample))
                chosen[kind].append({
                    "clip": clip, "index": index, "kind": kind, "image": sample["image"],
                    "start": start, "label": None, "similar": None, "score": sample.get("score"),
                })
                count += 1
                if count == 2:
                    break
        hourly.append(chosen)
    result = [group[kind][index] for index in range(2) for group in hourly for kind in KINDS
              if index < len(group[kind])]
    result = result[:36]
    return result[page * size:(page + 1) * size], len(result) > (page + 1) * size, 0
