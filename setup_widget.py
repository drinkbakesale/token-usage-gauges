"""Install the bundled dashboard, Swift widget and reversible Claude Code capture on macOS."""
import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.gauge_cluster import install

ROOT = Path(__file__).resolve().parent
WIDGET = ROOT / "scripts/gauge_cluster/widget/build.sh"
APP = "Gauge Widget.app"


def dashboard_files(folder):
    scene = json.loads((folder / "src/scene.json").read_bytes())
    names = {scene["face"]}
    for gauge in scene["gauges"]:
        names.add(gauge["hub"]["art"])
        names.update(gauge["lamp"]["art"].values())
    for toggle in scene["toggles"]:
        names.update(toggle["art"].values())
    if any(Path(name).name != name for name in names):
        raise ValueError("Invalid artwork path")
    files = ["index.html", "app.js", "src/scene.json", *["assets/" + n for n in sorted(names)]]
    for name in files:
        if not (folder / name).is_file():
            raise FileNotFoundError(folder / name)
    return files


def setup(dry_run=False):
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        raise ValueError("Use macOS and Python 3.11 or newer.")
    home = Path.home()
    paths = install.Paths(home)
    app = home / "Applications" / APP
    folder = ROOT / "dashboard"
    files = dashboard_files(folder)
    if app.exists():
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != "local.gauge-widget" or app.is_symlink():
            raise ValueError(f"Refusing to replace unrelated app at {app}")
    install.install(paths, dry_run=True)
    print(f"Widget: {app}\nDashboard: {paths.out}\nRuntime: {paths.state}")
    print(f"Wrap statusLine.command in {paths.settings}")
    for name in ("claude", "codex"):
        binary = home / ".local/bin" / name
        if not os.access(binary, os.X_OK):
            print(f"Optional usage refresh unavailable without {binary}")
    if dry_run:
        return

    app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent) as temp:
        stage = Path(temp)
        subprocess.run(["sh", str(WIDGET), temp], check=True, cwd=ROOT,
                       env=dict(os.environ, PYTHON=sys.executable), stdout=subprocess.DEVNULL)
        # Copy only the shipped files. Preserve any live snapshot and unrelated files.
        for name in files:
            dest = paths.out / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            install._copy(folder / name, dest)
        previous = stage / "previous.app"
        if app.exists():
            app.rename(previous)
        try:
            (stage / APP).rename(app)
            install.install(paths)
        except BaseException:
            if app.exists():
                app.rename(stage / APP)
            if previous.exists():
                previous.rename(app)
            raise
    print('Installed. Launch with open "$HOME/Applications/Gauge Widget.app"')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="check paths and settings without installing")
    try:
        setup(parser.parse_args().dry_run)
    except (OSError, ValueError, KeyError, install.InstallError, install.Conflict,
            plistlib.InvalidFileException, subprocess.CalledProcessError) as error:
        sys.exit(f"Setup failed: {error}")
