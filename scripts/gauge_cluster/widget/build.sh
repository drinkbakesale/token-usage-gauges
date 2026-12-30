#!/bin/sh
set -eu
here=$(cd "$(dirname "$0")" && pwd)
app="${1:-$HOME/Applications}/Gauge Widget.app"
res="$app/Contents/Resources"
mkdir -p "$app/Contents/MacOS" "$res/dashboard/assets" "$res/dashboard/src"
cd "$here/../../.."
cp dashboard/app.js dashboard/index.html "$res/dashboard/"
cp dashboard/assets/*.webp "$res/dashboard/assets/"
cp dashboard/src/scene.json "$res/dashboard/src/"
cp docs/dashboard.png "$res/"
if [ -n "${GAUGE_HELPER_DIR:-}" ]; then
    ditto --norsrc "$GAUGE_HELPER_DIR" "$res/GaugeHelper"
    mkdir -p "$res/Licenses"
    python3 - "$res/Licenses" <<'PY'
import shutil, sys, sysconfig
from pathlib import Path
import importlib.metadata
target = Path(sys.argv[1])
shutil.copyfile(Path(sysconfig.get_path("stdlib")) / "LICENSE.txt", target / "Python.txt")
dist = importlib.metadata.distribution("pyinstaller")
license = next(f for f in dist.files if f.name == "COPYING.txt")
shutil.copyfile(dist.locate_file(license), target / "PyInstaller.txt")
PY
else
    mkdir -p "$res/scripts/gauge_cluster"
    cp scripts/__init__.py "$res/scripts/"
    for module in __init__ collector dirscan fsevents install limits mode sources statusline_wrapper telemetry transcripts usage wizard; do
        cp "scripts/gauge_cluster/$module.py" "$res/scripts/gauge_cluster/"
    done
fi
for arch in arm64 x86_64; do
    swiftc -O -target "$arch-apple-macosx14.0" "$here/GaugeWidget.swift" "$here/Setup.swift" -o "$app/Contents/MacOS/$arch"
done
lipo -create "$app/Contents/MacOS/arm64" "$app/Contents/MacOS/x86_64" -output "$app/Contents/MacOS/GaugeWidget"
"${PYTHON:-python3}" - "$app/Contents" <<'PY'
import os, plistlib, sys
from pathlib import Path
root = Path(sys.argv[1])
for arch in ("arm64", "x86_64"):
    (root / "MacOS" / arch).unlink()
info = {"CFBundleExecutable": "GaugeWidget", "CFBundleIdentifier": "local.gauge-widget",
        "CFBundleName": "Gauge Widget", "CFBundlePackageType": "APPL", "LSUIElement": True,
        "CFBundleVersion": "2", "CFBundleShortVersionString": "2.0", "LSMinimumSystemVersion": "14.0"}
if not os.environ.get("GAUGE_HELPER_DIR"):
    info["GaugePython"] = os.path.realpath(getattr(sys, "_base_executable", sys.executable))
with (root / "Info.plist").open("wb") as out:
    plistlib.dump(info, out)
PY
codesign --force -s - "$app"
echo "$app"
