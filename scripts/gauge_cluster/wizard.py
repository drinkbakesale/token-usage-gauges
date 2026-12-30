"""Local bridge for the Mac setup window. Never return CLI output or settings to the UI."""
from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scripts.gauge_cluster import collector, install, limits, mode, statusline_wrapper

PROVIDERS = ("claude", "codex")
LOGIN = {"claude": ["auth", "login"], "codex": ["login"]}
STATUS = {"claude": ["auth", "status", "--json"], "codex": ["login", "status"]}
CONNECTIONS = "connections.json"


class BundledPaths(install.Paths):
    """Keep the status-line executable available if the user moves the app."""
    def __init__(self, home):
        super().__init__(home)
        self.binary = Path(sys.executable).resolve()
        self.runtime = self.state / ("runtime-" + self.wrapper_hash()[:16])

    def wrapper_hash(self):
        return hashlib.sha256(self.binary.read_bytes()).hexdigest()

    def copy_runtime(self):
        self.state.chmod(0o700)
        if not self.runtime.exists():
            with tempfile.TemporaryDirectory(dir=self.state) as tmp:
                copy = Path(tmp) / "runtime"
                shutil.copytree(self.binary.parent, copy, symlinks=True)
                copy.rename(self.runtime)

    def command(self, original):
        return " ".join([shlex.quote(str(self.runtime / self.binary.name)), "wrap",
                         shlex.quote(str(self.state / "subscription.json")),
                         '"${LC_CTYPE+=$LC_CTYPE}"', shlex.quote(original or "")])


def locate(home, name):
    folders = [home / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
               home / ".npm-global/bin", home / ".volta/bin", home / ".bun/bin"]
    folders += sorted((home / ".nvm/versions/node").glob("*/bin"), reverse=True)
    return next((d / name for d in folders if (d / name).is_file() and os.access(d / name, os.X_OK)), None)


def status(home, name):
    binary = locate(home, name)
    if not binary:
        return "missing"
    try:
        result = subprocess.run([binary, *STATUS[name]], env=limits._environment(binary), cwd=home,
                                capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
        if result.returncode:
            return "login"
        if name == "claude" and json.loads(result.stdout).get("loggedIn") is not True:
            return "login"
        return "ready"
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired):
        return "unknown"


def terminal(paths, name, session=False):
    binary = locate(paths.home, name)
    if not binary:
        raise ValueError("The command is missing. Check installation and try again.")
    paths.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    script = paths.state / ("Open Claude.command" if session else f"Sign in to {name}.command")
    args = [] if session else LOGIN[name]
    with tempfile.NamedTemporaryFile(mode="w", dir=paths.state, delete=False) as f:
        f.write('#!/bin/sh\ncd "$HOME" || exit 1\n')
        f.write('export PATH=' + shlex.quote(limits._environment(binary)["PATH"]) + '\n')
        f.write('exec ' + shlex.join([str(binary), *args]) + '\n')
    os.chmod(f.name, 0o700)
    os.replace(f.name, script)
    return {"script": str(script)}


def configured(paths):
    saved = collector.read_json(paths.state / CONNECTIONS)
    if not isinstance(saved, list) or not saved or any(n not in PROVIDERS for n in saved):
        return []
    return saved


def remove_capture(paths):
    if not paths.manifest.exists():
        return
    install.uninstall(paths, dry_run=True)
    active = mode.current(paths.settings, paths.state)
    if active:
        mode.toggle(active, paths.settings, paths.state)
    install.uninstall(paths)


def connect(paths, names):
    if not names or any(n not in PROVIDERS for n in names):
        raise ValueError("Choose at least one account.")
    for name in names:
        if status(paths.home, name) != "ready":
            raise ValueError("Sign in and check accounts again before connecting.")
    paths.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    if "claude" in names:
        paths.settings.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not paths.settings.exists():
            with paths.settings.open("x") as f:
                os.fchmod(f.fileno(), 0o600)
                f.write("{}\n")
        install.install(paths)
    else:
        remove_capture(paths)
    collector.atomic_write_json(paths.state / CONNECTIONS, names)
    return {"connected": names}


def main(argv):
    action, *args = argv
    if action == "wrap":
        return statusline_wrapper.main(args)
    paths = (BundledPaths if getattr(sys, "frozen", False) else install.Paths)(Path.home())
    if action == "status":
        with ThreadPoolExecutor(max_workers=2) as pool:
            states = dict(zip(PROVIDERS, pool.map(lambda n: status(paths.home, n), PROVIDERS)))
        result = dict(states, connected=configured(paths))
    elif action == "login" and args in (["claude"], ["codex"]):
        result = terminal(paths, args[0])
    elif action == "session":
        result = terminal(paths, "claude", session=True)
    elif action == "connect":
        result = connect(paths, args)
    elif action == "disconnect":
        remove_capture(paths)
        (paths.state / CONNECTIONS).unlink(missing_ok=True)
        result = {"connected": []}
    else:
        names = configured(paths)
        if not names:
            raise ValueError("Open Set Up Gauges to connect an account.")
        common = ["--state-dir", str(paths.state), "--out-dir", str(paths.out),
                  "--claude-home", str(paths.home / ".claude")]
        if action == "collector" and args in ([], ["--once"]):
            tools = {n: locate(paths.home, n) for n in names}
            return collector.main(common + args, connections=tools)
        if action == "mode" and "claude" in names:
            return mode.main(common + args)
        raise ValueError("Connect Claude Code to use the switches.")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except install.Conflict:
        print(json.dumps({"error": "Your Claude status line changed. Restore its previous setting before trying again."}))
        sys.exit(2)
    except (install.InstallError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}))
        sys.exit(2)
