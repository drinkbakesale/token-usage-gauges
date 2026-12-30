"""Build the source edition without writing any account settings before consent."""
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from setup_widget import APP, ROOT
from scripts.gauge_cluster.install import Paths


def test_widget_setup_and_reinstall(tmp_path):
    home = tmp_path / "Test Home"
    paths = Paths(home)
    app = home / "Applications" / APP
    env = dict(os.environ, HOME=str(home))
    env.setdefault("CLANG_MODULE_CACHE_PATH", str(tmp_path / "clang"))

    def setup(*args):
        subprocess.run([sys.executable, str(ROOT / "setup_widget.py"), *args], cwd=tmp_path,
                       env=env, check=True, timeout=300)

    setup("--dry-run")
    assert not app.exists() and not paths.state.exists() and not paths.out.exists()
    setup()
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(app)], check=True)
    with (app / "Contents/Info.plist").open("rb") as f:
        info = plistlib.load(f)
    resources = app / "Contents/Resources"
    assert Path(info["GaugePython"]).exists()
    assert (resources / "scripts/gauge_cluster/wizard.py").is_file()
    assert not paths.settings.exists() and not paths.state.exists()
    for source in (ROOT / "dashboard").rglob("*"):
        if source.is_file() and source.name != "telemetry.json" and not source.name.startswith("."):
            assert (resources / source.relative_to(ROOT)).read_bytes() == source.read_bytes()
    assert not (resources / "dashboard/telemetry.json").exists()
    paths.settings.parent.mkdir(parents=True)
    paths.settings.write_text('{"theme":"dark"}')
    setup()
    assert paths.settings.read_text() == '{"theme":"dark"}'
    assert not paths.state.exists()
