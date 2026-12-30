"""Install or remove the status-line capture, reversibly.

    python3 -m scripts.gauge_cluster.install install   [--dry-run]
    python3 -m scripts.gauge_cluster.install uninstall [--dry-run]

Install copies the runtime into ``<state>/app`` (so it outlives this checkout)
and changes one field, ``statusLine.command``, in ``<home>/.claude/settings.json``.
The previous command is kept inside the new one and in ``<state>/install.json``.
The collector is not started.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import stat
import sys
import tempfile
from pathlib import Path

from .collector import DEFAULT_STATE_DIR, atomic_write_json, read_json

SOURCE = Path(__file__).resolve().parent
PACKAGE = ("telemetry.py", "sources.py", "fsevents.py", "dirscan.py", "transcripts.py", "usage.py", "collector.py",
           "limits.py", "mode.py", "install.py")
WRAPPER = "statusline_wrapper.py"
MANIFEST = "install.json"


class InstallError(Exception):
    """The input is unusable; nothing was changed."""


class Conflict(InstallError):
    """Someone else's change would be overwritten; nothing was changed."""


def _load(path: Path):
    """(exact bytes, parsed settings, previous status-line command or None)."""
    try:
        raw = path.read_bytes()
        settings = json.loads(raw)
    except FileNotFoundError:
        raise InstallError(f"{path} does not exist") from None
    except (OSError, ValueError) as error:
        raise InstallError(f"{path} could not be read as JSON: {type(error).__name__}") from None
    if not isinstance(settings, dict):
        raise InstallError(f"{path} does not hold a JSON object")
    line = settings.get("statusLine")
    if line is None and "statusLine" not in settings:
        return raw, settings, None
    if not (isinstance(line, dict) and line.get("type") == "command"
            and isinstance(line.get("command"), str)):
        raise InstallError("statusLine is not a command entry; it was left as it is")
    return raw, settings, line["command"]


def _replace_settings(path: Path, expected: bytes, settings: dict):
    """Atomically write ``settings`` only if the file still holds ``expected``."""
    mode = stat.S_IMODE(path.stat().st_mode)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".settings.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(settings, stream, indent=2, ensure_ascii=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        if path.read_bytes() != expected:
            raise Conflict(f"{path} changed while it was being updated; run again")
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _copy(source: Path, target: Path):
    data = source.read_bytes()
    handle, temp = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
    with os.fdopen(handle, "wb") as stream:
        stream.write(data)
    os.replace(temp, target)


class Paths:
    def __init__(self, home, state_dir=None, out_dir=None, python=None):
        self.home = Path(home).expanduser().resolve()
        inside = lambda given, default: (Path(given).expanduser() if given
                                         else self.home / default).resolve()
        self.state = inside(state_dir, DEFAULT_STATE_DIR.removeprefix("~/"))
        self.out = inside(out_dir, ".local/share/skeuoui-review/gauges")
        # Resolved so a virtualenv or version-manager shim is not left in settings.
        self.python = os.path.realpath(python or getattr(sys, "_base_executable", None)
                                       or sys.executable)
        self.settings = (self.home / ".claude" / "settings.json").resolve()
        self.app = self.state / "app"
        self.wrapper = self.app / WRAPPER
        self.manifest = self.state / MANIFEST

    def copy_runtime(self):
        _copy_app(self)

    def wrapper_hash(self):
        return hashlib.sha256((SOURCE / WRAPPER).read_bytes()).hexdigest()

    def command(self, original) -> str:
        return " ".join([
            shlex.quote(self.python), "-I", shlex.quote(str(self.wrapper)),
            shlex.quote(str(self.state / "subscription.json")),
            '"${LC_CTYPE+=$LC_CTYPE}"',
            shlex.quote(original or ""),
        ])

    def mode_command(self) -> str:
        """The ECO/BOOST switch; the caller adds the switch's name."""
        return self.start_command().replace("-m gauge_telemetry.collector", "-m gauge_telemetry.mode")

    def start_command(self) -> str:
        return " ".join([
            f"PYTHONPATH={shlex.quote(str(self.app))}", shlex.quote(self.python),
            "-m gauge_telemetry.collector",
            "--state-dir", shlex.quote(str(self.state)),
            "--out-dir", shlex.quote(str(self.out)),
            "--claude-home", shlex.quote(str(self.home / ".claude")),
        ])


