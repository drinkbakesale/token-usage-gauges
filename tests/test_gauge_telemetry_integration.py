"""Local telemetry runtime: wrapper, adapters, log tail, collector and installer.

Everything is written under ``tmp_path``. The only real machine reads are one
``top`` and one ``ioreg`` in the smoke test, and a read-only copy of the cached
gauge export for the offline packaging check.
"""

import json
import math
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.gauge_cluster import (collector, dirscan, install, sources, telemetry,
                                   transcripts)
from scripts.gauge_cluster import statusline_wrapper
from tests.fixtures.gauge_telemetry.generate import pinned_tz

REPO = Path(__file__).resolve().parents[1]
WRAPPER = REPO / "scripts/gauge_cluster/statusline_wrapper.py"
NOW = 2_000_000_000.0
RESET = NOW + 3 * 86400

TOP = (b"Processes: 700 total\nCPU usage: 32.65% user, 26.84% sys, 40.49% idle \n"
       b"PhysMem: 31G used\n")


def ioreg(*utilizations):
    return plistlib.dumps([{"PerformanceStatistics": dict(
        {"Renderer Utilization %": 91, "Tiler Utilization %": 88,
         "In use system memory": 1274363904},
        **({} if value is None else {"Device Utilization %": value}))}
        for value in utilizations])


def fake_runner(top=TOP, gpu=None):
    gpu = ioreg(3) if gpu is None else gpu

    def run(argv):
        output = top if argv[0].endswith("top") else gpu
        if isinstance(output, BaseException):
            raise output
        return output
    return run


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


def make(tmp_path, clock=None, runner=None, config=None, **limits):
    projects = tmp_path / "claude/projects"
    projects.mkdir(parents=True, exist_ok=True)
    return collector.Collector(tmp_path / "state", tmp_path / "served", projects, config,
                               runner or fake_runner(), clock or Clock(), **limits)


def iso(when):
    return datetime.fromtimestamp(when, timezone.utc).isoformat().replace("+00:00", "Z")


def record(mid, when, inp=0, out=0, create=0, read=0, **extra):
    usage = {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": create,
             "cache_read_input_tokens": read,
             "cache_creation": {"ephemeral_1h_input_tokens": create},
             "iterations": [{"input_tokens": inp, "output_tokens": out}]}
    return json.dumps(dict({"type": "assistant", "timestamp": iso(when),
                            "message": {"id": mid, "usage": usage,
                                        "content": "SECRET-PROMPT-TEXT"}}, **extra)) + "\n"


@pytest.fixture(autouse=True)
def local_time():
    with pinned_tz():  # working hours are local: NOW is 12:33, the day opened 20000 s ago
        yield


def scan(worker):
    """One tick, returning the snapshot's gauges and the transcript scanner's own reading."""
    seen, original = [], worker._tokens

    def spy():
        seen.append(original())
        return seen[-1]

    worker._tokens = spy
    gauges = worker.tick()["gauges"]
    worker._tokens = original
    return gauges, seen[0]


def write(path, text, when=NOW, mode="w"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, mode) as handle:
        handle.write(text)
    os.utime(path, (when, when))


def payload(used, resets, session="session-1"):
    return json.dumps({"session_id": session, "cwd": "/private/place",
                       "context_window": {"used_percentage": 71},
                       "cost": {"total_cost_usd": 12.5},
                       "rate_limits": {"five_hour": {"used_percentage": 64, "resets_at": resets},
                                       "seven_day": {"used_percentage": used,
                                                     "resets_at": resets}}}).encode()


def run_wrapper(spool, original, data, env=None, mark=""):
    return subprocess.run([sys.executable, "-I", str(WRAPPER), str(spool), mark, original],
                          input=data, capture_output=True, env=env, timeout=30)


