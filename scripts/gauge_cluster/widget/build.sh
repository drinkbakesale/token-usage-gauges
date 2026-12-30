#!/bin/sh
# Build "Gauge Widget.app" into ~/Applications (or $1). Run from anywhere in the checkout.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
app="${1:-$HOME/Applications}/Gauge Widget.app"
mkdir -p "$app/Contents/MacOS"
swiftc -O "$here/GaugeWidget.swift" -o "$app/Contents/MacOS/GaugeWidget"
cd "$here/../../.."
"${PYTHON:-python3}" - "$app/Contents/Info.plist" <<'PY'
import plistlib, sys
from pathlib import Path
from scripts.gauge_cluster.install import Paths
paths = Paths(Path.home())
with open(sys.argv[1], "wb") as out:
    plistlib.dump({"CFBundleExecutable": "GaugeWidget", "CFBundleIdentifier": "local.gauge-widget",
                   "CFBundleName": "Gauge Widget", "CFBundlePackageType": "APPL", "LSUIElement": True,
                   "GaugeExport": str(paths.out), "GaugeCollector": paths.start_command(),
                   "GaugeMode": paths.mode_command()}, out)
PY
codesign --force -s - "$app"
echo "$app"
