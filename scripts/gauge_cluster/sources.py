"""CPU, GPU and running-agent adapters for this Mac: local reads only, no network.

Each returns a reading for ``telemetry.assemble_snapshot``. A counter that
cannot be read is "unavailable" with a reason, never zero.
"""

from __future__ import annotations

import math
import json
import os
import plistlib
import re
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

COMMAND_TIMEOUT = 5
# The first of top's samples covers no interval of its own, so take two and use
# the second.
CPU_COMMAND = ["/usr/bin/top", "-l", "2", "-s", "1", "-n", "0"]
GPU_COMMAND = ["/usr/sbin/ioreg", "-r", "-c", "IOAccelerator", "-a"]
CPU_LINE = re.compile(r"CPU usage:\s*([\d.]+)% user,\s*([\d.]+)% sys,\s*([\d.]+)% idle")


def run_command(argv) -> bytes:
    """stdout of one bounded run. No shell, no retry."""
    done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=COMMAND_TIMEOUT, env=dict(os.environ, LC_ALL="C"))
    if done.returncode != 0:
        denied = b"denied" in done.stderr.lower() or b"not permitted" in done.stderr.lower()
        raise PermissionError() if denied else OSError(f"exit status {done.returncode}")
    return done.stdout


def parse_cpu(output: bytes) -> float:
    """Busy percent (user + system) of the whole machine, from the last sample."""
    found = CPU_LINE.findall(output.decode("utf-8", "replace"))
    if not found:
        raise ValueError("no CPU usage line")
    user, system, idle = (float(part) for part in found[-1])
    busy = round(user + system, 2)
    if not (0 <= busy <= 100.5 and 0 <= idle <= 100):
        raise ValueError("CPU counters out of range")
    return min(busy, 100.0)


def parse_gpu(output: bytes) -> float:
    """"Device Utilization %" of the busiest IOAccelerator device."""
    pending = plistlib.loads(output)
    pending = list(pending) if isinstance(pending, list) else [pending]
    values = []
    while pending:
        node = pending.pop()
        if not isinstance(node, dict):
            continue
        children = node.get("IORegistryEntryChildren")
        if isinstance(children, list):
            pending.extend(children)
        stats = node.get("PerformanceStatistics")
        value = stats.get("Device Utilization %") if isinstance(stats, dict) else None
        if (not isinstance(value, bool) and isinstance(value, (int, float))
                and math.isfinite(value) and 0 <= value <= 100):
            values.append(value)
    if not values:
        raise ValueError("no device utilization counter")
    return max(values)


def _read(name, argv, parse, runner, clock) -> dict:
    try:
        value = parse(runner(argv))
    except subprocess.TimeoutExpired:
        reason = f"{name} command timed out"
    except PermissionError:
        reason = f"permission to read {name} usage was denied"
    except FileNotFoundError:
        reason = f"{name} command is not available"
    except Exception:  # anything unparseable is unknown, and only for this gauge
        reason = f"{name} counter is missing or unreadable"
    else:
        return {"value": value, "observed_at": clock(), "quality": "ok", "reason": None}
    return {"value": None, "observed_at": None, "quality": "unavailable", "reason": reason}


def cpu_reading(runner=run_command, clock=time.time) -> dict:
    return _read("CPU", CPU_COMMAND, parse_cpu, runner, clock)


def gpu_reading(runner=run_command, clock=time.time) -> dict:
    return _read("GPU", GPU_COMMAND, parse_gpu, runner, clock)


ACTIVE_SECONDS = 180  # a working agent writes its transcript at least this often
# Background observers, controller workers (counted on their own gauge) and temp-folder calls.
NOT_IN_SESSION = ("claude-mem-observer", "state-agent-build-controller", "-private-var-folders")


def _alive(pid) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def controller_reading(database, clock=time.time) -> dict:
    """Builds under way, and the tokens the controller's model calls used in the last 24 hours."""
    now = clock()
    since = datetime.fromtimestamp(now - 86400, timezone.utc).isoformat()
    try:
        db = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
        try:
            builds = db.execute(
                "select count(*) from tasks where state not in ('ACCEPTED', 'CANCELLED', 'FAILED')"
                " and state not like 'WAITING%' and state not like 'BLOCKED%' and state not like 'PAUSED%'"
            ).fetchone()[0]
            used = db.execute("select usage_json from calls where finished_at >= ?", (since,)).fetchall()
        finally:
            db.close()
    except sqlite3.Error:
        return {"value": None, "observed_at": None, "reason": "build controller database is unreadable"}
    tokens = 0
    for (text,) in used:
        try:
            tokens += sum(int(json.loads(text).get(key) or 0) for key in USAGE_KEYS)
        except (TypeError, ValueError, AttributeError):
            continue
    return {"value": builds, "tokens": tokens, "observed_at": now, "reason": None}


def agents_reading(projects, clock=time.time) -> dict:
    """Claude Code sessions and subagents whose transcript changed recently."""
    projects, now = Path(projects), clock()
    if not projects.is_dir():
        return {"value": None, "observed_at": None, "reason": "no Claude Code transcripts folder"}
    count = 0
    for pattern in ("*/*.jsonl", "*/*/subagents/**/agent-*.jsonl"):
        for path in projects.glob(pattern):
            folder = path.relative_to(projects).parts[0]
            if ".pre-clear" in path.name or any(skip in folder for skip in NOT_IN_SESSION):
                continue
            try:
                count += now - path.stat().st_mtime <= ACTIVE_SECONDS
            except OSError:
                continue
    return {"value": int(count), "observed_at": now, "reason": None}
