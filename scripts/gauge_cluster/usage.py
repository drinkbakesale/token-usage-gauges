"""Tokens and model use of Claude Code sessions, read incrementally from their transcripts.

Local files only: nothing here calls a model or the network.
"""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

try:
    from .sources import NOT_IN_SESSION
except ImportError:  # run as a flat script folder
    from sources import NOT_IN_SESSION

WINDOW = 86400  # build tokens are compared over this long
BRAIN_WINDOW = 900
TIERS = {"haiku": 10, "sonnet": 40, "opus": 70, "fable": 90}
EFFORTS = {"low": -10, "medium": 0, "high": 5, "xhigh": 10, "max": 10}
COUNTERS = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")


def brain_score(model, effort):
    """0-100 for one reply: how capable the model is, nudged by its thinking effort. None if unknown."""
    base = next((score for name, score in TIERS.items() if name in str(model)), None)
    return None if base is None else max(0, min(100, base + EFFORTS.get(effort, 0)))


class Usage:
    def __init__(self, projects, clock=time.time):
        self.projects, self.clock = Path(projects), clock
        self.offsets: dict = {}
        self.messages: dict = {}  # id -> (when, tokens, output, score)

    def _take(self, line: bytes):
        if b'"usage"' not in line:
            return
        try:
            record = json.loads(line)
            if record["type"] != "assistant":
                return
            message = record["message"]
            when = datetime.fromisoformat(record["timestamp"].replace("Z", "+00:00")).timestamp()
            counts = [message["usage"].get(name) or 0 for name in COUNTERS]
            mid, tokens = str(message["id"]), sum(counts)
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        old = self.messages.get(mid)
        if old is None or tokens >= old[1]:
            self.messages[mid] = (when, tokens, counts[1], brain_score(message.get("model"), record.get("effort")))

    def reading(self) -> dict:
        now = self.clock()
        if not self.projects.is_dir():
            return {"tokens": None, "brain": None, "observed_at": None}
        for pattern in ("*/*.jsonl", "*/*/subagents/**/agent-*.jsonl"):
            for path in self.projects.glob(pattern):
                folder = path.relative_to(self.projects).parts[0]
                if ".pre-clear" in path.name or any(skip in folder for skip in NOT_IN_SESSION):
                    continue
                try:
                    stat = path.stat()
                    at = self.offsets.get(path, 0)
                    if now - stat.st_mtime > WINDOW or stat.st_size == at:
                        continue
                    with path.open("rb") as file:
                        at = at if stat.st_size > at else 0
                        file.seek(at)
                        for line in file:
                            if not line.endswith(b"\n"):
                                break  # still being written; read it next time
                            self._take(line)
                            at += len(line)
                        self.offsets[path] = at
                except OSError:
                    continue
        self.messages = {k: v for k, v in self.messages.items() if now - v[0] <= WINDOW}
        recent = [(v[2], v[3]) for v in self.messages.values() if now - v[0] <= BRAIN_WINDOW and v[3] is not None]
        weight = sum(output for output, _ in recent)
        return {"tokens": sum(v[1] for v in self.messages.values()),
                "brain": sum(output * score for output, score in recent) / weight if weight else 0,
                "observed_at": now}
