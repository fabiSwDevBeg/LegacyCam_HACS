#!/usr/bin/env bash
# Build the two Linux binaries used by Home Assistant Container and HAOS.
set -euo pipefail
cd "$(dirname "$0")"
target=../custom_components/legacycam/bin
mkdir -p "$target"
go test ./...
export CGO_ENABLED=0 GOOS=linux
for arch in amd64 arm64; do
  GOARCH="$arch" go build -buildvcs=false -trimpath -ldflags="-s -w" -o "$target/tuya-video-$arch" .
done
go list -deps -f '{{if .Module}}{{if not .Module.Main}}{{.Module.Dir}}{{end}}{{end}}' . |
  sort -u | while IFS= read -r dir; do
    for file in "$dir"/LICENSE "$dir"/LICENSE.md "$dir"/LICENSE.txt "$dir"/COPYING; do
      if [[ -f "$file" ]]; then
        printf '\n%s\n' "${dir#*/pkg/mod/}"
        cat "$file"
        break
      fi
    done
  done > "$target/THIRD_PARTY_LICENSES.txt"
{
  printf '\n%s\n' 'github.com/thekoma/aventproxy/avent-webrtc-bridge/pkg/lan (2026.12.0)'
  cat internal/aventlan/LICENSE
} >> "$target/THIRD_PARTY_LICENSES.txt"
