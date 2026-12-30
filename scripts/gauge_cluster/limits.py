"""Weekly limits for Claude's Fable model and for Codex (the Astra gauge).

Both come from the installed command-line tools, which ask their own service for the
account's usage. Neither call runs a model, so no tokens are used.
"""

from __future__ import annotations

import json
import os
import select
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REFRESH_SECONDS = 300
TIMEOUT = 60


def cached_weekly(config, *, fable=False) -> dict | None:
    """Keep the all-models allowance separate from any model-specific limits."""
    try:
        cache = json.loads(Path(config).read_bytes())["cachedUsageUtilization"]
        seen = cache["fetchedAtMs"] / 1000
        for limit in cache["utilization"]["limits"]:
            model = ((limit.get("scope") or {}).get("model") or {}).get("display_name")
            if (model == "Fable" if fable else limit.get("kind") == "weekly_all" and not limit.get("scope")):
                used = limit.get("percent_precise", limit.get("percent"))
                resets = datetime.fromisoformat(limit["resets_at"].replace("Z", "+00:00")).timestamp()
                return {"used_percent": used, "resets_at": resets, "observed_at": seen}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def fable_reading(config):
    return cached_weekly(config, fable=True)


def _environment(binary=None) -> dict:
    """Without API keys or a parent session, so each tool answers for the signed-in subscription."""
    env = {k: v for k, v in os.environ.items()
            if not k.startswith(("ANTHROPIC_", "CLAUDE", "OPENAI_", "_PYI_"))}
    if binary:
        env["PATH"] = f"{Path(binary).parent}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    return env


def refresh_claude(binary, cwd) -> None:
    """`/usage` is answered locally by Claude Code and rewrites its usage cache."""
    subprocess.run([str(binary), "-p", "/usage", "--no-session-persistence",
                    "--setting-sources", "", "--strict-mcp-config"],
                   cwd=cwd, env=_environment(binary), capture_output=True, timeout=TIMEOUT, check=True)


def codex_limits(binary, cwd, clock=time.time) -> dict | None:
    """Ask Codex's app server for the account's rate limit."""
    server = subprocess.Popen([str(binary), "app-server"], cwd=cwd, env=_environment(binary),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        for message in ({"id": 1, "method": "initialize",
                         "params": {"clientInfo": {"name": "gauge", "version": "1"}}},
                        {"method": "initialized"},
                        {"id": 2, "method": "account/rateLimits/read"}):
            server.stdin.write((json.dumps(message) + "\n").encode())
        server.stdin.flush()
        waiting, deadline = b"", time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            if not select.select([server.stdout], [], [], 1)[0]:
                continue
            chunk = os.read(server.stdout.fileno(), 65536)
            if not chunk:
                return None
            *lines, waiting = (waiting + chunk).split(b"\n")
            for line in lines:
                reply = json.loads(line)
                if reply.get("id") == 2:
                    window = reply["result"]["rateLimits"]["primary"]
                    return {"used_percent": window["usedPercent"], "resets_at": window["resetsAt"],
                            "observed_at": clock()}
        return None
    finally:
        server.kill()
        server.wait()


class Limits:
    """Both readings, asked for at most every ``REFRESH_SECONDS``."""

    def __init__(self, home, work_dir, clock=time.time, connections=None):
        home = Path(home)
        self.config = home / ".claude.json"
        self.claude, self.codex = home / ".local/bin/claude", home / ".local/bin/codex"
        if connections is not None:
            self.claude = Path(connections["claude"]) if connections.get("claude") else None
            self.codex = Path(connections["codex"]) if connections.get("codex") else None
        self.work_dir, self.clock = work_dir, clock
        self.asked = None
        self.astra = None

    def readings(self) -> dict:
        now = self.clock()
        if self.asked is None or now - self.asked >= REFRESH_SECONDS:
            self.asked = now
            try:
                if self.claude and self.claude.exists():
                    refresh_claude(self.claude, self.work_dir)
            except (OSError, subprocess.SubprocessError) as error:
                print(f"Claude usage refresh failed: {type(error).__name__}", file=sys.stderr)
            try:
                if self.codex and self.codex.exists():
                    self.astra = codex_limits(self.codex, self.work_dir, self.clock) or self.astra
            except (OSError, ValueError, KeyError, TypeError) as error:
                print(f"Codex usage refresh failed: {type(error).__name__}", file=sys.stderr)
        # An old reading keeps its own time, so the gauge goes stale by itself.
        return {"fable": fable_reading(self.config) if self.claude else None, "astra": self.astra,
                "weekly_cache": cached_weekly(self.config) if self.claude else None}
