#!/bin/bash
# Runs as an unprivileged user after APT installs the actual .deb.
set -euo pipefail
app=/opt/optimizevdb
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home" QT_QPA_PLATFORM=offscreen
mkdir -p "$HOME"
source="$tmp/煙.0001.vdb"
optimizevdb --help
"$app/native/optimizevdb-worker" fixture "$source"
before=$(sha256sum "$source")
optimizevdb optimize "$source"
optimized="$tmp/Optimized/煙.0001.vdb"
optimizevdb compare "$source" "$optimized"
optimizevdb devices
optimizevdb render-compare "$source" "$optimized" --resolution 96 --samples 2
test "$before" = "$(sha256sum "$source")"
"$app/OptimizeVDB" --smoke-test
