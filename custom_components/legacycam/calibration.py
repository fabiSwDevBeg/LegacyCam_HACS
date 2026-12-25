"""Collect two labelled windows from the camera's existing detector loop."""

import math
import time


_SECONDS = 20
_MIN_FRAMES = 8
_MIN_POSITIVES = 3


class Calibration:
    def __init__(self, similar):
        self._similar = similar
        self.cancel()

    def cancel(self):
        self.context = None
        self.phase = None
        self.started = 0
        self.expires = 0
        self.frames = 0
        self.positive_frames = 0
        self.samples = []
        self.negatives = ()

    def status(self, context):
        now = time.monotonic()
        if self.context != context or now >= self.expires:
            self.cancel()
        remaining = max(0, math.ceil(self.started + _SECONDS - now)) if self.phase else 0
        enough = self.frames >= _MIN_FRAMES and (self.phase != "person" or self.positive_frames >= _MIN_POSITIVES)
        return {
            "phase": self.phase, "remaining": remaining, "frames": self.frames,
            "positive_frames": self.positive_frames,
            "ready": bool(self.phase and not remaining and enough),
        }

    def start(self, phase, context):
        status = self.status(context)
        if status["remaining"]:
            raise ValueError("Calibration capture is already in progress")
        if phase == "person":
            if self.phase == "empty" and status["ready"]:
                self.negatives = tuple(sample for sample, count in self.samples if count >= 3)
            elif self.phase != "person":
                raise ValueError("Capture the empty scene first")
        else:
            self.cancel()
        self.phase, self.context = phase, context
        self.started = time.monotonic()
        self.expires = self.started + 300
        self.frames, self.positive_frames, self.samples = 0, 0, []
        return self.status(context)

    def collecting(self, captured):
        return bool(self.phase and self.started <= captured < self.started + _SECONDS)

    def observe(self, samples, captured, generation, rotation):
        if not self.collecting(captured) or not self.context or self.context[:2] != (generation, rotation):
            return
        self.frames += 1
        if self.phase == "person":
            people = [sample for sample in samples if sample["kind"] == "people"]
            faces = [sample for sample in samples if sample["kind"] == "faces"]
            if len(people) != 1 or len(faces) != 1:
                return
            self.positive_frames += 1
        seen = set()
        for sample in samples:
            for index, (candidate, count) in enumerate(self.samples):
                if sample["kind"] == candidate["kind"] and self._similar(sample, candidate):
                    if index not in seen:
                        self.samples[index] = (candidate, count + 1)
                        seen.add(index)
                    break
            else:
                if sum(candidate["kind"] == sample["kind"] for candidate, _ in self.samples) < 12:
                    seen.add(len(self.samples))
                    self.samples.append((sample, 1))

    def examples(self, context):
        if self.phase != "person" or not self.status(context)["ready"]:
            raise ValueError("Capture the person and visible face first")
        return (
            *({**sample, "label": "false"} for sample in self.negatives),
            *({**sample, "label": "true"} for sample, _ in self.samples),
        )
