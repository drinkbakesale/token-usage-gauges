"""Incremental, bounded reading of Claude session logs for the tokens/hour gauge.

Kept between ticks and restarts: per file identity and offsets, and per message
a hashed id, its first/last timestamps and four counters. Never message text; an
unfinished last line is re-read from the file, not stored.

Per tick at most ``max_entries`` names are listed, at most ``max_entries`` files
and directories are stat'ed and at most ``max_bytes`` of log bodies are read.
Recently active files are checked first; the tree is walked by a sweep that
resumes, also part way through a directory (``dirscan``), where it stopped.

A large tree cannot be walked in one tick, so an earlier walk says nothing about
a session resumed since. The macOS change journal (``fsevents``) names those
files. The count is complete only when the journal has covered everything since
a full walk began, or, without a journal, when this tick walked the whole tree.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat

from . import dirscan, fsevents, telemetry

MAX_ENTRIES = 2000
MAX_BYTES = 16 * 1024 * 1024
MAX_LINE = 1024 * 1024
WINDOW = telemetry.TOKEN_WINDOW_SECONDS
HOT_SECONDS = 2 * WINDOW        # files checked every tick
DEDUP_SECONDS = 2 * WINDOW      # message ids kept after they were last seen
STATE_VERSION = 3
AUTO_JOURNAL = object()

# files[rel] = [inode, bytes examined, start of next line, mtime_ns, skipping, sweep number]
INO, SEEN, OFFSET, MTIME, SKIP, SWEEP = range(6)


def _fresh_state() -> dict:
    # "queue"/"walk" are the sweep's paths to examine and directories to list;
    # "changed"/"relist" the same for what the journal named.
    return {"version": STATE_VERSION, "files": {}, "messages": {},
            "queue": {}, "walk": {}, "sweep": 0, "sweep_done": None,
            "cursors": [], "changed": {}, "relist": {}}


def _wanted(name: str) -> bool:
    """Session logs, and names that can be directories (session ids, "subagents")."""
    return name.endswith(".jsonl") or "." not in name


class TranscriptTail:
    def __init__(self, root, state=None, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES,
                 max_line=MAX_LINE, journal=AUTO_JOURNAL):
        self.root = os.fspath(root)
        self.journal = fsevents.open_journal(self.root) if journal is AUTO_JOURNAL else journal
        usable = isinstance(state, dict) and state.get("version") == STATE_VERSION
        self.state = state if usable else _fresh_state()
        self.max_entries = min(max_entries, MAX_ENTRIES)
        self.max_bytes = min(max_bytes, MAX_BYTES)
        self.max_line = min(max_line, MAX_LINE, self.max_bytes - 1)
        self.stats = {}

    # -- discovery ---------------------------------------------------------

    def _path(self, rel):
        return os.path.join(self.root, rel) if rel else self.root

    def _examine(self, rel, now):
        """lstat one entry and record it; returns "dir", "file" or None."""
        self.stats["entries_examined"] += 1
        files = self.state["files"]
        try:
            info = os.lstat(self._path(rel))
        except FileNotFoundError:
            files.pop(rel, None)
            return None
        except OSError:
            self.stats["read_errors"] += 1
            return None
        if stat.S_ISDIR(info.st_mode):
            return "dir"
        if not (stat.S_ISREG(info.st_mode) and rel.endswith(".jsonl")):
            return None
        known = files.get(rel)
        if known is None:
            # A file untouched for a whole window holds nothing inside it.
            start = info.st_size if info.st_mtime < now - WINDOW else 0
            files[rel] = [info.st_ino, start, start, info.st_mtime_ns, False, 0]
        elif known[INO] != info.st_ino or info.st_size < known[SEEN] or (
                info.st_size == known[SEEN] and info.st_mtime_ns != known[MTIME]
                and info.st_mtime >= now - WINDOW):
            files[rel] = [info.st_ino, 0, 0, info.st_mtime_ns, False, 0]  # replaced or rewritten
        else:
            known[MTIME] = info.st_mtime_ns
        files[rel][SWEEP] = self.state["sweep"]
        self.sizes[rel] = info.st_size
        return "file"

    # -- changes -----------------------------------------------------------

    def _restart_walk(self):
        """Earlier walks no longer count; the next one starts from the root."""
        self.state["queue"] = {}
        self.state["walk"] = {}
        self.state["sweep_done"] = None

    def _read_journal(self) -> bool:
        """Queue what changed since the last tick; False without a usable journal."""
        cursor = self.journal.cursor() if self.journal else None
        if cursor is None:
            self.state["cursors"] = []
            return False
        cursors = self.state["cursors"]
        changed, lost = self.journal.read(cursors[0]) if cursors else ({}, True)
        if lost:
            self._restart_walk()
            cursors = []
        for rel, is_dir in changed.items():
            name = os.path.basename(rel)
            if ("." not in name) if is_dir else name.endswith(".jsonl"):
                self.state["changed"][rel] = 1
        # Replaying from the older of two cursors repeats one interval, in case
        # the journal had not yet recorded the newest events last time.
        self.state["cursors"] = (cursors + [cursor])[-2:]
        return True

    def _list_more(self, rel, listing, budget):
        """The next names of one directory, None at its end; see ``dirscan``."""
        opened = self.listings.get(rel)
        if opened is None:
            opened = self.listings[rel] = dirscan.OpenListing(self._path(rel), listing)
        used, names = opened.more(budget)
        self.stats["entries_listed"] += used
        return names

    def _drain(self, queue, listings, now, limit):
        """Examine queued paths and list directories until ``limit`` is reached."""
        while True:
            if queue:
                if self.stats["entries_examined"] >= limit:
                    return
                rel = next(iter(queue))
                del queue[rel]
                errors = self.stats["read_errors"]
                if self._examine(rel, now) == "dir":
                    listings.setdefault(rel, dirscan.new_listing())
                if self.stats["read_errors"] > errors:
                    self.retry.append(rel)
            elif listings:
                rel = next(iter(listings))
                try:
                    names = self._list_more(rel, listings[rel],
                                            limit - self.stats["entries_listed"])
                except FileNotFoundError:
                    del listings[rel]
                    continue
                except OSError:
                    self.stats["read_errors"] += 1
                    del listings[rel]
                    self.retry.append(rel)  # not covered until it can be listed
                    continue
                if names is None:
                    del listings[rel]
                elif not names:
                    return
                else:
                    queue.update(dict.fromkeys(
                        (os.path.join(rel, n) for n in names if _wanted(n)), 1))
            else:
                return

    def _check_hot(self, now, limit):
        """Recently active files, whether or not anything reported them."""
        files = self.state["files"]
        cutoff = (now - HOT_SECONDS) * 1e9
        hot = sorted((r for r, f in files.items() if f[MTIME] >= cutoff),
                     key=lambda r: -files[r][MTIME])
        for rel in hot:
            if rel in self.sizes:
                continue  # already examined as a journal change
            if self.stats["entries_examined"] >= limit:
                self.stats["hot_skipped"] += 1
                continue
            self._examine(rel, now)

    def _sweep(self, now) -> bool:
        """Advance the walk; True if it covered the whole tree within this tick."""
        queue, walk = self.state["queue"], self.state["walk"]
        began = not (queue or walk)
        if began:
            queue[""] = 1
            self.state["sweep"] += 1
        self._drain(queue, walk, now, self.max_entries)
        done = not (queue or walk)
        if done:
            self.state["sweep_done"] = now
            # Files this walk did not meet have been deleted or renamed away.
            files = self.state["files"]
            for rel in [r for r, f in files.items() if f[SWEEP] < self.state["sweep"]]:
                del files[rel]
        return began and done

    # -- reading -----------------------------------------------------------

    def _read(self, rel, size, budget) -> int:
        """Read the unread tail of one file; returns the bytes consumed."""
        entry = self.state["files"][rel]
        with open(self._path(rel), "rb") as handle:
            start = entry[OFFSET]
            if start and not entry[SKIP]:
                handle.seek(start - 1)
                if handle.read(1) != b"\n":
                    start = 0  # rewritten underneath us
            handle.seek(start)
            chunk = handle.read(min(budget, max(size - start, 0)))
        position = 0
        while True:
            end = chunk.find(b"\n", position)
            if end < 0:
                break
            if entry[SKIP]:
                entry[SKIP] = False
            elif end - position > self.max_line:
                self.stats["oversize_lines"] += 1
            else:
                self._record(chunk[position:end])
            position = end + 1
        rest = len(chunk) - position
        if entry[SKIP] or rest > self.max_line:
            if not entry[SKIP]:
                self.stats["oversize_lines"] += 1
            entry[SKIP] = True
            position, rest = len(chunk), 0
        entry[OFFSET] = start + position
        reached = start + len(chunk)
        # A line cut short by the byte budget stays unread until the next tick.
        entry[SEEN] = reached if reached >= size or not rest else entry[OFFSET]
        return len(chunk)

    def _record(self, line):
        if b'"usage"' not in line:
            return
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            self.stats["malformed_lines"] += 1
            return
        found = telemetry._usage(record)
        if found is None:
            return
        mid, when, counts = found
        key = hashlib.sha256(mid.encode("utf-8", "replace")).hexdigest()[:24]
        messages = self.state["messages"]
        old = messages.get(key)
        if old is None:
            messages[key] = [when, when, *counts]
        else:
            messages[key] = [min(old[0], when), max(old[1], when),
                             *(max(a, b) for a, b in zip(old[2:], counts))]

    # -- one tick ----------------------------------------------------------

    def tick(self, now) -> dict:
        """One bounded pass; returns the reading for the tokens gauge."""
        self.stats = dict.fromkeys(("entries_listed", "entries_examined", "bytes_read", "read_errors",
                                    "oversize_lines", "malformed_lines", "hot_skipped",
                                    "files_behind"), 0)
        self.sizes = {}
        if not os.path.isdir(self.root):
            return {"value": None, "observed_at": None, "quality": "unavailable",
                    "reason": "Claude session log directory was not found"}
        journalled = self._read_journal()
        self.listings, self.retry = {}, []
        try:
            # A quarter of the entries is reserved so the sweep always advances.
            share = self.max_entries * 3 // 4
            self._drain(self.state["changed"], self.state["relist"], now, share)
            self._check_hot(now, share)
            walked = self._sweep(now)
        finally:
            for opened in self.listings.values():
                opened.close()
        self.state["changed"].update(dict.fromkeys(self.retry, 1))

        files = self.state["files"]
        behind = [r for r, size in self.sizes.items() if r in files and size > files[r][SEEN]]
        behind.sort(key=lambda r: self.sizes[r] - files[r][SEEN])
        budget = self.max_bytes
        for rel in behind:
            if budget <= 0:
                break
            try:
                used = self._read(rel, self.sizes[rel], budget)
            except OSError:
                self.stats["read_errors"] += 1
                continue
            budget -= used
            self.stats["bytes_read"] += used

        # Unread recent files, including ones this tick had no room to stat.
        cutoff = (now - WINDOW) * 1e9
        self.stats["files_behind"] = sum(
            1 for r in behind if r in files and files[r][MTIME] >= cutoff
            and files[r][SEEN] < self.sizes[r])

        messages = self.state["messages"]
        for key in [k for k, m in messages.items() if m[1] < now - DEDUP_SECONDS]:
            del messages[key]
        self.stats["files_tracked"] = len(files)
        self.stats["sweep_pending"] = len(self.state["queue"]) + len(self.state["walk"])
        self.stats["changes_pending"] = len(self.state["changed"]) + len(self.state["relist"])

        if self.state["sweep_done"] is None:
            reason = "still discovering session logs for the first time"
        elif self.stats["read_errors"]:
            reason = "some session logs could not be read"
        elif (self.stats["files_behind"] or self.stats["hot_skipped"]
              or self.stats["changes_pending"]):
            reason = "still catching up on recent session logs"
        elif not (journalled or walked):
            reason = "no system change journal, and too many session logs to check at once"
        else:
            total = telemetry.tokens_per_hour(self._records(), now)
            return {"value": total, "observed_at": now, "quality": "ok", "reason": None}
        return {"value": None, "observed_at": now, "quality": "partial", "reason": reason}

    def _records(self):
        for key, (first, _last, *counts) in self.state["messages"].items():
            yield {"type": "assistant", "timestamp": first,
                   "message": {"id": key, "usage": dict(zip(telemetry.TOKEN_COUNTERS, counts))}}
