import json
import math
import re
from pathlib import Path

import pytest

from scripts.gauge_cluster import build
from scripts.gauge_cluster import telemetry as t
from tests.fixtures.gauge_telemetry import generate as fx

NOW, DAY, RESET, OPENED = fx.NOW, fx.DAY, fx.RESET, fx.OPENED
WORKDAY = 14 * 3600
# With RESET three days off, four of the week's seven working days have gone.
ELAPSED, REMAINING = 4 * WORKDAY, 3 * WORKDAY


@pytest.fixture(autouse=True)
def pinned_tz():
    with fx.pinned_tz():
        yield


def sample(age, used, reset=RESET):
    return {"observed_at": NOW - age, "used_percent": used, "resets_at": reset}


def snap(samples=(), readings=None, config=None):
    return t.assemble_snapshot(readings or {}, list(samples), config, NOW)["gauges"]


def reading(value, age=0, **extra):
    return {"value": value, "observed_at": NOW - age, **extra}


def test_working_hours():
    assert t.WORKING_HOURS == (7, 21)
    assert t.day_opens(NOW) == NOW - OPENED
    assert t.day_opens(NOW - OPENED - 1) == NOW - OPENED - DAY
    assert t.working_seconds(NOW - DAY, NOW) == WORKDAY
    assert t.working_seconds(RESET - 7 * DAY, NOW) == ELAPSED
    assert t.working_seconds(NOW, RESET) == REMAINING


@pytest.mark.parametrize("projected,status", [
    (0, "blue"), (79.9, "blue"), (80.1, "green"), (99.9, "green"), (100.1, "yellow"),
    (109.9, "yellow"), (110.1, "red"),
])
def test_weekly_lamp_follows_projection(projected, status):
    used = projected * 4 / 7  # average pace since reset carried to the end of the week
    weekly = snap([sample(0, used)])["weekly"]
    assert (weekly["value"], weekly["status"], weekly["basis"]) == (used, status, "projected")
    assert weekly["projected_percent"] == pytest.approx(projected)


def test_weekly_observed_only_and_exhaustion():
    # The window began 20 minutes of working time ago: too little to project from.
    weekly = snap([sample(0, 85, NOW + 7 * DAY - 1200)])["weekly"]
    assert (weekly["status"], weekly["basis"], weekly["label"], weekly["projected_percent"]) == (
        "green", "observed", t.LABEL_OBSERVED, None)
    custom = {"thresholds": {"weekly": {"yellow": 150, "red": 200}}}
    gauges = snap([sample(0, 100)], config=custom)
    assert gauges["weekly"]["status"] == "red"
    assert (gauges["tokens"]["value"], gauges["tokens"]["status"]) == (t.BURN_CEILING, "red")


def pace_used(pace):
    """Percent used three hours ago such that the burn rate from then to 52% is ``pace``."""
    return 52 - pace * (48 / REMAINING) * 10_800


@pytest.mark.parametrize("pace,status", [
    (0, "blue"), (0.79, "blue"), (0.81, "green"), (1.09, "green"), (1.11, "yellow"),
    (1.24, "yellow"), (1.26, "red"),
])
def test_burn_is_recent_pace_over_sustainable_pace(pace, status):
    burn = snap([sample(10_800, pace_used(pace)), sample(0, 52)])["tokens"]
    assert burn["value"] == pytest.approx(pace)
    assert (burn["status"], burn["coverage_seconds"], burn["window_seconds"]) == (status, 10_800, 18_000)
    assert burn["label"] == "pace over the last few working hours"


def test_burn_looks_back_at_most_five_working_hours():
    burn = snap([sample(18_001, 0), sample(18_000, 42), sample(0, 52)])["tokens"]
    assert burn["value"] == pytest.approx((10 / 18_000) / (48 / REMAINING))
    assert burn["coverage_seconds"] == 18_000


def test_burn_under_an_hour_falls_back_to_the_average_since_reset():
    burn = snap([sample(3599, 40), sample(0, 52)])["tokens"]
    assert burn["value"] == pytest.approx((52 / ELAPSED) / (48 / REMAINING))  # 0.8125
    assert burn["label"] == "pace averaged since reset"
    assert snap([sample(3600, 40), sample(0, 52)])["tokens"]["label"].endswith("few working hours")