def test_subscription_capture_and_hardware_adapters(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    spool = state / "subscription.json"
    clock = Clock(__import__("time").time())
    resets = int(clock.now + 2 * 86400)
    assert run_wrapper(spool, "", payload(41.5, resets)).returncode == 0
    stored = json.loads(spool.read_text())
    assert (stored["used_percent"], stored["resets_at"]) == (41.5, resets)
    assert "private" not in spool.read_text() and "session-1" not in spool.read_text()

    clock.now = stored["observed_at"] + 1
    worker = make(tmp_path, clock)
    gauges = worker.tick()["gauges"]
    assert gauges["weekly"]["value"] == 41.5
    assert gauges["weekly"]["observed_at"] == stored["observed_at"]
    assert gauges["cpu"]["value"] == 59.49
    assert gauges["gpu"]["value"] == 3
    worker.close()

    # Other windows and figures never stand in for seven_day; bad values are ignored.
    before = spool.read_bytes()
    other = {"rate_limits": {"five_hour": {"used_percentage": 99, "resets_at": resets}},
             "context_window": {"used_percentage": 99}, "cost": {"total_cost_usd": 99}}
    bad = [json.dumps(other).encode(), b"not json", b"", b"[1]", payload(True, resets),
           payload(101, resets), payload(-1, resets), payload(float("nan"), resets),
           payload(50, 5), payload(50, True), b" " * (1024 * 1024 + 1) + payload(50, resets)]
    for data in bad:
        assert run_wrapper(spool, "", data).returncode == 0
        assert spool.read_bytes() == before

    assert sources.gpu_reading(fake_runner(gpu=ioreg(3, 72)))["value"] == 72
    assert sources.cpu_reading(fake_runner(TOP + b"CPU usage: 1% user, 2% sys, 97% idle\n"))[
        "value"] == 3
    for runner in (fake_runner(top=b"nothing here", gpu=ioreg(None)),
                   fake_runner(top=b"CPU usage: 90% user, 90% sys, 0% idle", gpu=ioreg(400)),
                   fake_runner(top=b"", gpu=b"<not a plist"),
                   fake_runner(top=FileNotFoundError(), gpu=plistlib.dumps([]))):
        for reading in (sources.cpu_reading(runner), sources.gpu_reading(runner)):
            assert reading["quality"] == "unavailable" and reading["value"] is None
            assert reading["reason"]


def test_tokens_incremental_restart_rotation(tmp_path):
    root = tmp_path / "projects"
    main = root / "-proj/s1.jsonl"
    sub = root / "-proj/s1/subagents/agent-a.jsonl"
    write(main, record("m1", NOW - 100, 1, 2, 3, 4)
          + record("m1", NOW - 99, 1, 9, 3, 4)                 # streamed, cumulative
          + record("old", NOW - 3600, 1000)                    # exactly an hour old: out
          + record("edge", NOW - 3599, 5)
          + record("future", NOW + 60, 1000)
          + record("neg", NOW - 50, -1)
          + '{"type":"user","message":{"id":"u","usage":{"input_tokens":999}}}\n'
          + '{"broken "usage"\n')
    write(sub, record("m2", NOW - 20, out=10))
    expected = (1 + 9 + 3 + 4) + 5 + 10

    def scan(state, now=NOW):
        tail = transcripts.TranscriptTail(root, state)
        reading = tail.tick(now)
        return reading, json.loads(json.dumps(tail.state)), tail.stats

    reading, state, _ = scan(None)
    assert (reading["quality"], reading["value"]) == ("ok", expected)
    assert "SECRET" not in json.dumps(state) and '"m1"' not in json.dumps(state)

    # A half-written last line waits, then counts once.
    line = record("m3", NOW - 10, 100)
    write(main, line[:40], mode="a")
    reading, state, _ = scan(state)
    assert reading["value"] == expected
    write(main, line[40:] + record("m1", NOW - 5, 1, 9, 3, 4), mode="a")
    expected += 100
    reading, state, stats = scan(state)
    assert reading["value"] == expected and stats["bytes_read"] > 0

    # Copies, rename, and truncation add nothing that was already counted.
    write(root / "-other/copy.jsonl", main.read_text())
    os.rename(sub, sub.with_name("agent-renamed.jsonl"))
    for _ in range(2):
        reading, state, _ = scan(state)
    assert reading["value"] == expected
    write(main, record("m4", NOW - 1, 7))
    expected += 7
    reading, state, _ = scan(state)
    assert reading["value"] == expected
    os.unlink(main)
    write(main, record("m4", NOW - 1, 7) + record("m5", NOW - 1, 2))  # rotated in
    expected += 2
    reading, state, _ = scan(state)
    assert reading["value"] == expected
    assert scan(None)[0]["value"] <= expected
    assert set(state["files"]) == {str(p.relative_to(root)) for p in root.rglob("*.jsonl")}

    # An unreadable recent file is never a complete count.
    locked = root / "-proj/locked.jsonl"
    write(locked, record("m6", NOW - 1, 3))
    os.chmod(locked, 0)
    try:
        for _ in range(2):
            reading, state, _ = scan(state)
        assert reading["quality"] == "partial" and reading["value"] is None
    finally:
        os.chmod(locked, 0o600)
    assert scan(state)[0]["value"] == expected + 3


def make_home(tmp_path, command, **line_options):
    home = tmp_path / "home"
    (home / ".claude/hooks").mkdir(parents=True)
    settings = {"env": {"A": "é"}, "hooks": {"Stop": [{"hooks": [{"command": "x"}]}]},
                "model": "sonnet", "permissions": {"allow": ["Bash(*)"]}}
    if command is not None:
        settings["statusLine"] = dict({"type": "command", "command": command}, **line_options)
    path = home / ".claude/settings.json"
    path.write_text(json.dumps(settings, indent=2))
    os.chmod(path, 0o600)
    return home, path, settings


def test_installer_preserves_and_restores(tmp_path, monkeypatch):
    script = tmp_path / "status line's script.sh"
    script.write_text('#!/bin/sh\nprintf "STATUS:"; cat\n')
    original = f"/bin/sh {shlex.quote(str(script))}"
    home, path, settings = make_home(tmp_path, original, padding=2)
    pristine = path.read_bytes()

    staging = tmp_path / "staging"
    shutil.copytree(REPO / "scripts/gauge_cluster", staging / "scripts/gauge_cluster",
                    ignore=shutil.ignore_patterns("react", "__pycache__"))

    def cli(*args, root=staging):
        return subprocess.run(
            [sys.executable, "-m", "scripts.gauge_cluster.install", *args, "--home", str(home),
             "--out-dir", str(tmp_path / "served")],
            cwd=root, capture_output=True, text=True, timeout=60,
            env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})

    state = home / ".local/state/gauge-telemetry"
    dry = cli("install", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert path.read_bytes() == pristine and not state.exists()

    assert cli("install").returncode == 0
    installed = json.loads(path.read_text())
    command = installed["statusLine"]["command"]
    assert command != original and str(state / "app/statusline_wrapper.py") in command
    assert installed == dict(settings, statusLine=dict(settings["statusLine"], command=command))
    assert path.stat().st_mode & 0o777 == 0o600
    assert (state / "app/statusline_wrapper.py").read_bytes() == WRAPPER.read_bytes()
    once = path.read_bytes()
    assert cli("install").returncode == 0 and path.read_bytes() == once
    assert command.count("statusline_wrapper.py") == 1

    # The installed copy works after the checkout it came from is gone.
    shutil.rmtree(staging)
    shown = subprocess.run(["/bin/sh", "-c", command], input=payload(12, RESET + 10 ** 9),
                           capture_output=True, timeout=30)
    assert shown.returncode == 0 and shown.stdout == b"STATUS:" + payload(12, RESET + 10 ** 9)
    assert (state / "subscription.json").exists()
    started = subprocess.run(
        ["/bin/sh", "-c", json.loads(dry.stdout)["start_command"] + " --once"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert started.returncode == 0, started.stderr
    assert json.loads((tmp_path / "served/telemetry.json").read_text())["schema_version"] == 1

    # A later user edit is reported, never overwritten.
    edited = json.loads(path.read_text())
    edited["statusLine"]["command"] = "echo mine"
    path.write_text(json.dumps(edited))
    for action in ("install", "uninstall"):
        result = cli(action, root=REPO)
        assert result.returncode == 3 and "conflict" in result.stderr
        assert json.loads(path.read_text()) == edited

    path.write_bytes(once)
    assert cli("uninstall", "--dry-run", root=REPO).returncode == 0 and path.read_bytes() == once
    assert cli("uninstall", root=REPO).returncode == 0
    assert json.loads(path.read_text()) == settings
    assert cli("uninstall", root=REPO).returncode == 0

    # An edit that lands between the read and the replace wins.
    paths = install.Paths(home)
    real_fsync = os.fsync

    def edit_meanwhile(fd):
        real_fsync(fd)
        if any(path.parent.glob(".settings.*")):
            path.write_text('{"model": "changed"}')
    monkeypatch.setattr(install.os, "fsync", edit_meanwhile)
    with pytest.raises(install.Conflict):
        install.install(paths)
    assert path.read_text() == '{"model": "changed"}' and not paths.manifest.exists()
    monkeypatch.undo()

    # No previous status line: it is added, then removed again.
    path.write_text('{"model": "x"}')
    install.install(paths)
    assert "statusLine" in json.loads(path.read_text())
    install.uninstall(paths)
    assert json.loads(path.read_text()) == {"model": "x"}

    for broken in ('{"model": ', "[]", '{"statusLine": "text"}'):
        path.write_text(broken)
        with pytest.raises(install.InstallError):
            install.install(paths)
        assert path.read_text() == broken and not paths.manifest.exists()
    path.unlink()
    with pytest.raises(install.InstallError):
        install.install(paths)
    assert not path.exists()


def test_wrapper_transparency_and_capture_failure(tmp_path):
    script = tmp_path / "echo.sh"
    script.write_text('#!/bin/sh\ncat; printf "warn \\"q\\"\\n" >&2; exit 7\n')
    before = script.read_bytes()
    original = f"X='a b'; printf '%s|' \"$X\" \"$(pwd)\"; /bin/sh {shlex.quote(str(script))}"
    locked = tmp_path / "locked"
    locked.mkdir()
    os.chmod(locked, 0o500)
    future = 4_000_000_000
    try:
        for data in (payload(5, future), b"\xff\x00 not json", b"", b"x" * (3 * 1024 * 1024)):
            plain = subprocess.run(["/bin/sh", "-c", original], input=data,
                                   capture_output=True, timeout=30)
            for spool in (tmp_path / "spool.json", locked / "spool.json",
                          tmp_path / "no/such/spool.json"):
                wrapped = run_wrapper(spool, original, data)
                assert (wrapped.returncode, wrapped.stdout, wrapped.stderr) == (
                    plain.returncode, plain.stdout, plain.stderr)
                assert wrapped.returncode == 7
    finally:
        os.chmod(locked, 0o700)
    assert script.read_bytes() == before and not list(locked.iterdir())

    # Environment and signal dispositions reach the command unchanged.
    # macOS adds __CF_USER_TEXT_ENCODING to any process that lacks it; a real
    # login environment already has it, these minimal ones do not.
    dump = ("env | grep -v -E '^(_|SHLVL|OLDPWD|__CF_USER_TEXT_ENCODING)=' | sort; "
            "yes | head -n 1")
    for env in ({"PATH": "/usr/bin:/bin", "LANG": "C"},
                {"PATH": "/usr/bin:/bin", "LC_CTYPE": "C"}):
        mark = f"={env['LC_CTYPE']}" if "LC_CTYPE" in env else ""
        plain = subprocess.run(["/bin/sh", "-c", dump], env=env, input=b"", capture_output=True)
        wrapped = run_wrapper(tmp_path / "s.json", dump, b"", env=env, mark=mark)
        assert (wrapped.stdout, wrapped.stderr) == (plain.stdout, plain.stderr)

    # An idle session repeating older figures does not replace a newer reading.
    spool = tmp_path / "replay.json"
    for used, session in ((10, "idle"), (15, "busy"), (10, "idle")):
        statusline_wrapper.capture(payload(used, future, session), str(spool), now=NOW)
    assert json.loads(spool.read_text())["used_percent"] == 15


def test_freshness_partial_and_atomic_failures(tmp_path, monkeypatch):
    clock = Clock()
    worker = make(tmp_path, clock)
    spool = tmp_path / "state/subscription.json"
    out = tmp_path / "served/telemetry.json"

    first = worker.tick()["gauges"]
    assert first["weekly"]["quality"] == "unavailable" and first["weekly"]["value"] is None
    assert first["daily"]["status"] == "unknown" and first["cpu"]["value"] == 59.49

    spool.write_text(json.dumps({"observed_at": NOW, "used_percent": 20, "resets_at": RESET}))
    gauges = worker.tick()["gauges"]
    assert gauges["weekly"]["value"] == 20 and gauges["daily"]["quality"] == "warming"
    assert gauges["daily"]["value"] is None

    clock.now = NOW + 901  # the unchanged spool is not renewed by rewriting the snapshot
    snapshot = worker.tick()
    assert snapshot["generated_at"] == NOW + 901
    assert snapshot["gauges"]["weekly"]["quality"] == "stale"
    assert snapshot["gauges"]["weekly"]["observed_at"] == NOW
    spool.write_text(json.dumps({"observed_at": clock.now, "used_percent": 20,
                                 "resets_at": clock.now + 10}))
    clock.now += 11
    assert worker.tick()["gauges"]["weekly"]["quality"] == "unavailable"
    for broken in ("{", '{"observed_at": true, "used_percent": 1, "resets_at": 1}',
                   '{"used_percent": NaN}', " " * (1024 * 1024 + 2)):
        spool.write_text(broken)
        assert worker.tick()["gauges"]["cpu"]["value"] == 59.49

    worker.runner = fake_runner(top=subprocess.TimeoutExpired("top", 5), gpu=PermissionError())
    gauges = worker.tick()["gauges"]
    assert "timed out" in gauges["cpu"]["reason"] and "denied" in gauges["gpu"]["reason"]
    assert gauges["cpu"]["value"] is None and gauges["gpu"]["status"] == "unknown"
    assert scan(worker)[1]["value"] == 0

    shutil.rmtree(worker.projects_dir)
    assert scan(worker)[1]["quality"] == "unavailable"

    before = out.read_bytes()

    def full(*_args):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(collector.os, "replace", full)
    with pytest.raises(OSError):
        worker.tick()
    monkeypatch.undo()
    assert out.read_bytes() == before and not list(out.parent.glob("*.tmp"))

    with pytest.raises(collector.AlreadyRunning):
        make(tmp_path, clock)
    worker.close()
    make(tmp_path, clock).close()

    text = out.read_text()
    assert str(tmp_path) not in text and "session-1" not in text and "/private" not in text
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700
    assert not list(out.parent.glob("*history*"))


def test_status_mapping_configuration(tmp_path):
    def gauges(folder, history, config=None, runner=None, tokens=0):
        clock = Clock()
        worker = make(tmp_path / folder, clock, runner, config)
        if tokens:
            write(worker.projects_dir / "p/s.jsonl", record("m", NOW - 5, tokens))
        (worker.state_dir / "history.json").write_text(json.dumps(history[:-1]))
        worker.history = history[:-1]
        if history:
            (worker.state_dir / "subscription.json").write_text(json.dumps(history[-1]))
        result = worker.tick()["gauges"]
        worker.close()
        return result

    def at_reading(used):
        return [{"observed_at": NOW, "used_percent": used, "resets_at": RESET}]

    # Three days to reset, four of seven working days gone: projected = used * 7 / 4.
    for name, projected, status in (("a", 79.9, "blue"), ("b", 80.1, "green"), ("c", 99.9, "green"),
                                    ("d", 100.1, "yellow"), ("e", 110.1, "red")):
        used = projected * 4 / 7
        weekly = gauges(name, at_reading(used))["weekly"]
        assert (weekly["value"], weekly["status"], weekly["basis"]) == (used, status, "projected")
    weekly = gauges("full", at_reading(100))["weekly"]
    assert weekly["status"] == "red"
    # Twenty minutes of working time into a new window: no projection yet.
    weekly = gauges("young", [{"observed_at": NOW, "used_percent": 1,
                               "resets_at": NOW + 7 * 86400 - 1200}])["weekly"]
    assert weekly["basis"] == "observed" and "projection unavailable" in weekly["label"]

    for index, (cpu, status) in enumerate(((59.9, "green"), (60, "yellow"), (85, "red"))):
        runner = fake_runner(f"CPU usage: {cpu}% user, 0% sys, 0% idle".encode(), ioreg(int(cpu)))
        result = gauges(f"cpu{index}", [], runner=runner)
        assert result["cpu"]["status"] == status
    def day(rise):
        return [{"observed_at": NOW - 20_000, "used_percent": 0, "resets_at": RESET},
                {"observed_at": NOW, "used_percent": rise, "resets_at": RESET}]

    # Through the assembled snapshot, either side of each band. With nothing used by 7am, a
    # pace of 1 by now is 100 * 20000 / 171200 percent of the week.
    on_pace = 100 * 20_000 / 171_200
    for index, (pace, status) in enumerate(((0.79, "blue"), (0.81, "green"), (1.09, "green"),
                                            (1.11, "yellow"), (1.24, "yellow"), (1.26, "red"))):
        daily = gauges(f"d{index}", day(pace * on_pace))["daily"]
        assert daily["status"] == status, (pace, daily)
    # Burn: 52% now, 42 h of working time left, measured over the last three hours.
    for index, (pace, status) in enumerate(((0.79, "blue"), (0.81, "green"), (1.11, "yellow"),
                                            (1.51, "red"))):
        rise = pace * 48 / 151_200 * 10_800
        history = [{"observed_at": NOW - 10_800, "used_percent": 52 - rise, "resets_at": RESET},
                   {"observed_at": NOW, "used_percent": 52, "resets_at": RESET}]
        burn = gauges(f"b{index}", history)["tokens"]
        assert burn["value"] == pytest.approx(pace) and burn["status"] == status, (pace, burn)
    for index, (value, status) in enumerate(((59.9, "green"), (60, "yellow"), (84.9, "yellow"),
                                             (85, "red"))):
        result = gauges(f"gpu{index}", [], runner=fake_runner(gpu=ioreg(value)))["gpu"]
        assert (result["value"], result["status"]) == (value, status)

    for tokens in (59_999_999, 250_000_000):  # scanned, but no longer a gauge of its own
        worker = make(tmp_path / f"t{tokens}", Clock())
        write(worker.projects_dir / "p/s.jsonl", record("m", NOW - 5, tokens))
        result, scanned = scan(worker)
        worker.close()
        assert (scanned["quality"], scanned["value"]) == ("ok", tokens)
        assert result["tokens"]["value"] is None and result["tokens"]["status"] == "unknown"

    custom = gauges("custom", [], {"thresholds": {"cpu": {"yellow": 10, "red": 20}}})
    plain = gauges("plain", [])
    assert custom["cpu"]["status"] == "red" and custom["cpu"]["thresholds"] == {
        "yellow": 10, "red": 20}
    assert {g: v for g, v in custom.items() if g != "cpu"} == {
        g: v for g, v in plain.items() if g != "cpu"}
    assert plain["tokens"]["value"] is None and plain["weekly"]["value"] is None
    for bad in ({"thresholds": {"cpu": {"yellow": 90}}}, {"thresholds": {"nope": {}}},
                {"thresholds": {"gpu": {"red": float("inf")}}}, {"other": 1}):
        with pytest.raises(ValueError):
            make(tmp_path / "bad", config=bad)


# Runs a script or module with every outbound connection and unexpected process
# refused and recorded. Audit hooks cannot be removed, hence a child process.
TRAP = '''
import json, os, runpy, sys
log, kind, target, repo = sys.argv[1:5]
sys.argv = [target, *sys.argv[5:]]
sys.path.insert(0, repo)
ALLOWED = {"top", "ioreg", "sh", "esbuild", "node"}
def note(*entry):
    with open(log, "a") as handle:
        handle.write(json.dumps(entry) + "\\n")
def hook(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.sendto", "socket.sendmsg",
                 "urllib.Request"):
        note("network", event)
        raise RuntimeError("network refused")
    if event in ("subprocess.Popen", "os.exec", "os.posix_spawn", "os.system"):
        argv = args[1] if event != "os.system" else [args[0]]
        argv = [os.fsdecode(a) for a in ([argv] if isinstance(argv, str) else argv)]
        note("process", argv)
        if os.path.basename(argv[0]) not in ALLOWED:
            raise RuntimeError("process refused: " + argv[0])
    if event == "import" and args[0].split(".")[0] in {"openai", "anthropic", "claude_agent_sdk"}:
        note("sdk", args[0])
        raise RuntimeError("model SDK refused")
sys.addaudithook(hook)
(runpy.run_path if kind == "path" else runpy.run_module)(target, run_name="__main__")
'''


def test_zero_model_and_network_calls(tmp_path):
    trap, log = tmp_path / "trap.py", tmp_path / "trap.log"
    trap.write_text(TRAP)
    log.touch()

    def trapped(kind, target, *args, data=b""):
        done = subprocess.run([sys.executable, str(trap), str(log), kind, str(target),
                               str(REPO), *map(str, args)],
                              input=data, cwd=REPO, capture_output=True, timeout=120)
        assert done.returncode == 0, done.stderr.decode()[-2000:]
        return done

    home, _, _ = make_home(tmp_path, "cat")
    trapped("module", "scripts.gauge_cluster.install", "install", "--home", home)
    shown = trapped("path", WRAPPER, tmp_path / "spool.json", "", "cat",
                    data=payload(3, 4_000_000_000))
    assert shown.stdout == payload(3, 4_000_000_000)
    (home / ".claude/projects").mkdir()
    trapped("module", "scripts.gauge_cluster.collector", "--once", "--claude-home",
            home / ".claude", "--state-dir", tmp_path / "s", "--out-dir", tmp_path / "o")
    trapped("module", "scripts.gauge_cluster.install", "uninstall", "--home", home)

    # Offline packaging from a copy of the cached export; nothing is generated.
    cached = Path(os.environ.get("GAUGE_EXPORT_DIR",
                                 REPO / "dashboard"))
    export = tmp_path / "export"
    shutil.copytree(cached, export)
    trapped("module", "scripts.gauge_cluster.build", "--rebundle", export, tmp_path / "rebuilt")
    assert (tmp_path / "rebuilt/index.html").is_file()
    assert (tmp_path / "rebuilt/app.js").is_file()

    events = [json.loads(line) for line in log.read_text().splitlines()]
    assert not [e for e in events if e[0] in ("network", "sdk")]
    programs = {os.path.basename(e[1][0]) for e in events if e[0] == "process"}
    assert {"top", "ioreg", "sh"} <= programs <= {"top", "ioreg", "sh", "esbuild", "node"}


def test_bounded_incremental_work(tmp_path, monkeypatch):
    root = tmp_path / "claude/projects"
    for index in range(2300):
        write(root / f"old{index % 7}/s{index}.jsonl", "{}\n", NOW - 90_000)
    total = 0
    filler = json.dumps({"type": "user", "content": "x" * 900_000}) + "\n"
    for index in range(20):  # about 18 MiB of recent logs
        write(root / f"hot/s{index}.jsonl", filler + record(f"m{index}", NOW - 60, index + 1))
        total += index + 1
    write(root / "hot/huge.jsonl", '{"usage":"' + "y" * (2 * 1024 * 1024) + '"}\n'
          + record("after-huge", NOW - 5, 1000) + record("partial", NOW - 5, 50)[:30])
    total += 1000

    clock = Clock()
    worker = make(tmp_path, clock)
    ticks, state = [], None
    for _ in range(12):
        gauge = scan(worker)[1]
        ticks.append(dict(worker.tail.stats))
        if gauge["quality"] == "ok":
            break
        assert gauge["value"] is None and gauge["quality"] == "partial"
        worker.close()
        worker = make(tmp_path, clock)  # every tick resumes from disk
    assert gauge["value"] == total and len(ticks) > 1
    assert all(t["entries_examined"] <= 2000 and t["bytes_read"] <= 16 * 1024 * 1024
               for t in ticks)
    assert sum(t["oversize_lines"] for t in ticks) == 1
    assert ticks[0]["sweep_pending"] > 0

    for _ in range(3):
        worker.tick()
        assert worker.tail.stats["bytes_read"] == 0
    write(root / "hot/huge.jsonl", record("partial", NOW - 5, 50)[30:], mode="a")
    write(root / "hot/new.jsonl", record("fresh", NOW - 5, 8))  # new file, active folder
    assert scan(worker)[1]["value"] == total + 58
    assert worker.tail.stats["entries_examined"] <= 2000

    history = []
    for second in range(0, 10 * 86400, 30):
        history = collector.add_sample(
            history[-20000:], {"observed_at": NOW + second, "used_percent": 1,
                               "resets_at": RESET + 10 ** 7}, NOW + second) \
            if second % 3600 < 90 else history
    assert history[-1]["observed_at"] - history[0]["observed_at"] <= 8 * 86400
    minutes = [s["observed_at"] // 60 for s in history]
    assert len(minutes) == len(set(minutes))

    # Scheduling: 180s by default, never under 60s, one tick at a time.
    assert collector.parser().parse_args(["--out-dir", "x"]).period == 60
    assert collector.main(["--out-dir", str(tmp_path / "o2"), "--period", "59"]) == 2
    waits, running = [], []

    class Stop(threading.Event):
        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 3:
                self.set()

    class Slow:
        def tick(self):
            assert not running
            running.append(1)
            running.pop()

    collector.run(Slow(), 1, Stop())
    assert len(waits) == 3 and all(59 < w <= 60 for w in waits)

    calls = []

    def expire(argv, **options):
        calls.append(options["timeout"])
        raise subprocess.TimeoutExpired(argv, options["timeout"])
    monkeypatch.setattr(sources.subprocess, "run", expire)
    assert sources.cpu_reading()["quality"] == "unavailable"
    assert sources.gpu_reading()["quality"] == "unavailable"
    assert calls == [5, 5]
    worker.close()


def cold_tree(tmp_path, journal_kind):
    """A warmed collector over more cold sessions than one tick can examine."""
    root = tmp_path / "claude/projects"
    for index in range(2600):
        write(root / f"old{index % 13:02}/s{index:04}.jsonl", "{}\n", NOW - 90_000)
    write(root / "hot/a.jsonl", record("a", NOW - 30, 5))
    limits = {} if journal_kind == "system" else {"journal": None}
    worker = make(tmp_path, **limits)
    for _ in range(4):
        gauge = scan(worker)[1]
    worker.close()
    # The last file the walk would reach: far beyond the next tick's budget.
    last = sorted((root / "old12").iterdir())[-1]
    write(last, record("resumed", NOW - 1, 1000), mode="a")
    return root, limits, gauge


def test_resumed_cold_session_is_never_certified_complete(tmp_path):
    root, limits, warmed = cold_tree(tmp_path, "system")
    assert (warmed["quality"], warmed["value"]) == ("ok", 5)

    worker = make(tmp_path)  # restarted
    gauge = scan(worker)[1]
    assert (gauge["quality"], gauge["value"]) == ("ok", 1005)
    assert worker.tail.stats["entries_examined"] <= 2000

    # A folder moved in as a whole is one journal entry; its sessions still count.
    write(tmp_path / "elsewhere/deep/s.jsonl", record("moved", NOW - 1, 20))
    os.rename(tmp_path / "elsewhere", root / "old12/moved")
    gauge = scan(worker)[1]
    assert (gauge["quality"], gauge["value"]) == ("ok", 1025)
    worker.close()

    # History that cannot vouch for the gap means partial until a new full walk.
    state = tmp_path / "state/transcripts.json"
    stored = json.loads(state.read_text())
    stored["cursors"] = [["another-volume-history", 1]]
    state.write_text(json.dumps(stored))
    worker = make(tmp_path)
    gauge = scan(worker)[1]
    assert gauge["quality"] == "partial" and gauge["value"] is None
    for _ in range(6):
        gauge = scan(worker)[1]
    assert (gauge["quality"], gauge["value"]) == ("ok", 1025)
    worker.close()


def test_without_a_change_journal_a_large_tree_is_partial(tmp_path):
    _, limits, warmed = cold_tree(tmp_path, "none")
    assert warmed["quality"] == "partial" and warmed["value"] is None
    worker = make(tmp_path, **limits)
    for _ in range(4):
        gauge = scan(worker)[1]
        assert gauge["quality"] == "partial" and gauge["value"] is None
    worker.close()

    # A tree that fits in one tick is walked whole every time, so it is complete.
    small = make(tmp_path / "small", journal=None)
    write(small.projects_dir / "p/s.jsonl", record("m", NOW - 5, 9))
    assert scan(small)[1]["value"] == 9
    write(small.projects_dir / "p/s.jsonl", record("n", NOW - 5, 1), mode="a")
    assert scan(small)[1]["value"] == 10
    small.close()


def test_local_source_smoke(record_property):
    for name, read in (("cpu", sources.cpu_reading), ("gpu", sources.gpu_reading)):
        reading = read()
        record_property(f"{name}_quality", reading["quality"])
        record_property(f"{name}_value", reading["value"])
        record_property(f"{name}_reason", reading["reason"])
        if reading["quality"] == "ok":
            assert math.isfinite(reading["value"]) and 0 <= reading["value"] <= 100
            assert reading["observed_at"] is not None
        else:
            assert reading["value"] is None and reading["reason"]


def listing_work(monkeypatch):
    """Count directory names actually returned and paths stat'ed, independently."""
    work = {"listed": 0, "stated": 0}
    read, lstat = dirscan.read_block, os.lstat

    def read_block(fd, position, size):
        names, after = read(fd, position, size)
        work["listed"] += len(names)
        return names, after

    def stated(path, *args, **kwargs):
        work["stated"] += str(path).endswith(".jsonl")
        return lstat(path, *args, **kwargs)

    def whole(*args, **kwargs):
        raise AssertionError("a whole-directory listing is unbounded")

    monkeypatch.setattr(dirscan, "read_block", read_block)
    monkeypatch.setattr(transcripts.os, "lstat", stated)
    monkeypatch.setattr(transcripts.os, "scandir", whole)
    monkeypatch.setattr(transcripts.os, "listdir", whole)
    return work


def bounded_ticks(tail, work, limit=12, restart=True, between=None):
    """Tick (restarting each time) until complete; every tick must stay bounded."""
    for count in range(1, limit + 1):
        work.update(listed=0, stated=0)
        reading = tail.tick(NOW)
        assert work["listed"] <= 2000 and work["stated"] <= 2000, work
        assert tail.stats["entries_listed"] == work["listed"]
        if reading["quality"] == "ok":
            return tail, reading, count
        assert reading["value"] is None
        if restart:
            tail = transcripts.TranscriptTail(
                tail.root, json.loads(json.dumps(tail.state)), journal=tail.journal)
        if between:
            between(count)
    raise AssertionError(f"never completed: {reading} {tail.stats}")


class OneShotJournal:
    """Reports the queued changes once, then nothing."""

    def __init__(self):
        self.pending, self.position = {}, 0

    def cursor(self):
        self.position += 1
        return ["fake", self.position]

    def read(self, _since):
        changed, self.pending = self.pending, {}
        return changed, False


def test_one_large_directory_is_listed_in_bounded_resumable_steps(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    for index in range(4500):
        write(root / f"big/s{index:05}.jsonl", "{}\n", NOW - 90_000)
    write(root / "big/live.jsonl", record("a", NOW - 30, 5))
    journal = OneShotJournal()
    work = listing_work(monkeypatch)

    # The sweep, restarted after every tick.
    tail, reading, count = bounded_ticks(
        transcripts.TranscriptTail(root, journal=journal), work)
    assert reading["value"] == 5 and count >= 3
    assert len(tail.state["files"]) == 4501

    # A large directory named by the journal (moved in as a whole).
    for index in range(2500):
        write(tmp_path / f"elsewhere/s{index:05}.jsonl", "{}\n", NOW - 90_000)
    write(tmp_path / "elsewhere/late.jsonl", record("b", NOW - 30, 7))
    os.rename(tmp_path / "elsewhere", root / "moved")
    journal.pending = {"moved": True}
    tail, reading, count = bounded_ticks(tail, work)
    assert reading["value"] == 12 and count >= 2
    assert len(tail.state["files"]) == 7002


@pytest.mark.parametrize("change", ["deleted", "added"])
def test_resume_survives_a_position_that_is_only_an_index(tmp_path, monkeypatch, change):
    """As after idle time or a remount: entries move under the saved position."""
    root = tmp_path / "projects"
    names = [f"s{index:05}.jsonl" for index in range(0, 9000, 2)]
    for name in names:
        write(root / "big" / name, "{}\n", NOW - 90_000)

    def by_index(fd, position, size):
        inode = os.fstat(fd).st_ino
        folder = root / "big" if inode == os.stat(root / "big").st_ino else root
        here = [".", ".."] + sorted(os.listdir(folder))
        block = here[position:position + max(1, size // 72)]
        return block, position + len(block)

    listdir = os.listdir
    monkeypatch.setattr(dirscan, "read_block", by_index)
    tail = transcripts.TranscriptTail(root, journal=OneShotJournal())
    tail.tick(NOW)
    assert tail.stats["sweep_pending"]
    examined = set(tail.state["files"]) | set(tail.state["queue"])
    assert 500 < len(examined) < 4500
    if change == "deleted":
        for name in names[:700]:
            (root / "big" / name).unlink()
    else:
        for index in range(1, 1400, 2):
            write(root / "big" / f"s{index:05}.jsonl", "{}\n", NOW - 90_000)
    for _ in range(12):
        tail = transcripts.TranscriptTail(root, json.loads(json.dumps(tail.state)),
                                          journal=tail.journal)
        tail.tick(NOW)
        assert tail.stats["entries_listed"] <= 2000
        if not tail.stats["sweep_pending"]:
            break
    assert not tail.stats["sweep_pending"]
    survivors = {f"big/{n}" for n in listdir(root / "big") if n in set(names)}
    assert survivors <= set(tail.state["files"])
