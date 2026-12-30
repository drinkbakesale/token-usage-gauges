"""Pure metrics, thresholds and the snapshot schema for the gauge dashboard.

Nothing here reads files, runs commands, opens sockets or looks at a clock.
All times are UTC Unix seconds. ``assemble_snapshot`` is the only place gauge
statuses are computed.

Inputs to ``assemble_snapshot(readings, samples, config, now, diagnostics)``
--------------------------------------------------------------------------
readings     ``{"tokens" | "gpu" | "cpu": {"value", "observed_at", "quality",
             "reason"}}``. ``value`` is a number or None; ``observed_at`` is when
             the source was measured (never the time the snapshot was written).
             ``quality`` is one of QUALITIES and defaults to "ok" when there is a
             value, otherwise "unavailable". A missing entry is unavailable.
             ``reason`` is shown to the user: no paths, ids or raw content.
samples      subscription samples ``{"observed_at", "used_percent", "resets_at"}``.
config       None, or ``{"thresholds": {gauge_id: {"yellow": n, "red": n}}}``.
             Either bound may be given alone. Anything else raises ValueError.
diagnostics  optional ``{name: int}`` counts; non-integer entries are dropped.

Snapshot (``telemetry.json``), schema_version 1
-----------------------------------------------
schema_version  1
generated_at    ``now``. Says nothing about the age of any measurement.
diagnostics     the integer counts passed in.
gauges          object with the keys weekly, daily, tokens, gpu, cpu, session,
                controller, agents, fable, astra. The dashboard shows daily, weekly,
                tokens (burn rate), controller, agents, fable and astra.
limit_at        tokens only: when the weekly allowance runs out at this pace, or null.
count           controller and agents only: how many agents are running.

Every gauge has every key below; keys that do not apply are null.

value              number, or null unless quality is "ok".
unit               display unit.
status             "green" | "yellow" | "red" | "unknown" (always "unknown"
                   unless quality is "ok").
source             what the number was read from.
observed_at        source observation time, or null if there never was one.
reason             why quality is not "ok"; null when it is.
quality            "ok" | "warming" | "stale" | "unavailable" | "partial".
thresholds         effective ``{"yellow": n, "red": n}``; yellow and red are
                   inclusive lower bounds.
label              estimate or basis note, or null.
window_seconds     averaging window: daily 86400, tokens 3600.
coverage_seconds   daily only: seconds of history behind the rate (0 if none).
resets_at          weekly only: end of the current seven-day window.
projected_percent  weekly only: linear estimate of the percentage at reset.
basis              weekly only: "projected" or "observed", the number the lamp
                   was judged on; null when unknown.

Readers must age out on their own clock: treat a gauge as stale when
``now - observed_at > STALE_SECONDS``, and weekly and daily as unavailable once
``now >= gauges.weekly.resets_at``.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

SCHEMA_VERSION = 1
STALE_SECONDS = 900
DAY_SECONDS = 86400
MIN_COVERAGE_SECONDS = 1800
TOKEN_WINDOW_SECONDS = 3600
# A hardware or token reading may be taken just after the caller read ``now``.
CLOCK_SKEW_SECONDS = 5
WEEK_SECONDS = 7 * 86400
WORKING_HOURS = (7, 21)  # local clock, every day: the hours the allowance is paced over
BURN_WINDOW = 5 * 3600  # working time the burn rate looks back over
BURN_MIN = 3600  # the percentage is a whole number; a shorter span is noise
BURN_CEILING = 9.99

GAUGE_IDS = ("weekly", "daily", "tokens", "gpu", "cpu")
QUALITIES = ("ok", "warming", "stale", "unavailable", "partial")
TOKEN_COUNTERS = ("input_tokens", "output_tokens",
                  "cache_creation_input_tokens", "cache_read_input_tokens")

# (low, yellow, red): blue below low (under-using), green, yellow from yellow, red from red.
# weekly judges the percentage you are heading for at reset; daily and tokens judge a pace
# where 1.0 finishes the week with exactly nothing left.
DEFAULT_THRESHOLDS = {
    "weekly": (80, 100, 110),
    "daily": (0.8, 1.1, 1.25),
    "tokens": (0.8, 1.1, 1.25),  # red where the dial's red arc starts
    "gpu": (None, 60, 85),
    "cpu": (None, 60, 85),
    "session": (None, 65, 85),  # percent used: amber with 35% left, red with 15%
    "controller": (None, 1.0, 1.25),  # controller tokens over in-session tokens
    "agents": (None, 55, 80),  # brainpower of the models in use
    "fable": (None, 65, 85),  # percent used
    "astra": (None, 65, 85),
}

UNITS = {
    "weekly": "% of weekly allowance",
    "daily": "% of today's share",
    "tokens": "x sustainable pace",
    "gpu": "% busy",
    "cpu": "% busy",
    "session": "% of five-hour allowance",
    "controller": "x in-session tokens",
    "agents": "brainpower, 0 to 100",
    "fable": "% of Fable weekly allowance",
    "astra": "% of Codex weekly allowance",
}

SOURCES = {
    "weekly": "Claude status line, seven-day limit",
    "daily": "Claude status line, seven-day limit; working hours 7am to 9pm",
    "tokens": "Claude status line, seven-day limit; working hours 7am to 9pm",
    "gpu": "This Mac, IOAccelerator Device Utilization (busiest device)",
    "cpu": "This Mac, aggregate CPU user + system",
    "session": "Claude status line, five-hour limit",
    "controller": "Build controller database and Claude Code transcripts, last 24 hours",
    "agents": "Claude Code transcripts: model and effort over 15 minutes, agents over 3",
    "fable": "Claude Code /usage, Fable weekly limit",
    "astra": "Codex weekly limit, shared by all its models",
}

LABEL_PROJECTED = "lamp: where you end up at reset if this week's average pace continues"
LABEL_OBSERVED = "observed only; projection unavailable"


def _number(value) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _check_thresholds(yellow, red, low=None) -> None:
    if not (_number(yellow) and _number(red) and 0 <= yellow < red):
        raise ValueError(f"thresholds need finite 0 <= yellow < red, got {yellow!r}, {red!r}")
    if low is not None and not (_number(low) and 0 <= low <= yellow):
        raise ValueError(f"thresholds need finite 0 <= low <= yellow, got {low!r}")


def classify(value, yellow, red, low=None) -> str:
    """blue below ``low``, green below ``yellow``, yellow below ``red``, else red."""
    _check_thresholds(yellow, red, low)
    if not _number(value):
        return "unknown"
    if value >= red:
        return "red"
    if value >= yellow:
        return "yellow"
    return "blue" if low is not None and value < low else "green"


def effective_thresholds(config=None) -> dict:
    """``{gauge_id: {"yellow", "red"[, "low"]}}``: the defaults with ``config`` applied."""
    result = {g: {"yellow": y, "red": r} if low is None else {"low": low, "yellow": y, "red": r}
              for g, (low, y, r) in DEFAULT_THRESHOLDS.items()}
    if config is None:
        return result
    if not isinstance(config, dict) or set(config) - {"thresholds"}:
        raise ValueError("config must be an object whose only key is 'thresholds'")
    overrides = config.get("thresholds", {})
    if not isinstance(overrides, dict):
        raise ValueError("'thresholds' must be an object keyed by gauge id")
    for gauge, bounds in overrides.items():
        if gauge not in result:
            raise ValueError(f"unknown gauge {gauge!r}")
        if not isinstance(bounds, dict) or set(bounds) - {"low", "yellow", "red"}:
            raise ValueError(f"thresholds for {gauge} take only 'low', 'yellow' and 'red'")
        result[gauge].update(bounds)
        _check_thresholds(**result[gauge])
    return result


def red_zones(bounds, expected=1.0, top=100) -> list:
    """The stretches of a dial that mean too little (below low) or too much (from red).

    ``expected`` is where an on-pace needle would be now; bands are multiples of it.
    """
    zones = []
    low, red = bounds.get("low"), bounds["red"]
    if low:
        zones.append([0, min(low * expected, top)])
    if red * expected < top:
        zones.append([red * expected, top])
    return [[round(a, 3), round(b, 3)] for a, b in zones if b > a]


def working_seconds(start, end) -> float:
    """Seconds of ``(start, end)`` that fall inside working hours."""
    total, day = 0.0, datetime.fromtimestamp(start).date()
    while True:
        opens = datetime(day.year, day.month, day.day, WORKING_HOURS[0]).timestamp()
        if opens >= end:
            return total
        closes = opens + (WORKING_HOURS[1] - WORKING_HOURS[0]) * 3600
        total += max(0.0, min(end, closes) - max(start, opens))
        day += timedelta(days=1)


def after_working(start, seconds) -> float:
    """The moment ``seconds`` of working time have passed since ``start``."""
    day = datetime.fromtimestamp(start).date()
    while True:
        opens = datetime(day.year, day.month, day.day, WORKING_HOURS[0]).timestamp()
        closes = opens + (WORKING_HOURS[1] - WORKING_HOURS[0]) * 3600
        begin = max(start, opens)
        if closes - begin >= seconds:
            return begin + seconds
        seconds -= max(0.0, closes - begin)
        day += timedelta(days=1)


def day_opens(now) -> float:
    """When the working day that ``now`` belongs to began (yesterday's, before opening)."""
    day = datetime.fromtimestamp(now - WORKING_HOURS[0] * 3600).date()
    return datetime(day.year, day.month, day.day, WORKING_HOURS[0]).timestamp()


def _valid_sample(sample, now) -> bool:
    if not isinstance(sample, dict):
        return False
    seen, used, resets = (sample.get(k) for k in ("observed_at", "used_percent", "resets_at"))
    return (_number(seen) and _number(used) and _number(resets)
            and seen <= now and 0 <= used <= 100 and resets > seen)


def _subscription(samples, now) -> dict:
    """The three usage figures, the pace each lamp judges, and why any are missing."""
    out = {"weekly_percent": None, "projected_percent": None, "burn": None, "burn_basis": None,
           "today_percent": None, "today_pace": None, "today_reason": None,
           "today_gone": None, "week_gone": None,
           "observed_at": None, "resets_at": None, "coverage_seconds": 0, "limit_at": None,
           "quality": "unavailable", "reason": "no subscription reading captured yet"}
    ordered = sorted((s for s in samples or () if _valid_sample(s, now)),
                     key=lambda s: (s["observed_at"], s["resets_at"], s["used_percent"]))
    if not ordered:
        return out
    latest = ordered[-1]
    out["observed_at"] = latest["observed_at"]
    if latest["resets_at"] <= now:
        out["reason"] = "the weekly window has reset since the last reading"
        return out
    if now - latest["observed_at"] > STALE_SECONDS:
        out.update(quality="stale", reason="last subscription reading is over 15 minutes old",
                   resets_at=latest["resets_at"])
        return out
    used, resets, seen = latest["used_percent"], latest["resets_at"], latest["observed_at"]
    out.update(weekly_percent=used, resets_at=resets, quality="ok", reason=None)

    begins = resets - WEEK_SECONDS
    total = working_seconds(begins, resets)
    elapsed = working_seconds(begins, seen)
    remaining = max(total - elapsed, 1800)
    out["week_gone"] = elapsed / total
    if elapsed >= 3600:
        out["projected_percent"] = used * total / elapsed

    # Walk back while the window is the same and usage never decreased.
    window = [latest]
    for sample in reversed(ordered[:-1]):
        if sample["resets_at"] != resets or sample["used_percent"] > window[-1]["used_percent"]:
            break
        window.append(sample)

    # Burn rate: recent pace over the pace that would last exactly until reset.
    first = latest
    for sample in window[1:]:
        if working_seconds(sample["observed_at"], seen) > BURN_WINDOW:
            break
        first = sample
    span = working_seconds(first["observed_at"], seen)
    out["coverage_seconds"] = span
    pace = basis = None
    if span >= BURN_MIN:
        pace, basis = (used - first["used_percent"]) / span, "recent"
    elif elapsed >= 3600:
        pace, basis = used / elapsed, "since_reset"
    if used >= 100:
        out.update(burn=BURN_CEILING, burn_basis="exhausted", limit_at=seen)
    elif pace is not None:
        out.update(burn=min(pace / ((100 - used) / remaining), BURN_CEILING), burn_basis=basis)
        if out["burn"] > 1:  # at this pace the allowance runs out before the reset
            out["limit_at"] = after_working(seen, (100 - used) / pace)

    # Today: what has gone since the working day opened, over today's share of what was left.
    opens = day_opens(now)
    closes = opens + (WORKING_HOURS[1] - WORKING_HOURS[0]) * 3600
    start = max(opens, begins)
    if begins >= opens:
        baseline = 0
    else:
        before = [s for s in window if s["observed_at"] <= opens + 1800]
        baseline = before[0]["used_percent"] if before else None
    if baseline is None:
        out["today_reason"] = "needs a reading from the start of the day; counts from 7am tomorrow"
        return out
    today = working_seconds(start, min(closes, resets))
    share = (100 - baseline) * today / max(working_seconds(start, resets), 1)
    if share <= 0:
        out["today_reason"] = "no allowance or working time left to share out today"
        return out
    out["today_percent"] = (used - baseline) / share * 100
    gone = working_seconds(start, min(now, resets)) / today
    out["today_gone"] = max(gone, 1 / 7)
    out["today_pace"] = out["today_percent"] / 100 / out["today_gone"]
    return out


def subscription_metrics(samples, now) -> dict:
    """weekly_percent, projected_percent, burn and today_percent, each a number or None."""
    full = _subscription(samples, now)
    return {key: full[key] for key in ("weekly_percent", "projected_percent", "burn",
                                       "today_percent")}


def _epoch(value):
    if _number(value):
        return value
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return stamp.timestamp() if stamp.tzinfo else None


def _usage(record):
    """(message id, time, four counters) for a valid assistant usage record, else None."""
    if not isinstance(record, dict) or record.get("type") != "assistant":
        return None
    message = record.get("message")
    if not isinstance(message, dict):
        return None
    mid, usage, when = message.get("id"), message.get("usage"), _epoch(record.get("timestamp"))
    if not isinstance(mid, str) or not mid or not isinstance(usage, dict) or when is None:
        return None
    counts = [usage.get(name, 0) for name in TOKEN_COUNTERS]
    counts = [0 if c is None else c for c in counts]
    if not all(_number(c) and c >= 0 for c in counts):
        return None
    return mid, when, counts


def tokens_per_hour(records, now):
    """Tokens of the distinct messages first seen in ``(now - 3600, now]``."""
    seen: dict = {}
    for record in records:
        found = _usage(record)
        if found is None:
            continue
        mid, when, counts = found
        if mid in seen:
            first, highest = seen[mid]
            seen[mid] = (min(first, when), [max(a, b) for a, b in zip(highest, counts)])
        else:
            seen[mid] = (when, counts)
    return sum(sum(counts) for first, counts in seen.values()
               if now - TOKEN_WINDOW_SECONDS < first <= now)


def _gauge(gauge, bounds, **fields) -> dict:
    entry = {"value": None, "unit": UNITS[gauge], "status": "unknown", "source": SOURCES[gauge],
             "observed_at": None, "reason": None, "quality": "unavailable",
             "thresholds": bounds, "label": None, "window_seconds": None,
             "coverage_seconds": None, "resets_at": None, "projected_percent": None,
             "basis": None, "zones": None, "limit_at": None, "count": None}
    entry.update(fields)
    return entry


def _measured(gauge, bounds, reading, now) -> dict:
    """A hardware or token gauge from one source reading."""
    if not isinstance(reading, dict):
        return _gauge(gauge, bounds, reason="no reading from this source")
    value, seen = reading.get("value"), reading.get("observed_at")
    quality = reading.get("quality") or ("ok" if value is not None else "unavailable")
    reason = reading.get("reason")
    reason = reason[:200] if isinstance(reason, str) and reason else None
    if not (_number(seen) and seen <= now + CLOCK_SKEW_SECONDS):
        seen = None
    if quality not in QUALITIES:
        quality = "unavailable"
    if quality == "ok":
        if not (_number(value) and 0 <= value <= 100):
            quality, reason = "unavailable", reason or "source gave no valid measurement"
        elif seen is None:
            quality, reason = "unavailable", "measurement has no valid observation time"
        elif now - seen > STALE_SECONDS:
            quality, reason = "stale", "last measurement is over 15 minutes old"
    if quality != "ok":
        return _gauge(gauge, bounds, observed_at=seen, quality=quality,
                      reason=reason or f"source is {quality}")
    return _gauge(gauge, bounds, value=value, observed_at=seen, quality="ok",
                  status=classify(value, **bounds))


def _session(bounds, reading, now) -> dict:
    """The five-hour window: percent used and when it resets."""
    if not isinstance(reading, dict):
        return _gauge("session", bounds, reason="no five-hour reading captured yet")
    used, resets, seen = (reading.get(k) for k in ("used_percent", "resets_at", "observed_at"))
    if not (_number(used) and 0 <= used <= 100 and _number(resets) and _number(seen)
            and seen <= now + CLOCK_SKEW_SECONDS):
        return _gauge("session", bounds, reason="no valid five-hour reading")
    if resets <= now:
        return _gauge("session", bounds, observed_at=seen,
                      reason="the five-hour window has reset since the last reading")
    if now - seen > STALE_SECONDS:
        return _gauge("session", bounds, observed_at=seen, quality="stale", resets_at=resets,
                      reason="last five-hour reading is over 15 minutes old")
    return _gauge("session", bounds, value=used, observed_at=seen, quality="ok",
                  resets_at=resets, status=classify(used, **bounds))


def _weekly_limit(gauge, bounds, reading, now) -> dict:
    """A model's own weekly window: percent used and when it resets."""
    if not isinstance(reading, dict):
        return _gauge(gauge, bounds, reason="no usage reading yet")
    used, resets, seen = (reading.get(k) for k in ("used_percent", "resets_at", "observed_at"))
    if not (_number(used) and 0 <= used and _number(resets) and _number(seen)
            and seen <= now + CLOCK_SKEW_SECONDS):
        return _gauge(gauge, bounds, reason="no valid usage reading")
    used = min(used, 100)
    if resets <= now:
        return _gauge(gauge, bounds, observed_at=seen,
                      reason="the weekly window has reset since the last reading")
    if now - seen > STALE_SECONDS:
        return _gauge(gauge, bounds, observed_at=seen, quality="stale", resets_at=resets,
                      reason="last usage reading is over 15 minutes old")
    return _gauge(gauge, bounds, value=used, observed_at=seen, quality="ok",
                  resets_at=resets, status=classify(used, **bounds))


def _activity(gauge, bounds, reading, value, label, now) -> dict:
    """A gauge with a needle ``value`` and, from ``reading``, the count on its odometer."""
    if not isinstance(reading, dict):
        return _gauge(gauge, bounds, reason="no reading from this source")
    count, seen = reading.get("value"), reading.get("observed_at")
    if not (type(count) is int and count >= 0 and _number(seen) and _number(value)):
        return _gauge(gauge, bounds, reason=str(reading.get("reason") or "reading unavailable")[:200])
    if now - seen > STALE_SECONDS:
        return _gauge(gauge, bounds, observed_at=seen, quality="stale",
                      reason="last count is over 15 minutes old")
    value = round(value, 2)
    return _gauge(gauge, bounds, value=value, count=count, observed_at=seen, quality="ok",
                  status=classify(value, **bounds), label=label)


def _build_ratio(controller, session):
    """Controller tokens over in-session tokens, or None when either is unknown."""
    ours = controller.get("tokens") if isinstance(controller, dict) else None
    theirs = session.get("tokens") if isinstance(session, dict) else None
    if not (_number(ours) and _number(theirs)):
        return None
    return min(ours / theirs, BURN_CEILING) if theirs else (BURN_CEILING if ours else 0)


def assemble_snapshot(readings, samples, config, now, diagnostics=None) -> dict:
    """The whole ``telemetry.json`` object; see the module docstring."""
    if not _number(now):
        raise ValueError(f"now must be a finite number, got {now!r}")
    bounds = effective_thresholds(config)
    sub = _subscription(samples, now)
    common = {"observed_at": sub["observed_at"], "quality": sub["quality"], "reason": sub["reason"]}

    used, projected = sub["weekly_percent"], sub["projected_percent"]
    weekly = dict(common, value=used, resets_at=sub["resets_at"], projected_percent=projected)
    if used is not None:
        basis = "observed" if projected is None else "projected"
        weekly.update(
            basis=basis,
            label=LABEL_OBSERVED if projected is None else LABEL_PROJECTED,
            # An exhausted allowance is red whatever bands are configured.
            status="red" if used >= 100 else classify(
                used if projected is None else projected, **bounds["weekly"]))

    readings = readings if isinstance(readings, dict) else {}
    today = sub["today_percent"]
    daily = dict(common, value=today,
                 resets_at=None if sub["resets_at"] is None else min(day_opens(now) + DAY_SECONDS, sub["resets_at"]),
                 label="lamp: your pace so far today against today's share")
    if today is not None:
        daily["status"] = classify(sub["today_pace"], **bounds["daily"])
        daily["zones"] = red_zones(bounds["daily"], 100 * sub["today_gone"], 200)
    elif sub["quality"] == "ok":
        daily.update(quality="warming", reason=sub["today_reason"])

    burn = sub["burn"]
    looked = {"recent": "over the last few working hours", "since_reset": "averaged since reset",
              "exhausted": "allowance used up", None: ""}[sub["burn_basis"]]
    counted = readings.get("tokens")
    count = counted.get("value") if isinstance(counted, dict) and counted.get("quality") in (None, "ok") else None
    label = f"pace {looked}".strip()
    if _number(count):
        label += f"; {count / 1e6:.1f}M tokens in the last hour on this Mac"
    rate = dict(common, value=burn, resets_at=sub["resets_at"], label=label,
                window_seconds=BURN_WINDOW, coverage_seconds=sub["coverage_seconds"])
    if burn is not None:
        rate["status"] = classify(burn, **bounds["tokens"])
        rate["limit_at"] = sub["limit_at"]
        rate["zones"] = red_zones(bounds["tokens"], 1.0, 2)
    elif sub["quality"] == "ok":
        rate.update(quality="warming", reason="needs an hour of this week to judge a pace")

    if used is not None and sub["week_gone"] is not None:
        # The needle shows use so far; these are the bands on the projection, scaled back to now.
        week = bounds["weekly"]
        weekly["zones"] = red_zones({"low": week.get("low"), "red": week["red"]}, sub["week_gone"])

    gauges = {"weekly": _gauge("weekly", bounds["weekly"], **weekly),
              "daily": _gauge("daily", bounds["daily"], **daily),
              "tokens": _gauge("tokens", bounds["tokens"], **rate)}
    for gauge in ("gpu", "cpu"):
        gauges[gauge] = _measured(gauge, bounds[gauge], readings.get(gauge), now)
        if gauges[gauge]["quality"] == "ok":
            gauges[gauge]["zones"] = red_zones(bounds[gauge])
    gauges["session"] = _session(bounds["session"], readings.get("session"), now)
    controller, usage = readings.get("controller"), readings.get("usage")
    gauges["controller"] = _activity("controller", bounds["controller"], controller, _build_ratio(controller, usage),
                                     "controller tokens against in-session tokens, last 24 hours", now)
    brain = usage.get("brain") if isinstance(usage, dict) else None
    gauges["agents"] = _activity("agents", bounds["agents"], readings.get("agents"), brain,
                                 "model and thinking effort, weighted by output", now)
    for gauge in ("fable", "astra"):
        gauges[gauge] = _weekly_limit(gauge, bounds[gauge], readings.get(gauge), now)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now,
        "gauges": gauges,
        "diagnostics": {k: v for k, v in (diagnostics or {}).items()
                        if isinstance(k, str) and type(v) is int},
    }
