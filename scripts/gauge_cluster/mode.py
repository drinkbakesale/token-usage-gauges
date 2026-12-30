"""The dashboard's ECO and BOOST switches: the model new Claude Code sessions start with.

    python3 -m gauge_telemetry.mode eco|boost --state-dir DIR --claude-home DIR --out-dir DIR

Flipping a switch that is already on turns it off and puts your own settings back.
Running sessions are not touched.
"""

from __future__ import annotations

import argparse
import fcntl
import sys
from pathlib import Path

from .collector import SNAPSHOT_NAME, atomic_write_json, read_json
from .install import InstallError, _load, _replace_settings

MODES = {"eco": {"model": "sonnet", "effortLevel": "low"},
         "boost": {"model": "opus", "effortLevel": "high"}}
SAVED = "mode.json"


def current(settings_path, state_dir) -> str | None:
    """The switch that is on, only while the settings still say what it set."""
    saved = read_json(Path(state_dir) / SAVED)
    name = saved.get("mode") if isinstance(saved, dict) else None
    if name not in MODES:
        return None
    try:
        settings = _load(Path(settings_path))[1]
    except InstallError:
        return None
    return name if all(settings.get(k) == v for k, v in MODES[name].items()) else None


def toggle(name: str, settings_path, state_dir) -> str | None:
    """Flip one switch; returns the switch now on."""
    settings_path, state_dir = Path(settings_path).resolve(), Path(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(state_dir / "mode.lock", "w") as lock:  # two quick clicks take turns
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _flip(name, settings_path, state_dir)


def _flip(name, settings_path, state_dir) -> str | None:
    target = None if current(settings_path, state_dir) == name else name
    raw, settings, _ = _load(settings_path)
    saved = read_json(state_dir / SAVED)
    saved = saved if isinstance(saved, dict) else {}
    # "set" lists the values a switch may have left in the file, "before" what they replaced.
    ours, before = saved.get("set") or {}, saved.get("before") or {}
    original = {}
    for key in MODES[name]:
        if settings.get(key) in ours.get(key, []):
            if key in before:
                original[key] = before[key]
        elif key in settings:  # the user's own, or changed by hand since
            original[key] = settings[key]
    wanted = MODES[target] if target else original
    for key in MODES[name]:
        if key in wanted:
            settings[key] = wanted[key]
        else:
            settings.pop(key, None)
    written = {key: [value] for key, value in MODES[target].items()} if target else {}
    either = {key: ours.get(key, []) + written.get(key, []) for key in MODES[name]}
    # Until the settings are written the record covers both outcomes, so a failure loses nothing.
    atomic_write_json(state_dir / SAVED, {"mode": target or saved.get("mode"), "before": original, "set": either})
    _replace_settings(settings_path, raw, settings)
    atomic_write_json(state_dir / SAVED, {"mode": target, "before": original, "set": written})
    return target


def main(argv=None) -> int:
    args = argparse.ArgumentParser(description="Flip the ECO or BOOST switch.")
    args.add_argument("name", choices=sorted(MODES))
    args.add_argument("--state-dir", required=True)
    args.add_argument("--claude-home", default="~/.claude")
    args.add_argument("--out-dir", required=True)
    options = args.parse_args(argv)
    try:
        on = toggle(options.name, Path(options.claude_home).expanduser() / "settings.json",
                    Path(options.state_dir).expanduser())
    except (InstallError, OSError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    # Show it now instead of at the next collection.
    published = Path(options.out_dir).expanduser() / SNAPSHOT_NAME
    snapshot = read_json(published)
    if isinstance(snapshot, dict):
        atomic_write_json(published, dict(snapshot, mode=on), 0o644)
    print(on or "off")
    return 0


if __name__ == "__main__":
    sys.exit(main())
