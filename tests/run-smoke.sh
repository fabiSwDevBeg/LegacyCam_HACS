#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
node --check custom_components/legacycam/frontend/panel.js
node tests/panel-navigation.mjs
docker run --rm --network none \
  --mount "type=bind,source=$PWD,target=/source,readonly" \
  --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.2 /source/tests/smoke.py
