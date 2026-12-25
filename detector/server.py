"""Receive individual JPEG frames from LegacyCam and return normalized boxes."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

MAX_JPEG_BYTES = 8 * 1024 * 1024
cv2.setNumThreads(1)
FACE = cv2.FaceDetectorYN.create(
    str(Path(__file__).with_name("yunet.onnx")), "", (320, 320), 0.65, 0.3, 500,
)
PERSON_CONFIDENCE = float(os.environ.get("LEGACYCAM_PERSON_CONFIDENCE", "0.45"))
if not 0 < PERSON_CONFIDENCE < 1:
    raise ValueError("LEGACYCAM_PERSON_CONFIDENCE must be between 0 and 1")

YOLOX_SIZE = 640
PEOPLE = cv2.dnn.readNetFromONNX(str(Path(__file__).with_name("yolox.onnx")))
# The OpenCV Zoo export returns an undecoded 80-class COCO head.
grids, strides = [], []
for stride in (8, 16, 32):
    axis = np.arange(YOLOX_SIZE // stride)
    x, y = np.meshgrid(axis, axis)
    grids.append(np.stack((x, y), axis=-1).reshape(-1, 2))
    strides.append(np.full(x.size, stride))
YOLOX_GRID = np.concatenate(grids).astype(np.float32)
YOLOX_STRIDES = np.concatenate(strides).astype(np.float32)[:, None]

ROTATIONS = {"90": cv2.ROTATE_90_CLOCKWISE, "180": cv2.ROTATE_180, "270": cv2.ROTATE_90_COUNTERCLOCKWISE}


def detect_people(frame):
    """Run YOLOX and return normalized boxes for the COCO person class."""
    height, width = frame.shape[:2]
    scale = YOLOX_SIZE / max(height, width)
    resized_width = max(1, int(width * scale))
    resized_height = max(1, int(height * scale))
    padded = np.full((YOLOX_SIZE, YOLOX_SIZE, 3), 114, dtype=np.uint8)
    padded[:resized_height, :resized_width] = cv2.resize(frame, (resized_width, resized_height))
    PEOPLE.setInput(cv2.dnn.blobFromImage(padded, swapRB=True))
    prediction = PEOPLE.forward()[0]
    scores = prediction[:, 4] * prediction[:, 5]  # class 0 is person
    selected = (scores >= PERSON_CONFIDENCE) & (prediction[:, 5:].argmax(axis=1) == 0)
    if not selected.any():
        return [], []
    boxes = prediction[selected, :4].copy()
    strides = YOLOX_STRIDES[selected]
    boxes[:, :2] = (boxes[:, :2] + YOLOX_GRID[selected]) * strides
    boxes[:, 2:] = np.exp(boxes[:, 2:]) * strides
    boxes[:, :2] -= boxes[:, 2:] / 2
    selected_scores = scores[selected].tolist()
    keep = cv2.dnn.NMSBoxes(boxes.tolist(), selected_scores, PERSON_CONFIDENCE, 0.45)
    return normalize_boxes(((boxes[i], selected_scores[i]) for i in keep), resized_width, resized_height)


def normalize_boxes(boxes, width, height):
    normalized = []
    confidence = []
    for (x, y, w, h), score in boxes:
        x1 = max(0, float(x) / width)
        y1 = max(0, float(y) / height)
        x2 = min(1, float(x + w) / width)
        y2 = min(1, float(y + h) / height)
        if x1 < x2 and y1 < y2:
            normalized.append([x1, y1, x2, y2])
            confidence.append(round(float(score), 4))
    return normalized, confidence


def detect(jpeg, kinds, rotation):
    frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("Invalid JPEG")
    if rotation != "0":
        frame = cv2.rotate(frame, ROTATIONS[rotation])
    height, width = frame.shape[:2]
    if max(height, width) > 640:
        scale = 640 / max(height, width)
        frame = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))))
    height, width = frame.shape[:2]
    detections = {}
    scores = {}
    if "faces" in kinds:
        FACE.setInputSize((width, height))
        _, faces = FACE.detect(frame)
        pairs = () if faces is None else ((row[:4], row[-1]) for row in faces)
        detections["faces"], scores["faces"] = normalize_boxes(pairs, width, height)
    if "people" in kinds:
        detections["people"], scores["people"] = detect_people(frame)
    return {**detections, "scores": scores}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(4)

    def do_POST(self):
        path = urlsplit(self.path)
        if path.path != "/detect":
            self.send_error(404)
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            query = parse_qs(path.query)
            kinds = set(query.get("kinds", [""])[0].split(","))
            rotation = query.get("rotation", ["0"])[0]
            if not 0 < size <= MAX_JPEG_BYTES or not kinds <= {"faces", "people"}:
                raise ValueError("Invalid request")
            if rotation not in ("0", *ROTATIONS):
                raise ValueError("Invalid rotation")
            jpeg = self.rfile.read(size)
            if not jpeg.startswith(b"\xff\xd8") or not jpeg.endswith(b"\xff\xd9"):
                raise ValueError("Invalid JPEG")
            response = json.dumps(detect(jpeg, kinds, rotation)).encode()
        except (ValueError, cv2.error, TimeoutError):
            self.send_error(400)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, format, *args):
        pass


if __name__ == "__main__":
    HTTPServer(("0.0.0.0", 8091), Handler).serve_forever()
