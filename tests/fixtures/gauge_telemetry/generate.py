"""Regenerate the example snapshots: python3 -m tests.fixtures.gauge_telemetry.generate"""

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from scripts.gauge_cluster.telemetry import assemble_snapshot

HERE = Path(__file__).parent
NOW = 2_000_000_000  # every fixture is generated at this instant
DAY = 86400
# Working hours are local time, so results depend on the zone. POSIX "UTC-9" is nine hours
# ahead of UTC: NOW is then 12:33:20, inside the 7:00-21:00 working day that opened OPENED ago.
TZ = "UTC-9"
OPENED = 20_000
RESET = NOW + 3 * DAY


@contextmanager
def pinned_tz():
    before = os.environ.get("TZ")
    os.environ["TZ"] = TZ
    time.tzset()
    try:
        yield
    finally:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        time.tzset()


def _sample(age, used, reset=RESET):
    return {"observed_at": NOW - age, "used_percent": used, "resets_at": reset}


def _readings(tokens, gpu, cpu, age=0):
    readings = {name: {"value": value, "observed_at": NOW - age, "quality": "ok"}
                for name, value in (("tokens", tokens), ("gpu", gpu), ("cpu", cpu))}
    readings["session"] = {"used_percent": 20, "observed_at": NOW - age, "resets_at": NOW + 9_800}
    for name, count in (("controller", 3), ("agents", 2)):
        readings[name] = {"value": count, "observed_at": NOW - age}
    readings["controller"]["tokens"] = 500_000
    readings["usage"] = {"tokens": 1_000_000, "brain": 40, "observed_at": NOW - age}
    for name, used in (("fable", 1), ("astra", 31)):
        readings[name] = {"used_percent": used, "observed_at": NOW - age, "resets_at": RESET}
    return readings


# A reading from the start of the day, one three hours ago and the current one.
HEALTHY_SAMPLES = [_sample(OPENED, 46), _sample(10_800, 49), _sample(0, 52)]
EARLY_WEEK = NOW + 6 * DAY  # a window that began yesterday

SCENARIOS = {
    "healthy": (_readings(42_000_000, 3, 41.5), HEALTHY_SAMPLES),
    "warming": (_readings(42_000_000, 3, 41.5), [_sample(0, 52)]),
    "stale": (_readings(42_000_000, 3, 41.5, age=1200),
              [_sample(OPENED, 46), _sample(1200, 52)]),
    "unavailable": ({"gpu": {"value": None, "observed_at": None, "reason": "no GPU counter"}}, []),
    "projected_red_low_weekly": (_readings(90_000_000, 72, 90), [
        _sample(OPENED, 30, EARLY_WEEK), _sample(3600, 36, EARLY_WEEK), _sample(0, 42, EARLY_WEEK)]),
    "under_using_busy_scanner": (_readings(250_000_000, 3, 41.5), [
        _sample(OPENED, 20), _sample(10_800, 20), _sample(0, 21)]),
    "measured_zero": (_readings(0, 0, 0), [_sample(OPENED, 0), _sample(10_800, 0), _sample(0, 0)]),
}


def build(name):
    readings, samples = SCENARIOS[name]
    with pinned_tz():
        return assemble_snapshot(readings, samples, None, NOW)


def render(name):
    return json.dumps(build(name), indent=2, allow_nan=False) + "\n"


if __name__ == "__main__":
    for scenario in SCENARIOS:
        (HERE / f"{scenario}.json").write_text(render(scenario))
