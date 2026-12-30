"""Periodic local collector: writes ``telemetry.json`` into a served directory.

It reads the status-line spool and the Claude session logs and runs ``top`` and
``ioreg``. It makes no model call; ``limits`` asks the installed ``claude`` and
``codex`` for the account's usage, which reaches their services. All arithmetic and every gauge
status come from ``telemetry.assemble_snapshot``.

    python3 -m scripts.gauge_cluster.collector --out-dir DIR [--once]
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import sources, telemetry
from .transcripts import TranscriptTail
from .limits import Limits
from .usage import Usage

DEFAULT_PERIOD = 60
MIN_PERIOD = 60
HISTORY_SECONDS = 8 * telemetry.DAY_SECONDS
MAX_SPOOL = 1024 * 1024
MAX_STATE = 64 * 1024 * 1024
SNAPSHOT_NAME = "telemetry.json"
CONTROLLER_DB = "~/.local/state/agent-build-controller/controller.sqlite"
DEFAULT_STATE_DIR = "~/.local/state/gauge-telemetry"


class AlreadyRunning(RuntimeError):
    pass


def atomic_write_json(path, data, mode=0o600):
    """Replace ``path`` in one step; on any failure the old file is untouched."""
    path = Path(path)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, separators=(",", ":"), allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def read_json(path, limit=MAX_STATE):
    """The parsed file, or None if it is absent, oversized or not JSON."""
    try:
        with open(path, "rb") as stream:
            data = stream.read(limit + 1)
        return json.loads(data) if len(data) <= limit else None
    except (OSError, ValueError, RecursionError):
        return None


def _number(value) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def _sample(raw, now):
    """A clean ``{observed_at, used_percent, resets_at}`` or None."""
    if not isinstance(raw, dict):
        return None
    clean = {key: raw.get(key) for key in ("observed_at", "used_percent", "resets_at")}
    if not all(_number(v) for v in clean.values()):
        return None
    if not (0 <= clean["used_percent"] <= 100 and clean["observed_at"] <= now):
        return None
    return clean


def add_sample(history, sample, now) -> list:
    """History with ``sample``: newest per minute and cycle, at most eight days."""
    kept = [s for s in (_sample(item, now) for item in history) if s
            and s["observed_at"] >= now - HISTORY_SECONDS]
    if sample and sample["observed_at"] >= now - HISTORY_SECONDS:
        last = kept[-1] if kept else None
        if last is None or sample["observed_at"] > last["observed_at"]:
            if (last and last["resets_at"] == sample["resets_at"]
                    and last["observed_at"] // 60 == sample["observed_at"] // 60):
                kept[-1] = sample
            else:
                kept.append(sample)
    return kept


class Collector:
    def __init__(self, state_dir, out_dir, projects_dir, config=None,
                 runner=sources.run_command, clock=time.time, controller_db=CONTROLLER_DB,
                 usage_limits=None, settings_path=None, monitor_claude=True, **limits):
        self.monitor_claude = monitor_claude
        self.controller_db = os.path.expanduser(controller_db)
        telemetry.effective_thresholds(config)  # reject bad bands before any work
        self.state_dir = Path(state_dir)
        self.out_dir = Path(out_dir)
        self.projects_dir = Path(projects_dir)
        self.config, self.runner, self.clock, self.limits = config, runner, clock, limits
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.state_dir, 0o700)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        if self.out_dir.resolve() in (self.state_dir.resolve(), *self.state_dir.resolve().parents):
            raise ValueError("the state directory must not be inside the served directory")
        lock = os.open(self.state_dir / "collector.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        os.fchmod(lock, 0o600)
        self._lock = os.fdopen(lock, "w")
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._lock.close()
            raise AlreadyRunning(f"another collector is using {self.state_dir}") from None
        self.history = read_json(self.state_dir / "history.json") if monitor_claude else []
        if not isinstance(self.history, list):
            self.history = []
        self.usage = Usage(self.projects_dir, clock)
        self.usage_limits, self.settings_path = usage_limits, settings_path
        self.tail = TranscriptTail(self.projects_dir,
                                   read_json(self.state_dir / "transcripts.json"), **limits) if monitor_claude else None

    def close(self):
        self._lock.close()

    def _tokens(self):
        try:
            return self.tail.tick(self.clock())
        except Exception as error:  # one broken source must not hide the others
            print(f"token scan failed: {type(error).__name__}", file=sys.stderr)
            self.tail = TranscriptTail(self.projects_dir, None, **self.limits)
            return {"value": None, "observed_at": None, "quality": "unavailable",
                    "reason": "session logs could not be processed"}

    def _save(self, name, data):
        try:
            atomic_write_json(self.state_dir / name, data)
        except (OSError, ValueError) as error:
            print(f"could not save {name}: {type(error).__name__}", file=sys.stderr)

    def tick(self) -> dict:
        """Collect once and publish; raises OSError if the snapshot cannot be written."""
        if not self.monitor_claude:
            snapshot = telemetry.assemble_snapshot(self.usage_limits.readings(), [], self.config, self.clock())
            atomic_write_json(self.out_dir / SNAPSHOT_NAME, snapshot, 0o644)
            return snapshot
        readings = {"tokens": self._tokens(),
                    "cpu": sources.cpu_reading(self.runner, self.clock),
                    "gpu": sources.gpu_reading(self.runner, self.clock),
                    "controller": sources.controller_reading(self.controller_db, self.clock),
                    "agents": sources.agents_reading(self.projects_dir, self.clock),
                    "usage": self.usage.reading()}
        if self.usage_limits:
            readings.update(self.usage_limits.readings())
        now = self.clock()
        spool = read_json(self.state_dir / "subscription.json", MAX_SPOOL)
        if isinstance(spool, dict):
            readings["session"] = spool.get("five_hour")
        sample = _sample(spool, now)
        # A signed-in account can have a fresh all-models reading before the first status redraw.
        cached = _sample(readings.get("weekly_cache"), now)
        if cached and cached["resets_at"] > now and now - cached["observed_at"] <= 900:
            if not sample or sample["observed_at"] < cached["observed_at"]:
                sample = cached
        self.history = add_sample(self.history, sample, now)
        self._save("history.json", self.history)
        self._save("transcripts.json", self.tail.state)
        diagnostics = dict(self.tail.stats, history_samples=len(self.history))
        snapshot = telemetry.assemble_snapshot(readings, self.history, self.config, now,
                                               diagnostics)
        if self.settings_path:
            from .mode import current  # mode imports this module
            snapshot["mode"] = current(self.settings_path, self.state_dir)
        atomic_write_json(self.out_dir / SNAPSHOT_NAME, snapshot, 0o644)
        return snapshot


def run(collector, period, stop) -> None:
    """Tick until ``stop`` is set. One thread, so ticks cannot overlap."""
    period = max(period, MIN_PERIOD)
    while not stop.is_set():
        started = time.monotonic()
        try:
            collector.tick()
        except Exception as error:  # keep running; the old snapshot keeps its times
            print(f"collection failed: {type(error).__name__}", file=sys.stderr)
        stop.wait(max(0.0, period - (time.monotonic() - started)))


def parser() -> argparse.ArgumentParser:
    args = argparse.ArgumentParser(description="Collect local gauge telemetry.")
    args.add_argument("--out-dir", required=True, help="served directory for telemetry.json")
    args.add_argument("--state-dir", default=DEFAULT_STATE_DIR, help="private state directory")
    args.add_argument("--claude-home", default="~/.claude")
    args.add_argument("--config", help='JSON file: {"thresholds": {"cpu": {"yellow": 50}}}')
    args.add_argument("--period", type=float, default=DEFAULT_PERIOD,
                      help=f"seconds between collections (minimum {MIN_PERIOD})")
    args.add_argument("--once", action="store_true", help="collect once and exit")
    return args


def main(argv=None, *, connections=None) -> int:
    args = parser().parse_args(argv)
    if not (math.isfinite(args.period) and args.period >= MIN_PERIOD):
        print(f"--period must be at least {MIN_PERIOD} seconds", file=sys.stderr)
        return 2
    config = None
    if args.config:
        config = read_json(Path(args.config).expanduser(), MAX_SPOOL)
        if config is None:
            print("--config is missing or not valid JSON", file=sys.stderr)
            return 2
    try:
        state_dir = Path(args.state_dir).expanduser()
        claude_home = Path(args.claude_home).expanduser()
        collector = Collector(state_dir, Path(args.out_dir).expanduser(), claude_home / "projects", config,
                              usage_limits=Limits(claude_home.parent, state_dir, connections=connections),
                              monitor_claude=connections is None or "claude" in connections,
                              settings_path=claude_home / "settings.json")
    except (ValueError, AlreadyRunning, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    try:
        if args.once:
            collector.tick()
            return 0
        stop = threading.Event()
        for number in (signal.SIGINT, signal.SIGTERM):
            signal.signal(number, lambda *_: stop.set())
        run(collector, args.period, stop)
        return 0
    except OSError as error:
        print(f"could not write the snapshot: {error.strerror}", file=sys.stderr)
        return 1
    finally:
        collector.close()


if __name__ == "__main__":
    sys.exit(main())
