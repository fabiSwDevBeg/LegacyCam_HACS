#!/usr/bin/env bash
# Test the files GitHub serves for a branch, before the release build adds anything.
set -euo pipefail
cd "$(dirname "$0")/.."
git archive --format=zip --prefix=LegacyCam_HACS-main/ "${1:-HEAD}" |
  docker run --rm -i --network none \
    --mount "type=bind,source=$PWD/tests,target=/tests,readonly" \
    --entrypoint python ghcr.io/home-assistant/home-assistant:2026.12.2 /tests/check_marketplace.py
