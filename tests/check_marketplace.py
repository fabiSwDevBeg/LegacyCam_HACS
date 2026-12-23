"""Verify that Marketplace can install LegacyCam without a GitHub release."""

import json
from pathlib import Path
import sys
import tempfile

from homeassistant.components.marketplace.repositories.base import RepositoryArchive


archive = RepositoryArchive(sys.stdin.buffer.read())
metadata = json.loads(archive.read("hacs.json"))
assert not metadata.get("zip_release"), "Branch installs cannot require a GitHub release asset"
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    archive.extract_directory("custom_components/legacycam", folder)
    assert json.loads((root / "manifest.json").read_text())["domain"] == "legacycam"
    for path in ("__init__.py", "tuya_video.py", "frontend/panel.js", "bin/THIRD_PARTY_LICENSES.txt"):
        assert (root / path).is_file(), path
    for arch, machine in (("amd64", 62), ("arm64", 183)):
        with (root / "bin" / f"tuya-video-{arch}").open("rb") as binary:
            header = binary.read(20)
        assert header[:4] == b"\x7fELF" and int.from_bytes(header[18:20], "little") == machine
    print("Marketplace extracted LegacyCam and both Tuya readers from the Git archive.")
