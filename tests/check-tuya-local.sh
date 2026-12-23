#!/usr/bin/env bash
# Pass the absolute path of custom_components/tuya_local and the matching TinyTuya wheel.
set -euo pipefail
cd "$(dirname "$0")/.."
docker run --rm --network none \
  --mount "type=bind,source=$PWD,target=/source,readonly" \
  --mount "type=bind,source=${1:?Tuya Local directory required},target=/tuya_local,readonly" \
  --mount "type=bind,source=${2:?TinyTuya wheel required},target=/tinytuya.whl,readonly" \
  --env PYTHONPATH=/tinytuya.whl \
  --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.2 /source/tests/check_tuya_local.py