def test_burn_warms_up_for_an_hour_after_reset():
    gauges = snap([sample(0, 1, NOW + 7 * DAY - 3599)])
    assert (gauges["tokens"]["quality"], gauges["tokens"]["value"], gauges["tokens"]["zones"]) == (
        "warming", None, None)
    assert gauges["tokens"]["reason"]


def test_token_count_of_a_reading_without_explicit_quality():
    assert "42.0M" in snap([sample(0, 52)], {"tokens": reading(42_000_000)})["tokens"]["label"]


def test_burn_label_alone_carries_the_token_count():
    samples = [sample(10_800, 49), sample(0, 52)]
    plain = snap(samples)["tokens"]
    counted = snap(samples, {"tokens": reading(42_000_000, quality="ok")})["tokens"]
    assert counted["label"] == plain["label"] + "; 42.0M tokens in the last hour on this Mac"
    assert (counted["value"], counted["quality"]) == (plain["value"], "ok")
    partial = snap(samples, {"tokens": reading(42, quality="partial")})["tokens"]
    assert (partial["label"], partial["quality"]) == (plain["label"], "ok")


# Today's share: of the 54% left at 7am, one working day out of the 171200 working seconds left.
SHARE = 54 * WORKDAY / (REMAINING + OPENED)
GONE = OPENED / WORKDAY


def test_today_is_use_since_opening_as_a_share_of_today():
    today = snap([sample(OPENED, 46), sample(0, 52)])["daily"]
    assert today["value"] == pytest.approx(6 / SHARE * 100)  # 37.74...
    assert today["value"] == pytest.approx(37.7425, abs=1e-3)
    assert today["status"] == "green"  # 0.3774 of the share in 0.3968 of the day


@pytest.mark.parametrize("pace,status", [
    (0.79, "blue"), (0.81, "green"), (1.09, "green"), (1.11, "yellow"), (1.24, "yellow"),
    (1.26, "red"),
])
def test_today_lamp_judges_the_pace_so_far(pace, status):
    today = snap([sample(OPENED, 46), sample(0, 46 + pace * GONE * SHARE)])["daily"]
    assert today["status"] == status
    assert today["value"] == pytest.approx(pace * GONE * 100)


def test_today_baseline_is_the_last_reading_up_to_half_past_seven():
    today = snap([sample(DAY, 10), sample(OPENED - 1800, 46), sample(0, 52)])["daily"]
    assert today["value"] == pytest.approx(6 / SHARE * 100)  # from 46, not from yesterday's 10


def test_daily_warming_keeps_weekly():
    gauges = snap([sample(OPENED - 1801, 40), sample(0, 40)])
    assert gauges["weekly"]["quality"] == "ok"
    daily = gauges["daily"]
    assert (daily["value"], daily["status"], daily["quality"], daily["zones"]) == (
        None, "unknown", "warming", None)
    assert daily["reason"]


def test_a_reading_from_the_previous_window_is_no_baseline():
    samples = [sample(OPENED, 90, NOW - 1), sample(0, 40)]
    assert snap(samples)["daily"]["quality"] == "warming"


@pytest.mark.parametrize("bounds,expected,top,zones", [
    ({"low": 0.8, "red": 1.25}, 1.0, 2, [[0, 0.8], [1.25, 2]]),
    ({"low": 0.8, "red": 1.25}, 50, 200, [[0, 40], [62.5, 200]]),
    ({"low": 0.8, "red": 1.25}, 100 * 6 / 7, 100, [[0, 68.571]]),  # red beyond the dial
    ({"red": 85}, 1.0, 100, [[85, 100]]),
    ({"low": 0, "red": 100}, 1.0, 100, []),
])
def test_red_zones(bounds, expected, top, zones):
    assert t.red_zones(bounds, expected, top) == zones


