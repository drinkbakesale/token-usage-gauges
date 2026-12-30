#!/bin/sh
# Use a clean universal2 Python.org environment with PyInstaller.
set -eu
cd "$(dirname "$0")/../../.."
mkdir -p dist
build=$(mktemp -d "${TMPDIR:-/tmp}/gauges.XXXXXX")
trap 'rm -rf "$build"' EXIT
export PYINSTALLER_CONFIG_DIR="$build/cache"
python3 -m PyInstaller --noconfirm --log-level WARN --onedir --target-arch universal2 \
    --name GaugeHelper --distpath "$build" --workpath "$build/work" --specpath "$build" \
    --paths "$PWD" scripts/gauge_cluster/wizard.py
GAUGE_HELPER_DIR="$build/GaugeHelper" sh scripts/gauge_cluster/widget/build.sh "$build"
app="$build/Gauge Widget.app"
codesign --verify --deep --strict "$app"
ditto -c -k --keepParent --norsrc "$app" dist/Gauge-Widget-macOS.zip