def _copy_app(paths: Paths):
    package = paths.app / "gauge_telemetry"
    package.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(paths.state, 0o700)
    (package / "__init__.py").touch()
    for name in PACKAGE:
        _copy(SOURCE / name, package / name)
    _copy(SOURCE / WRAPPER, paths.wrapper)


def install(paths: Paths, dry_run=False) -> dict:
    raw, settings, current = _load(paths.settings)
    previous = read_json(paths.manifest)
    if paths.manifest.exists() and not isinstance(previous, dict):
        raise InstallError(f"{paths.manifest} is damaged; inspect it before reinstalling")
    original = current
    if previous:
        if previous.get("settings_path") != str(paths.settings):
            raise InstallError("this state directory belongs to a different settings file")
        if current == previous.get("installed_command"):
            original = previous.get("original_command")
        elif current != previous.get("original_command"):
            raise Conflict("statusLine.command was changed after installation; "
                           "it was not overwritten")
    if original is not None and WRAPPER in original:
        raise Conflict("statusLine.command already runs a status-line wrapper; "
                       "uninstall that one first")

    command = paths.command(original)
    plan = {"settings": str(paths.settings), "previous_command": original,
            "installed_command": command, "app_dir": str(paths.app),
            "start_command": paths.start_command(), "dry_run": dry_run,
            "settings_changed": current != command,
            "wrapper_sha256": paths.wrapper_hash()}
    if dry_run:
        return plan

    paths.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    paths.copy_runtime()
    atomic_write_json(paths.manifest, {
        "settings_path": str(paths.settings), "installed_command": command,
        "original_command": original, "wrapper_sha256": plan["wrapper_sha256"]})
    if current != command:
        line = dict(settings.get("statusLine") or {"type": "command"}, command=command)
        try:
            _replace_settings(paths.settings, raw, dict(settings, statusLine=line))
        except BaseException:
            if previous:
                atomic_write_json(paths.manifest, previous)
            else:
                paths.manifest.unlink()
            raise
    return plan


def uninstall(paths: Paths, dry_run=False) -> dict:
    previous = read_json(paths.manifest)
    if not paths.manifest.exists():
        return {"installed": False, "settings_changed": False}
    if not isinstance(previous, dict) or previous.get("settings_path") != str(paths.settings):
        raise InstallError(f"{paths.manifest} does not describe {paths.settings}")
    raw, settings, current = _load(paths.settings)
    original = previous.get("original_command")
    change = current == previous.get("installed_command")
    if not change and current != original:
        raise Conflict("statusLine.command was changed after installation, so it was left "
                       f"alone. The command from before installation was: {original!r}")
    if change:
        updated = dict(settings)
        if original is not None:
            updated["statusLine"] = dict(settings["statusLine"], command=original)
        else:
            added = set(settings["statusLine"]) - {"type", "command"}
            if added:
                raise Conflict("statusLine gained options after installation "
                               f"({', '.join(sorted(added))}); remove it by hand")
            del updated["statusLine"]
    plan = {"installed": True, "settings_changed": change, "restored_command": original,
            "dry_run": dry_run}
    if not dry_run:
        if change:
            _replace_settings(paths.settings, raw, updated)
        # The app copy stays: a running session may still call the wrapper, which
        # keeps passing through to the previous command.
        paths.manifest.unlink()
    return plan


def main(argv=None) -> int:
    args = argparse.ArgumentParser(description="Install the gauge telemetry capture.")
    args.add_argument("action", choices=("install", "uninstall"))
    args.add_argument("--home", default="~", help="home whose .claude/settings.json is used")
    args.add_argument("--state-dir", help="private state and installed runtime")
    args.add_argument("--out-dir", help="served directory, used in the start command")
    args.add_argument("--python", help="interpreter for the status line and collector")
    args.add_argument("--dry-run", action="store_true", help="show the change, write nothing")
    options = args.parse_args(argv)
    paths = Paths(options.home, options.state_dir, options.out_dir, options.python)
    action = install if options.action == "install" else uninstall
    try:
        result = action(paths, options.dry_run)
    except Conflict as error:
        print(f"conflict: {error}", file=sys.stderr)
        return 3
    except (InstallError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
