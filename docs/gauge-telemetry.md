# Gauge telemetry operating guide

For the desktop app, follow the [widget setup](../README.md#install-the-widget). The manual commands below are for running the collector independently. Use one collector per state directory.

The widget reads a local dashboard and snapshot from disk. The collector checks account limits through the installed Claude Code and Codex CLIs every five minutes. Those requests can reach Anthropic and OpenAI.

```
Claude status line ─> statusline_wrapper.py ─> subscription.json ┐
~/.claude/projects/**/*.jsonl ───────────────────────────────────┤ collector ─> <out>/telemetry.json ─> page
top, ioreg ──────────────────────────────────────────────────────┘
```

## Dashboard gauges

The prebuilt page uses the artwork and scene in `dashboard/`.

| Dial | Needle | Window below the hub |
|---|---|---|
| Today | what is left of today's share of the week | time to the next 7am |
| Weekly | seven-day allowance left | time to reset |
| Burn rate | pace over the pace that lasts exactly to the reset | time until the weekly limit, `SAFE` if it lasts |
| Builder / Session | build-controller tokens ÷ in-session tokens, last 24 hours | active builds |
| Brainpower | strength of the models in use, 0 to 100 | agents running |

Below the dials:

| Part | Shows |
|---|---|
| FABLE bar | what is left of the Fable weekly limit; time to its reset |
| ASTRA bar | remaining primary Codex allowance and time to reset |
| ECO switch | up: new Claude Code sessions use `model: sonnet`, `effortLevel: low` |
| BOOST switch | up: new Claude Code sessions use `model: opus`, `effortLevel: high` |

The switches work in the desktop widget only (in a browser they just show the
state). They edit `model` and `effortLevel` in `~/.claude/settings.json`, one
switch at a time, and put your previous values back when flipped off. Running
sessions, and sessions started with `--model`, are not affected.

A dial with no trustworthy reading has no needle and a dark lamp. The snapshot
still carries `session` (five-hour limit), `gpu` and `cpu`; the page does not
show them.

## Paths

| What | Default | Option |
|---|---|---|
| Settings changed | `<home>/.claude/settings.json` | `--home` (default `~`) |
| Private state and installed runtime (mode 0700) | `<home>/.local/state/gauge-telemetry` | `--state-dir` |
| Served directory | `<home>/.local/share/skeuoui-review/gauges` | `--out-dir` |
| Interpreter | the one running the installer, symlinks resolved | `--python` |

Run the commands below from a checkout of the repository.

## Install the capture only

```bash
python3 -m scripts.gauge_cluster.install install --dry-run   # shows the change, writes nothing
python3 -m scripts.gauge_cluster.install install
```

It copies the runtime to `<state>/app`, so the checkout may be deleted
afterwards, and changes only `statusLine.command`. The previous command is kept
inside the new one and in `<state>/install.json`; its output, errors, exit
status, input and environment are passed through. Other settings and
`statusLine` options keep their values (the file is re-written with 2-space
indentation). Hook scripts are not touched. Running it again is safe and does
not nest wrappers.

It prints `start_command`. It does not start the collector.

It refuses (exit 2) if the settings file is missing or malformed, and (exit 3)
if `statusLine.command` was changed by someone else since installation, or the
file changes while being updated. A project-level or `settings.local.json`
status line overrides the user one; in that project nothing is captured.

## Start a manual collector

Take `start_command` from the install output. With default paths:

```bash
STATE="$HOME/.local/state/gauge-telemetry"
PY="$(python3 -c 'import os,sys;print(os.path.realpath(sys._base_executable))')"
PYTHONPATH="$STATE/app" nohup "$PY" -m gauge_telemetry.collector \
  --state-dir "$STATE" --out-dir "$HOME/.local/share/skeuoui-review/gauges" \
  --claude-home "$HOME/.claude" >>"$STATE/collector.log" 2>&1 &
echo $! >"$STATE/collector.pid"
```

Add `--once` (and drop `nohup`, `&`) for a single collection. `--period`
defaults to 60 seconds; less than 60 is rejected. Only one collector can use a
state directory. Nothing restarts it after a reboot; run the command again.

## Stop a manual collector

```bash
kill "$(cat "$HOME/.local/state/gauge-telemetry/collector.pid")"
```

It exits after the collection in progress. The page turns stale within 15
minutes.

## Remove the capture

```bash
python3 -m scripts.gauge_cluster.install uninstall --dry-run
python3 -m scripts.gauge_cluster.install uninstall
```

Stop the collector first. Uninstall restores the previous `statusLine.command`
(or removes the entry it added). If you changed the command since installing, it
changes nothing, exits 3 and prints the earlier command so you can merge by
hand. `<state>` is left in place, so a session still holding the wrapper command
keeps working; delete it once no session does.

## Browser view

The widget loads its dashboard directly from the app bundle. To see the same readings in a browser, run the following from a checkout while the widget is running. The temporary directory holds a copy of the page and a link to the latest snapshot.

```sh
VIEW="$(mktemp -d)"
cp -R dashboard/assets dashboard/app.js dashboard/index.html "$VIEW/"
ln -s "$HOME/.local/share/skeuoui-review/gauges/telemetry.json" "$VIEW/telemetry.json"
python3 -m http.server 8765 --bind 127.0.0.1 --directory "$VIEW"
```

Open [the live dashboard](http://127.0.0.1:8765/) to see reading details. Press Control-C to stop serving. Keep the private state directory outside the web root.

## What each gauge means

The table describes the raw snapshot. Today and Weekly needles display the remaining share, calculated as 100 minus the raw value with a floor of zero.

The allowance is paced over working hours from 7:00 to 21:00 local time, every day.
"Working time" below counts only those hours.

| Gauge (`id`) | Snapshot value | Dial | Lamp judges | Blue | Green | Yellow | Red |
|---|---|---|---|---|---|---|---|
| Weekly (`weekly`) | percent of the seven-day allowance used | 0 to 100 | projection at reset, % | < 80 | 80 to < 100 | 100 to < 110 | ≥ 110, or 100 already used |
| Today (`daily`) | used since 7am, as % of today's share | 0 to 200 | pace so far today | < 0.8 | 0.8 to < 1.1 | 1.1 to < 1.25 | ≥ 1.25 |
| Usage rate (`tokens`) | recent pace ÷ sustainable pace | 0 to 2 | the needle's value | < 0.8 | 0.8 to < 1.1 | 1.1 to < 1.25 | ≥ 1.25 |
| GPU | Device Utilization %, busiest device | 0 to 100 | the value | | < 60 | 60 to < 85 | ≥ 85 |
| CPU | user + system percent of the whole machine | 0 to 100 | the value | | < 60 | 60 to < 85 | ≥ 85 |
| Builder / Session (`controller`) | controller tokens ÷ in-session tokens | 0 to 2 | the value | | < 1.0 | 1.0 to < 1.25 | ≥ 1.25 |
| Brainpower (`agents`) | score from 0 to 100 | 0 to 100 | the value | | < 55 | 55 to < 80 | ≥ 80 |

Brainpower scores each reply of the last 15 minutes by model (Haiku 10, Sonnet
40, Opus 70, Fable 90) plus effort (low −10, high +5, xhigh and max +10),
clamped to 0 to 100 and averaged weighted by output tokens; 0 when there are
none. In-session tokens come from the Claude Code transcripts under
`~/.claude/projects`, skipping the folders that are not interactive work.

The browser cards distinguish blue (underuse) from yellow (caution). Both light an amber lamp. Red and green have their own lamps.

A pace of 1.0 finishes the week with exactly nothing left. Readings used below
are those of the current window in which the percentage never decreased.

- Weekly projection: `used × working time in the window ÷ working time elapsed`,
  that is, the average pace since reset carried to the end. Until an hour of
  working time has elapsed there is no projection; the lamp judges the observed
  percentage and says so.
- Usage rate: `recent pace ÷ ((100 − used) ÷ working time left)`. The recent
  pace is `(latest % − first %) ÷ working time between them`, where `first` is
  the oldest reading within the last 5 working hours. It needs 1 hour of working
  time; with less, the average since reset (`used ÷ elapsed`) is used, and in
  the first working hour of a window the gauge is "warming". The value is capped
  at 9.99, and is 9.99 once the allowance is used up. Working time left is taken
  as at least 30 minutes.
- Today: `(used − baseline) ÷ share × 100`, where `baseline` is the last reading
  no later than 7:30 (0 if the window began today) and
  `share = (100 − baseline) × working time today ÷ working time from 7am to
  reset`. Before 7am it is still the previous day. With no such reading the
  gauge is "warming" until the next day.
- Pace so far today: `today % ÷ 100 ÷ fraction of today's working time gone`
  (that fraction is taken as at least 1/7, the first two hours).

Red stretches on each dial (`zones` in `telemetry.json`, in the needle's unit)
mark too little and too much. Usage rate, GPU and CPU: the bands themselves.
Today: the bands scaled to where an on-pace needle would be now. Weekly: the
projection bands scaled by the fraction of the week gone.

The needles tremble and lit lamps glimmer; both are still when the system asks
for reduced motion.

Tokens processed on this Mac in the last hour (`input + output + cache creation
+ cache read`, once per message id, the highest value of each counter) are still
scanned, but only appear in the usage-rate label. A partial or failed scan leaves
the number out; it does not change the gauge's quality.

Change bands with `--config bands.json` on the start command:

```json
{"thresholds": {"tokens": {"low": 0.7, "red": 1.5}, "cpu": {"red": 90}}}
```

Bands must be finite, `0 <= low <= yellow < red`; otherwise the collector does
not start. A value beyond the dial leaves the needle at the end; the text shows
the number.

A gauge without a trustworthy value is neutral ("unavailable", "warming" or
"stale"; "partial" for a hardware source that says so), never zero or green.

## Limitations

- The weekly allowance comes from the newest valid Claude Code seven-day status line or fresh all-models weekly usage cache. When neither is current, the weekly, today and usage-rate gauges go stale after 15 minutes.
- The capture time is not proof that Claude's servers recalculated then. With
  several sessions open, one may report an older, lower figure. A session
  repeating its own old figure is ignored, but a lower figure seen for the first
  time restarts the history behind the usage rate and today's baseline.
- No daily quota is published; today's share and the projection are linear
  estimates that assume the fixed 7:00 to 21:00 working day.
- Tokens cover this Mac only, not other devices, and are not billing.
- First run: the token scan reads "partial" until every log directory has been visited.
  Large histories may need many collection cycles.
- A walk that stops part way through a folder resumes there at the next
  collection. Deleting or adding many files in that folder meanwhile can make it
  re-read part of the folder.
- Afterwards the macOS change journal (FSEvents) names every session log that
  changed, including resumed old sessions and changes made while the collector
  was stopped, so those are read at the next collection.
- If that history cannot cover the gap (dropped events, a reset journal, or a
  replay longer than 5 seconds), the token scan reads "partial" until a new walk of the
  whole tree finishes. On a volume without the journal, a tree too large to walk
  in one collection stays "partial".
- The journal is Apple's record, normally complete but not guaranteed. It records
  a file when written and closed, as Claude Code does for each log line.
- A status line run with no `__CF_USER_TEXT_ENCODING` variable (not the case in
  a normal macOS login) receives one that macOS adds.

## Privacy and budgets

- The wrapper stores the five-hour and seven-day percentages, reset time, capture time and
  hashed session ids. No transcript is read by the wrapper.
- The collector state holds log file paths, offsets, hashed message ids, times,
  token counts and the change-journal position, in `<state>` (0700, files 0600). No prompt or message text
  is stored. `telemetry.json` has no paths, ids or account data.
- For the incremental one-hour token scan, each collection processes at most 2,000 names listed from folders and 2,000 files or
  folders examined, including within one very large folder; 16 MiB of log bodies, 1 MiB per line (longer lines are
  skipped and counted). Unchanged files are not re-read by that scan. The separate 24-hour usage and active-agent readers enumerate session paths independently.
- `top` and `ioreg` each have a 5-second limit and no retry. No sudo.
- History: at most 8 days, one reading per minute.
