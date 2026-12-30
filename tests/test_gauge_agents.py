"""Running-agent counts and the five-hour capture, from real files."""

import json
import os
import sqlite3

from scripts.gauge_cluster import sources, statusline_wrapper, usage


def test_controller_counts_builds_under_way_and_a_day_of_tokens(tmp_path):
    database = tmp_path / "controller.sqlite"
    db = sqlite3.connect(database)
    db.execute("create table tasks (state text)")
    db.executemany("insert into tasks values (?)", [(s,) for s in (
        "BUILDING", "REVIEWING", "ACCEPTED", "CANCELLED", "WAITING_DEPENDENCY", "BLOCKED")])
    db.execute("create table calls (usage_json text, finished_at text)")
    used = json.dumps({"input_tokens": 100, "cached_input_tokens": 90, "output_tokens": 5})
    db.executemany("insert into calls values (?, ?)",
                   [(used, "2033-05-18T03:00:00+00:00"), (used, "2033-05-10T03:00:00+00:00"),
                    ("not json", "2033-05-18T03:00:00+00:00")])
    db.commit()
    db.close()
    reading = sources.controller_reading(database, clock=lambda: 2_000_000_000)
    assert (reading["value"], reading["tokens"]) == (2, 105)  # cached input is already inside input
    assert sources.controller_reading(tmp_path / "none.sqlite")["value"] is None


def test_usage_reads_tokens_and_brainpower_once_per_message(tmp_path):
    def line(mid, model, effort, output, stamp="2033-05-18T03:33:00+00:00"):
        return json.dumps({"type": "assistant", "timestamp": stamp, "effort": effort, "message": {
            "id": mid, "model": model, "usage": {"input_tokens": 10, "output_tokens": output}}}) + "\n"

    log = tmp_path / "p" / "a.jsonl"
    log.parent.mkdir()
    log.write_text(line("1", "claude-sonnet-5-5", "medium", 100) * 2)
    os.utime(log, (2_000_000_000, 2_000_000_000))
    reader = usage.Usage(tmp_path, clock=lambda: 2_000_000_000)
    assert (reader.reading()["tokens"], reader.reading()["brain"]) == (110, 40)
    with log.open("a") as more:
        more.write(line("2", "claude-opus-5-5", "high", 100))
    os.utime(log, (2_000_000_000, 2_000_000_000))
    assert (reader.reading()["tokens"], reader.reading()["brain"]) == (220, (40 + 75) / 2)


def test_agents_counts_recent_sessions_and_subagents(tmp_path):
    for name, age in (("p/a.jsonl", 0), ("p/old.jsonl", 900), ("p/s/subagents/agent-1.jsonl", 0),
                      ("x-claude-mem-observer-sessions/b.jsonl", 0), ("p/a.pre-clear-1.jsonl", 0)):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        os.utime(path, (10000 - age, 10000 - age))
    assert sources.agents_reading(tmp_path, clock=lambda: 10000)["value"] == 2


def test_five_hour_reading_is_kept_and_does_not_fall_inside_a_window(tmp_path):
    spool = tmp_path / "subscription.json"

    def send(session, five):
        limits = {"seven_day": {"used_percentage": 10, "resets_at": 9000}}
        if five is not None:
            limits["five_hour"] = {"used_percentage": five, "resets_at": 5000}
        statusline_wrapper.capture(json.dumps({"session_id": session, "rate_limits": limits}), spool, now=1000)
        return json.loads(spool.read_text()).get("five_hour", {}).get("used_percent")

    assert send("a", None) is None
    assert send("b", 40) == 40
    assert send("c", 30) == 40
    assert send("d", None) == 40
