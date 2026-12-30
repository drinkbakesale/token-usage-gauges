# Token Usage Gauges

A macOS menu bar widget that shows how much of your Claude Code allowance remains, how quickly you're using it, and when it resets. The lower panel shows Fable and Codex usage limits. This standalone version includes the artwork and built dashboard from the SkeuoUI compiler project.

![Dashboard in demo mode with five dials, two usage bars and two switches](docs/dashboard.png)

## Install the widget

1. **[Download Gauge Widget for Mac](https://github.com/drinkbakesale/token-usage-gauges/releases/latest/download/Gauge-Widget-macOS.zip)**. Unzip it, move **Gauge Widget** to Applications and open it. Quit an older copy first.
2. Choose **Claude Code**, **Codex**, or both. If needed, use **Install** for the provider’s instructions or **Sign in** to open its login flow in Terminal. Return to the wizard and click **Check again**.
3. Leave **Open Gauge Widget when I log in** checked for automatic startup, or turn it off. Choose **Connect and check**, review the live readings, then choose **Show gauges**.

The download includes the runtime and dashboard for Apple silicon and Intel Macs running macOS 14 or newer. The app is locally signed and has no Apple notarization. If macOS blocks it, verify the source and review [Apple’s guidance for downloaded apps](https://support.apple.com/en-us/102445). Repository access is required for this private download.

![First launch with both tools signed in, using simulated accounts](docs/setup.png)

The wizard checks for the [Claude Code](https://code.claude.com/docs/en/quickstart) and [Codex](https://developers.openai.com/codex/cli/) command-line tools on this Mac. Desktop apps alone may leave a tool marked **Install**. Sign in directly with the provider. The wizard asks for no API keys and saves only the connected tool names in its connection file.

**Control–Option–G** hides or shows the dashboard. The ⏲ menu changes the size and startup setting. Choose **Set Up Gauges…** there to change accounts or check readings again. Quitting stops the widget’s collector.

## Try the dashboard without connecting

Open `dashboard/index.html` from a local checkout in a browser and choose **demo**. The sliders use fictional values. The live view needs a running collector and the Mac app or a local server.

## Connect the readings

| Reading | Source |
| --- | --- |
| Today, Weekly and Burn Rate | Claude Code's seven-day status line reading. Today estimates a share of the week using 7 am to 9 pm local working hours. A burn rate of 1× lasts to reset. |
| Builder / Session | The optional Agent Build Controller database at `~/.local/state/agent-build-controller/controller.sqlite` and Claude Code session logs over the last 24 hours. |
| Brainpower | An estimate based on recent Claude model and effort settings, weighted by output tokens. The counter shows recently active sessions and subagents. |
| Fable | The Fable-specific limit in Claude Code's usage cache, when available. |
| Astra | The primary rate-limit window returned by the signed-in Codex app server. Its duration depends on the account. |

The wizard looks in `~/.local/bin`, the standard Homebrew locations, `~/.npm-global/bin`, Volta, Bun and nvm. It checks the selected limits through the CLIs every five minutes, which can contact Anthropic and OpenAI. The local readings refresh every minute.

Connecting Claude Code wraps `statusLine.command` in `~/.claude/settings.json`, creating the file if necessary. It keeps any existing command, reads local session logs for counts and checks for a recent all-models weekly usage reading. If weekly usage is missing, start a fresh Claude Code session and let its status line refresh. Connecting only Codex skips Claude settings and logs. Only the Astra bar draws from Codex.

Private state lives in `~/.local/state/gauge-telemetry`. The current aggregate readings go to `~/.local/share/skeuoui-review/gauges/telemetry.json`.

An absent needle can mean a missing source, a reading older than 15 minutes, or too little history. Today may need the next 7 am baseline. A missing optional source leaves the other gauges working.

**ECO and BOOST change Claude settings.** In the Mac widget, ECO selects Sonnet with low effort and BOOST selects Opus with high effort for new sessions. Click the active switch again to restore the previous values. Browser switches are display-only.

## Remove the widget

From the ⏲ menu, choose **Set Up Gauges… → Disconnect…**. This restores the prior Claude status line and active ECO or BOOST settings, stops monitoring, and requests removal from login items. It leaves the provider accounts signed in. Move the app to the Trash. Private history stays on disk so existing sessions can finish. See the [operating guide](docs/gauge-telemetry.md) for paths and manual setup.

## Build from source

With Python 3.11+ and Xcode Command Line Tools installed, double-click **Set Up Gauges.command** in a checkout. It builds the widget in `~/Applications` and opens the wizard. Alternatively run `python3 setup_widget.py` and open the app. Only this source edition depends on the local Python installation.

For a standalone ZIP, use a clean virtual environment based on a universal2 Python.org interpreter with its license file. The release build used Python 3.13.5 and PyInstaller 6.22.3.

```sh
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install pyinstaller==6.22.3
scripts/gauge_cluster/widget/package.sh
```

The output is `dist/Gauge-Widget-macOS.zip`.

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
