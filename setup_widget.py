"""Build and install the first-launch Mac app from source. Account setup happens in the app."""
import argparse
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
WIDGET = ROOT / "scripts/gauge_cluster/widget/build.sh"
APP = "Gauge Widget.app"


def setup(dry_run=False):
    if sys.platform != "darwin" or sys.version_info < (3, 11):
        raise ValueError("Use macOS and Python 3.11 or newer.")
    app = Path.home() / "Applications" / APP
    if app.is_symlink():
        raise ValueError(f"Refusing to replace a link at {app}")
    if app.exists():
        info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != "local.gauge-widget":
            raise ValueError(f"Refusing to replace unrelated app at {app}")
    print(f"Widget: {app}")
    if dry_run:
        return
    app.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=app.parent) as temp:
        stage = Path(temp)
        subprocess.run(["sh", str(WIDGET), temp], check=True, cwd=ROOT,
                       env=dict(os.environ, PYTHON=sys.executable), stdout=subprocess.DEVNULL)
        previous = stage / "previous.app"
        if app.exists():
            app.rename(previous)
        try:
            (stage / APP).rename(app)
        except BaseException:
            if previous.exists():
                previous.rename(app)
            raise
    print('Installed. Launch with open "$HOME/Applications/Gauge Widget.app"')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="check the destination without installing")
    try:
        setup(parser.parse_args().dry_run)
    except (OSError, ValueError, plistlib.InvalidFileException, subprocess.CalledProcessError) as error:
        sys.exit(f"Setup failed: {error}")