def test_gauges_carry_their_zones():
    gauges = snap([sample(OPENED, 46), sample(0, 52)], {"gpu": reading(5), "cpu": reading(5)})
    assert gauges["tokens"]["zones"] == [[0, 0.8], [1.25, 2]]
    assert gauges["daily"]["zones"] == [[0, round(80 * GONE, 3)], [round(125 * GONE, 3), 200]]
    # weekly's needle shows use so far: the projection bands, scaled back by the week gone.
    assert gauges["weekly"]["zones"] == [[0, round(80 * 4 / 7, 3)], [round(110 * 4 / 7, 3), 100]]
    assert gauges["gpu"]["zones"] == gauges["cpu"]["zones"] == [[85, 100]]


@pytest.mark.parametrize("samples,quality,observed", [
    ([], "unavailable", None),
    ([sample(901, 40)], "stale", NOW - 901),
    ([sample(10, 40, NOW)], "unavailable", NOW - 10),
])
def test_missing_subscription_is_never_zero_and_keeps_hardware(samples, quality, observed):
    gauges = snap(samples, {"cpu": reading(0)})
    for name in ("weekly", "daily", "tokens"):
        g = gauges[name]
        assert (g["value"], g["status"], g["quality"], g["observed_at"], g["zones"]) == (
            None, "unknown", quality, observed, None)
        assert g["reason"]
    assert (gauges["cpu"]["value"], gauges["cpu"]["status"]) == (0, "green")


@pytest.mark.parametrize("gauge,value,status", [
    ("gpu", 59.9, "green"), ("gpu", 60, "yellow"), ("cpu", 85, "red"), ("cpu", 100, "red"),
])
def test_measured_bands(gauge, value, status):
    entry = snap(readings={gauge: reading(value)})[gauge]
    assert (entry["value"], entry["status"]) == (value, status)


@pytest.mark.parametrize("source,quality", [
    (None, "unavailable"), (reading(True), "unavailable"), (reading(math.nan), "unavailable"),
    (reading(101), "unavailable"), (reading(-1), "unavailable"), (reading(5, age=901), "stale"),
    (reading(5, age=-60), "unavailable"), ({"value": 5}, "unavailable"),
    (reading(0, quality="partial"), "partial"), (reading(5, quality="bogus"), "unavailable"),
])
def test_bad_readings_are_unknown(source, quality):
    cpu = snap(readings={"cpu": source})["cpu"]
    assert (cpu["value"], cpu["status"], cpu["quality"]) == (None, "unknown", quality)
    assert cpu["reason"]


def test_freshness_boundary():
    assert snap(readings={"cpu": reading(5, age=900)})["cpu"]["status"] == "green"


def test_override_changes_only_its_gauge():
    readings = {"gpu": reading(50), "cpu": reading(50)}
    gauges = snap(readings=readings, config={"thresholds": {"gpu": {"yellow": 40}}})
    assert gauges["gpu"]["status"] == "yellow"
    assert gauges["gpu"]["thresholds"] == {"yellow": 40, "red": 85}
    assert gauges["cpu"]["status"] == "green"


@pytest.mark.parametrize("config", [
    {"thresholds": {"gpu": {"yellow": 90}}}, {"thresholds": {"gpu": {"red": math.inf}}},
    {"thresholds": {"disk": {"yellow": 1, "red": 2}}}, {"thresholds": {"gpu": {"amber": 1}}},
    {"threshold": {}}, {"thresholds": []}, [],
])
def test_invalid_config_rejected(config):
    with pytest.raises(ValueError):
        t.assemble_snapshot({}, [], config, NOW)


def test_snapshot_shape_and_diagnostics():
    out = t.assemble_snapshot({}, [], None, NOW, {"files": 3, "path": "/private", "flag": True})
    assert out["diagnostics"] == {"files": 3}
    assert set(out["gauges"]) == {*t.GAUGE_IDS, "session", "controller", "agents", "fable", "astra"}
    keys = {frozenset(g) for g in out["gauges"].values()}
    assert len(keys) == 1


def test_typescript_names_every_key():
    source = (Path(t.__file__).parent / "react" / "snapshot.ts").read_text()
    block = re.search(r"interface SnapshotGauge \{(.*?)\n\}", source, re.S).group(1)
    assert set(re.findall(r"^  (\w+)\??:", block, re.M)) == set(snap()["cpu"])


