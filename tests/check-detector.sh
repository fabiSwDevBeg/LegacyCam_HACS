#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
docker build --tag legacycam-detector:test detector
docker run --rm --network none -i --entrypoint python legacycam-detector:test - <<'PY'
from http.server import HTTPServer
import json
from threading import Thread
from urllib.request import Request, urlopen

import cv2
import numpy as np

from server import Handler

server = HTTPServer(("127.0.0.1", 0), Handler)
Thread(target=server.serve_forever, daemon=True).start()
try:
    ok, jpeg = cv2.imencode(".jpg", np.zeros((288, 352, 3), dtype=np.uint8))
    assert ok
    url = f"http://127.0.0.1:{server.server_port}/detect?kinds=faces,people&rotation=90"
    with urlopen(Request(url, data=jpeg.tobytes()), timeout=20) as response:
        assert json.load(response) == {"faces": [], "people": [], "scores": {"faces": [], "people": []}}
    print("Verified detector model loading and HTTP response offline.")
finally:
    server.shutdown()
    server.server_close()
PY
