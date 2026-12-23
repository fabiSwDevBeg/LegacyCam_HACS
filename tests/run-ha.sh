#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
bash tests/run-smoke.sh
docker run --rm --network none \
  --mount "type=bind,source=$PWD,target=/source,readonly" \
  --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.2 -u /source/tests/settings_scenarios.py
