"""First launch through real helper processes, with fake CLIs in a disposable home."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.gauge_cluster import wizard, install


@pytest.fixture
def demo(tmp_path):
    home = tmp_path / "User's Home"
    paths = install.Paths(home)
    folder = home / ".local/bin"
    folder.mkdir(parents=True)
    fake = '''#!/bin/sh
case "$1 $2" in
  "auth status") echo '{"loggedIn":true,"email":"test@example.invalid"}' ;;
  "login status") echo "Signed in" >&2 ;;
  "app-server ")
    read -r a; read -r b; read -r c
    echo '{"id":2,"result":{"rateLimits":{"primary":{"usedPercent":23,"resetsAt":4000000000}}}}' ;;
  "-p /usage") exit 0 ;;
  *) exit 1 ;;
esac
'''
    for name in wizard.PROVIDERS:
        binary = folder / name
        binary.write_text(fake)
        binary.chmod(0o700)
    env = dict(os.environ, HOME=str(home))
    helper = os.environ.get("GAUGE_TEST_HELPER")
    command = [helper] if helper else [sys.executable, "-m", "scripts.gauge_cluster.wizard"]

    def run(*args, ok=True):
        proc = subprocess.run(command + list(args), env=env, timeout=45, capture_output=True)
        assert (proc.returncode == 0) == ok, (proc.stdout, proc.stderr)
        assert b"test@example" not in proc.stdout + proc.stderr
        return json.loads(proc.stdout) if proc.stdout else {}

    return paths, run, env


def test_first_run(demo):
    paths, run, env = demo
    assert run("status") == {"claude": "ready", "codex": "ready", "connected": []}
    assert not paths.settings.exists() and not paths.state.exists()
    run("connect", "claude", "codex")
    settings = json.loads(paths.settings.read_bytes())
    command = settings["statusLine"]["command"]
    run("connect", "claude", "codex")
    assert json.loads(paths.settings.read_bytes()) == settings
    payload = {"rate_limits": {"seven_day": {"used_percentage": 31, "resets_at": time.time() + 172800}}}
    subprocess.run(["/bin/sh", "-c", command], input=json.dumps(payload).encode(), env=env, check=True)
    run("collector", "--once")
    gauges = json.loads((paths.out / "telemetry.json").read_bytes())["gauges"]
    assert gauges["weekly"]["value"] == 31 and gauges["astra"]["value"] == 23
    assert set(gauges) >= {"daily", "weekly", "tokens", "agents", "controller", "fable", "astra"}
    run("disconnect")
    assert json.loads(paths.settings.read_bytes()) == {}
    assert not wizard.configured(paths)


def test_codex_only_and_sign_in(demo):
    paths, run, _ = demo
    claude = paths.home / ".local/bin/claude"
    claude.write_text("#!/bin/sh\nexit 1\n")
    assert run("status")["claude"] == "login"
    assert run("connect", "claude", ok=False)["error"]
    login = Path(run("login", "claude")["script"])
    assert "auth login" in login.read_text() and login.stat().st_mode & 0o777 == 0o700
    run("connect", "codex")
    run("collector", "--once")
    gauges = json.loads((paths.out / "telemetry.json").read_bytes())["gauges"]
    assert gauges["astra"]["value"] == 23 and gauges["weekly"]["value"] is None
    assert not paths.settings.exists() and not (paths.state / "transcripts.json").exists()
    assert run("mode", "eco", ok=False)["error"]
    run("disconnect")
    assert not paths.settings.exists()


def test_preserve_existing_settings_and_conflict(demo):
    paths, run, env = demo
    paths.settings.parent.mkdir()
    original = {"statusLine": {"type": "command", "command": "cat"}, "theme": "dark"}
    paths.settings.write_text(json.dumps(original))
    run("connect", "claude")
    command = json.loads(paths.settings.read_bytes())["statusLine"]["command"]
    assert subprocess.check_output(["/bin/sh", "-c", command], env=env, input=b"test") == b"test"
    run("connect", "codex")
    assert json.loads(paths.settings.read_bytes()) == original
    run("connect", "claude")
    paths.settings.write_text(json.dumps(dict(original, statusLine={"type": "command", "command": "echo edited"})))
    assert run("disconnect", ok=False)["error"]
    assert "echo edited" in paths.settings.read_text()
    assert wizard.configured(paths) == ["claude"]


def test_missing_and_malformed(demo, monkeypatch):
    paths, run, _ = demo
    monkeypatch.setattr(wizard, "locate", lambda *_: None)
    assert wizard.status(paths.home, "codex") == "missing"
    paths.settings.parent.mkdir()
    paths.settings.write_text("{broken")
    assert run("connect", "claude", ok=False)["error"]
    assert paths.settings.read_text() == "{broken"
    assert not wizard.configured(paths)


def test_first_reading_from_fresh_cache(demo):
    paths, run, _ = demo
    run("connect", "claude")
    entry = {"kind": "weekly_all", "percent": 34, "resets_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 172800)), "scope": None}
    cache = {"fetchedAtMs": time.time() * 1000, "utilization": {"limits": [entry]}}
    (paths.home / ".claude.json").write_text(json.dumps({"cachedUsageUtilization": cache}))
    run("collector", "--once")
    data = json.loads((paths.out / "telemetry.json").read_bytes())["gauges"]
    assert data["weekly"]["value"] == 34 and data["fable"]["value"] is None
