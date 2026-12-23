"""Receive individual JPEG frames from LegacyCam and return normalized boxes."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

MAX_JPEG_BYTES = 8 * 1024 * 1024
cv2.setNumThreads(1)
FACE = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
if FACE.empty():
    raise RuntimeError("Could not load OpenCV frontal face cascade")
PEOPLE = cv2.HOGDescriptor()
PEOPLE.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())

ROTATIONS = {"90": cv2.ROTATE_90_CLOCKWISE, "180": cv2.ROTATE_180, "270": cv2.ROTATE_90_COUNTERCLOCKWISE}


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
    if "faces" in kinds:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        detections["faces"] = FACE.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(24, 24))
    if "people" in kinds:
        detections["people"] = []
        if width >= 64 and height >= 128:
            detections["people"], _ = PEOPLE.detectMultiScale(frame, winStride=(8, 8), padding=(8, 8), scale=1.05)
    return {
        kind: [
            [max(0, int(x)) / width, max(0, int(y)) / height,
             min(width, int(x + w)) / width, min(height, int(y + h)) / height]
            for x, y, w, h in boxes
        ]
        for kind, boxes in detections.items()
    }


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
