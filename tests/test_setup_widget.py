"""Exercise the packaged setup with a throwaway home, no accounts or GUI."""
import json
import os
import plistlib
import subprocess
import sys

from setup_widget import APP, ROOT, dashboard_files
from scripts.gauge_cluster.install import Paths, uninstall


def test_widget_setup_and_reinstall(tmp_path):
    home = tmp_path / "Test Home"
    paths = Paths(home)
    paths.settings.parent.mkdir(parents=True)
    original = {"theme": "dark", "statusLine": {"type": "command", "command": "cat"}}
    paths.settings.write_text(json.dumps(original))
    app = home / "Applications" / APP
    env = dict(os.environ, HOME=str(home), CLANG_MODULE_CACHE_PATH=str(tmp_path / "clang"))

    def setup(*args):
        subprocess.run([sys.executable, str(ROOT / "setup_widget.py"), *args], cwd=tmp_path,
                       env=env, check=True, timeout=180)

    setup("--dry-run")
    assert not app.exists() and not paths.state.exists() and not paths.out.exists()
    assert json.loads(paths.settings.read_bytes()) == original
    setup()
    subprocess.run(["codesign", "--verify", str(app)], check=True)
    with (app / "Contents/Info.plist").open("rb") as f:
        info = plistlib.load(f)
    assert info["GaugeExport"] == str(paths.out)
    assert info["GaugeCollector"] == paths.start_command()
    assert info["GaugeMode"] == paths.mode_command()
    for name in dashboard_files(ROOT / "dashboard"):
        assert (paths.out / name).read_bytes() == (ROOT / "dashboard" / name).read_bytes()
    snapshot = paths.out / "telemetry.json"
    assert not snapshot.exists()
    subprocess.run(["/bin/sh", "-c", "exec /usr/bin/env " + info["GaugeCollector"] + " --once"],
                   env=env, cwd=home, check=True, timeout=60)
    previous = snapshot.read_bytes()
    assert "gauges" in json.loads(previous)
    setup()
    assert snapshot.read_bytes() == previous
    assert json.loads(paths.settings.read_bytes())["statusLine"]["command"].count("statusline_wrapper.py") == 1
    uninstall(paths)
    assert json.loads(paths.settings.read_bytes()) == original
