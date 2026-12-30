"""The Fable and Astra readings, and the ECO/BOOST switches."""

import json
import stat

import pytest

from scripts.gauge_cluster import limits, mode, telemetry

NOW = 2_000_000_000


def usage_cache(path, fable=True):
    scoped = {"kind": "weekly_scoped", "percent": 1, "percent_precise": 0.5,
              "resets_at": "2033-05-20T03:33:20+00:00", "scope": {"model": {"display_name": "Fable"}}}
    everything = {"kind": "weekly_all", "percent": 55, "resets_at": "2033-05-20T03:33:20+00:00", "scope": None}
    path.write_text(json.dumps({"cachedUsageUtilization": {
        "fetchedAtMs": NOW * 1000, "utilization": {"limits": [everything, *([scoped] if fable else [])]}}}))


def test_fable_is_read_from_its_own_weekly_limit(tmp_path):
    usage_cache(tmp_path / "c.json")
    assert limits.fable_reading(tmp_path / "c.json") == {
        "used_percent": 0.5, "resets_at": NOW + 2 * 86400, "observed_at": NOW}
    usage_cache(tmp_path / "c.json", fable=False)
    assert limits.fable_reading(tmp_path / "c.json") is None  # never the all-models figure
    assert limits.fable_reading(tmp_path / "absent.json") is None


def fake_codex(tmp_path):
    binary = tmp_path / "codex"
    binary.write_text("""#!/usr/bin/env python3
import json, sys
for line in sys.stdin:
    if json.loads(line).get("id") == 2:
        window = {"usedPercent": 31, "resetsAt": 2000100000}
        print(json.dumps({"method": "noise"}))
        print(json.dumps({"id": 2, "result": {"rateLimits": {"primary": window}}}), flush=True)
""")
    binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
    return binary


def test_codex_limit_comes_from_its_app_server(tmp_path):
    assert limits.codex_limits(fake_codex(tmp_path), tmp_path, lambda: NOW) == {
        "used_percent": 31, "resets_at": 2000100000, "observed_at": NOW}


def test_old_or_expired_limits_give_no_needle():
    def fable(**reading):
        readings = {"fable": {"used_percent": 40, "resets_at": NOW + 60, "observed_at": NOW, **reading}}
        return telemetry.assemble_snapshot(readings, [], None, NOW)["gauges"]["fable"]

    assert (fable()["value"], fable()["quality"]) == (40, "ok")
    assert (fable(observed_at=NOW - 1000)["value"], fable(observed_at=NOW - 1000)["quality"]) == (None, "stale")
    assert fable(resets_at=NOW - 1)["value"] is None


@pytest.fixture
def home(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"model": "claude-fable-5-2", "hooks": {"Stop": []}}))
    return settings, tmp_path / "state"


def test_switches_set_the_model_and_give_the_old_one_back(home):
    settings, state = home
    read = lambda: json.loads(settings.read_text())
    original = read()
    assert mode.toggle("eco", settings, state) == "eco"
    assert (read()["model"], read()["effortLevel"], read()["hooks"]) == ("sonnet", "low", {"Stop": []})
    assert mode.toggle("boost", settings, state) == "boost"  # one at a time
    assert (read()["model"], read()["effortLevel"]) == ("opus", "high")
    assert mode.toggle("boost", settings, state) is None
    assert read() == original


def test_a_model_changed_by_hand_turns_the_switch_off_and_is_kept_as_the_original(home):
    settings, state = home
    mode.toggle("eco", settings, state)
    settings.write_text(json.dumps({"model": "haiku"}))
    assert mode.current(settings, state) is None
    mode.toggle("eco", settings, state)
    mode.toggle("eco", settings, state)
    assert json.loads(settings.read_text()) == {"model": "haiku"}


def test_a_failed_turn_off_keeps_the_original(home, monkeypatch):
    settings, state = home
    original = json.loads(settings.read_text())
    mode.toggle("eco", settings, state)

    def busy(*args):
        raise mode.InstallError("changed while being updated")

    with monkeypatch.context() as patched:
        patched.setattr(mode, "_replace_settings", busy)
        with pytest.raises(mode.InstallError):
            mode.toggle("eco", settings, state)
    assert mode.current(settings, state) == "eco"  # it still says what the settings say
    mode.toggle("eco", settings, state)
    assert json.loads(settings.read_text()) == original


def test_changing_only_the_model_by_hand_does_not_make_eco_effort_the_original(home):
    settings, state = home
    settings.write_text(json.dumps({"model": "opus", "effortLevel": "high"}))
    mode.toggle("eco", settings, state)
    settings.write_text(json.dumps({"model": "haiku", "effortLevel": "low"}))  # /model
    mode.toggle("eco", settings, state)
    mode.toggle("eco", settings, state)
    assert json.loads(settings.read_text()) == {"model": "haiku", "effortLevel": "high"}
