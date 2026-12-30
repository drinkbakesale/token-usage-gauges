# Token Usage Gauges

A macOS menu bar widget that shows how much of your Claude Code allowance remains, how quickly you're using it, and when it resets. The lower panel shows Fable and Codex usage limits. This standalone version includes the artwork and built dashboard from the SkeuoUI compiler project.

![Dashboard in demo mode with five dials, two usage bars and two switches](docs/dashboard.png)

## Try the dashboard

Open [dashboard/index.html](dashboard/index.html) from a local checkout in a browser and choose **demo**. Drag the sliders to move the needles. Demo values are fictional. The **live** view needs a running collector and a local server or the Mac app.

## Install the widget

Use a Mac with Python 3.11 or newer, Xcode Command Line Tools (`swiftc` and `codesign`), and Claude Code with an existing `~/.claude/settings.json`. Tested on macOS 15.5 with Python 3.11. The bundled dashboard needs no Node, pip packages, compiler checkout or image generation.

```sh
git clone https://github.com/drinkbakesale/token-usage-gauges.git
cd token-usage-gauges
python3 setup_widget.py --dry-run
python3 setup_widget.py
open "$HOME/Applications/Gauge Widget.app"
```

Setup builds and locally signs the app, copies the dashboard and collector into your home directory, and wraps Claude Code's `statusLine.command`. It keeps your existing command and passes its output through. Quit an earlier copy before installing an update. Running setup again preserves the last snapshot.

Start a fresh Claude Code session and let its status line refresh. The widget collects once a minute. **Control–Option–G** hides or shows the gauges. The ⏲ menu changes the size, enables launch at login, or quits the app and stops its collector.

## Connect the readings

| Reading | Source |
| --- | --- |
| Today, Weekly and Burn Rate | Claude Code's seven-day status line reading. Today estimates a share of the week using 7 am to 9 pm local working hours. A burn rate of 1× lasts to reset. |
| Builder / Session | The optional Agent Build Controller database at `~/.local/state/agent-build-controller/controller.sqlite` and Claude Code session logs over the last 24 hours. |
| Brainpower | An estimate based on recent Claude model and effort settings, weighted by output tokens. The counter shows recently active sessions and subagents. |
| Fable | The Fable-specific limit in Claude Code's usage cache, when available. |
| Astra | The primary rate-limit window returned by the signed-in Codex app server. Its duration depends on the account. |

The collector looks for `~/.local/bin/claude` and `~/.local/bin/codex`. For a CLI installed elsewhere, link its executable into that directory if the name is free. Sign in to each CLI you use. The collector asks the CLIs for usage every five minutes, which can contact Anthropic and OpenAI. It reads local session logs for counts. It keeps private state under `~/.local/state/gauge-telemetry` and writes aggregate readings to `~/.local/share/skeuoui-review/gauges/telemetry.json`.

An absent needle can mean a missing source, a reading older than 15 minutes, or too little history. Today may need the next 7 am baseline. A missing optional source leaves the other gauges working.

**ECO and BOOST change Claude settings.** In the Mac widget, ECO selects Sonnet with low effort and BOOST selects Opus with high effort for new sessions. Click the active switch again to restore the previous values. Browser switches are display-only.

## Remove the widget

Turn off any active ECO or BOOST switch and **Open at login**, then quit from the ⏲ menu. From this checkout, run

```sh
python3 -m scripts.gauge_cluster.install uninstall
```

This restores the earlier status line. Move `~/Applications/Gauge Widget.app` to the Trash. Private state and dashboard files remain so existing sessions can finish. See the [operating guide](docs/gauge-telemetry.md) for manual collection, paths, and troubleshooting.

## Rebuild and test on macOS

For development, install Node.js with npm and run the following from the repository root.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
npm ci
python -m scripts.gauge_cluster.build --rebundle dashboard dist
python -m pytest -q
```

The rebuild reads the bundled scene and artwork and writes a separate `dist/` directory. To ship UI changes, copy the rebuilt `dist/app.js` and `dist/index.html` into `dashboard/` together. The test suite uses temporary homes, synthetic telemetry and a loopback browser server.
