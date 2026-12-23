# LegacyCam Home Assistant integration tests

Run `bash tests/run-ha.sh` from the directory containing `custom_components`. Docker runs Home Assistant Core 2026.12.2 with the network disabled. The tests use temporary HA configuration directories and need no physical camera or account.

- `smoke.py` exercises authentication, options through HA’s HTTP API, one upstream for dashboard viewers, motion, recording and vision, native snapshots, HTTP video, simulated Tuya H.264, privacy, reconnect, clip speed, retention and signed playback.
- `settings_scenarios.py` changes the simulated iPhone’s resolution, JPEG quality and frame rate during recording. It verifies readable MP4 clips before and after the size change, combined option changes, and recovery from 503, invalid JPEG and stalled input.
- `simulate_camera.py` supplies controllable JPEG and status messages. Both suites reuse `harness.py` for option submission and output checks. To run a fault manually, use `python3 tests/simulate_camera.py --resolution 640x480 --quality 40 --fps 8 --fault stall`. Omit `--fault` for a healthy feed.
- `bash tests/check-tuya-local.sh ABSOLUTE_TUYA_LOCAL_DIR ABSOLUTE_TINYTUYA_WHEEL` exercises the installed Tuya Local pairing implementation with simulated Smart Life and LAN responses. CI supplies Tuya Local 2026.12.0 and TinyTuya 1.22.0.
- `bash tests/check-detector.sh` builds the image with the checksummed YOLOX weights and exercises the HTTP endpoint offline with a generated image.

The GitHub workflow also validates Marketplace extraction from a Git checkout and builds the two Go readers. Its checks gate the published integration, detector and test archives.