def test_token_timestamps_and_null_counters():
    def record(stamp, usage):
        return {"type": "assistant", "timestamp": stamp, "message": {"id": str(stamp), "usage": usage}}

    records = [record(NOW - 1, {"input_tokens": 5, "output_tokens": None}),
               record("2033-05-18T03:33:19.000Z", {"input_tokens": 7}),
               record("2033-05-18T03:33:19", {"input_tokens": 1000}),
               record("not a time", {"input_tokens": 1000})]
    assert t.tokens_per_hour(records, NOW) == 12


@pytest.mark.parametrize("name", fx.SCENARIOS)
def test_fixture_files_match_the_assembler(name):
    path = fx.HERE / f"{name}.json"
    assert path.read_text() == fx.render(name)
    json.loads(path.read_text())


def test_fixtures_show_what_their_names_say():
    g = {name: fx.build(name)["gauges"] for name in fx.SCENARIOS}
    assert {v["status"] for v in g["healthy"].values()} == {"green"}
    assert g["warming"]["daily"]["quality"] == "warming"
    assert {v["quality"] for v in g["stale"].values()} == {"stale"}
    assert {v["status"] for v in g["unavailable"].values()} == {"unknown"}
    red = g["projected_red_low_weekly"]
    assert red["weekly"]["value"] == 42 and red["weekly"]["status"] == "red"
    assert [red[k]["status"] for k in t.GAUGE_IDS] == ["red", "red", "red", "yellow", "red"]
    under = g["under_using_busy_scanner"]
    assert [under[k]["status"] for k in ("weekly", "daily", "tokens")] == ["blue"] * 3
    assert "250.0M tokens" in under["tokens"]["label"] and under["tokens"]["value"] < 0.8
    zero = g["measured_zero"]
    assert [(zero[k]["value"], zero[k]["status"]) for k in t.GAUGE_IDS] == (
        [(0, "blue")] * 3 + [(0, "green")] * 2)


def test_build_finds_the_main_checkout_from_a_worktree_or_a_borrowing_clone(tmp_path):
    main = tmp_path / "main"
    worktree = tmp_path / "worktree.git"
    worktree.write_text(f"gitdir: {main}/.git/worktrees/w\n")
    assert build.main_checkouts(worktree) == [main]
    clone = tmp_path / "clone" / ".git"
    (clone / "objects" / "info").mkdir(parents=True)
    assert build.main_checkouts(clone) == []
    (clone / "objects" / "info" / "alternates").write_text(f"{main}/.git/objects\n")
    assert build.main_checkouts(clone) == [main]


def _five(used, seen=1000.0, resets=2000.0):
    return {"session": {"used_percent": used, "observed_at": seen, "resets_at": resets}}


def test_session_gauge_follows_the_five_hour_reading():
    gauge = t.assemble_snapshot(_five(90), [], None, 1000.0)["gauges"]["session"]
    assert (gauge["value"], gauge["status"], gauge["resets_at"]) == (90, "red", 2000.0)
    for readings, now in ((_five(90), 2001.0), (_five(90, resets=9000.0), 2000.0), ({}, 1000.0)):
        assert t.assemble_snapshot(readings, [], None, now)["gauges"]["session"]["value"] is None


def test_builder_and_brainpower_dials_show_a_reading_beside_a_count():
    readings = {"controller": {"value": 2, "tokens": 300, "observed_at": 5.0},
                "usage": {"tokens": 200, "brain": 70, "observed_at": 5.0},
                "agents": {"value": 4, "observed_at": 5.0}}
    gauges = t.assemble_snapshot(readings, [], None, 5.0)["gauges"]
    assert [(gauges[g]["value"], gauges[g]["count"], gauges[g]["status"]) for g in ("controller", "agents")] == [
        (1.5, 2, "red"), (70, 4, "yellow")]
    missing = t.assemble_snapshot({"agents": {"value": None, "reason": "gone"}}, [], None, 5.0)["gauges"]["agents"]
    assert (missing["value"], missing["status"], missing["reason"]) == (None, "unknown", "gone")


def test_limit_time_counts_working_hours_only():
    from datetime import datetime
    evening = datetime(2026, 3, 10, 20).timestamp()  # one working hour left that day
    assert datetime.fromtimestamp(t.after_working(evening, 2 * 3600)) == datetime(2026, 3, 11, 8)
