"""The exported dashboard, rebuilt offline and driven in headless Chromium with a fake clock.

Scene and pictures are read from an existing export (GAUGE_EXPORT_SOURCE, else the bundled dashboard) and
copied into temporary directories; telemetry.json is served by a loopback server on a free port.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from scripts.gauge_cluster.build import node_modules

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "gauge_telemetry"
SOURCE = Path(os.environ.get("GAUGE_EXPORT_SOURCE") or ROOT / "dashboard")
NOW = 2_000_000_000  # the instant U1's fixtures were generated
IDS = ["session", "weekly", "tokens", "controller", "agents"]
LAMP = {"yellow": "amber", "blue": "amber"}  # the dial has three colours
SOURCE_OF = {"session": "daily"}  # the first dial draws today's share


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def at(snapshot: dict, later: float) -> dict:
    """The same snapshot measured `later` seconds after NOW."""
    moved = copy.deepcopy(snapshot)
    moved["generated_at"] += later
    for gauge in moved["gauges"].values():
        for key in ("observed_at", "resets_at"):
            if gauge[key] is not None:
                gauge[key] += later
    return moved


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tree(directory: Path) -> dict[str, str]:
    return {str(p.relative_to(directory)): digest(p) for p in sorted(directory.rglob("*")) if p.is_file()}


def rebundle(existing: Path, out: Path, root: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "scripts.gauge_cluster.build", "--rebundle", str(existing), str(out)],
                          cwd=root, capture_output=True, text=True, timeout=180)


@pytest.fixture(scope="module")
def export(tmp_path_factory) -> Path:
    """Built from a throwaway copy of the checkout, which is deleted before anything is served."""
    work = tmp_path_factory.mktemp("gauges")
    existing, checkout, out = work / "existing", work / "checkout", work / "export"
    for part in ("assets", "src"):
        shutil.copytree(SOURCE / part, existing / part)
    shutil.copytree(ROOT / "scripts", checkout / "scripts",
                    ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
    # The throwaway copy has no git link back to the installed modules, so hand it the ones this checkout resolves.
    (checkout / "node_modules").symlink_to(node_modules())
    before = tree(existing)
    done = rebundle(existing, out, checkout)
    assert done.returncode == 0, done.stderr
    assert tree(existing) == before
    shutil.rmtree(checkout)
    return out


class Site:
    """A static server whose telemetry.json the test controls."""

    def __init__(self, directory: Path):
        self.status, self.body = 404, ""
        self.requests: list[dict] = []
        self.release = threading.Event()
        self.release.set()
        site = self

        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.split("?")[0] != "/telemetry.json":
                    return super().do_GET()
                site.requests.append({k.lower(): v for k, v in self.headers.items()})
                site.release.wait(30)
                body = site.body.encode()
                self.send_response(site.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(directory)))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/index.html"

    def serve(self, snapshot, status: int = 200):
        self.status = status
        self.body = snapshot if isinstance(snapshot, str) else json.dumps(snapshot)

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site(export):
    server = Site(export)
    yield server
    server.close()


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser, site):
    # Still needles: under the fake clock the animation would run every frame of every skipped minute.
    context = browser.new_context(viewport={"width": 1280, "height": 1000}, reduced_motion="reduce")
    tab = context.new_page()
    tab.clock.install(time=NOW - 1)
    tab.clock.pause_at(NOW)
    origin = site.url.rsplit("/", 1)[0]
    tab.problems, tab.outside = [], []
    tab.on("pageerror", lambda error: tab.problems.append(str(error)))
    tab.on("console", lambda m: m.type == "error" and "telemetry.json" not in m.location.get("url", "")
           and tab.problems.append(f"{m.text} {m.location}"))
    tab.on("request", lambda r: r.url.startswith(origin) or tab.outside.append(r.url))
    yield tab
    assert not tab.problems
    assert not tab.outside
    context.close()


def meter(page, gauge):
    return page.locator(f"[data-gauge='{gauge}']")


def card(page, gauge):
    return page.locator(f"[data-card='{gauge}']")


def shows(page, gauge, status, text=None):
    expect(meter(page, gauge)).to_have_attribute("data-status", LAMP.get(status, status))
    expect(card(page, gauge)).to_have_attribute("data-status", LAMP.get(status, status))
    if text:
        expect(card(page, gauge).locator(".value")).to_have_text(text)


def needles(page, gauge):
    return meter(page, gauge).locator("[data-needle='needle']")


def turned(page, gauge):
    """The element that holds the needle at its angle."""
    return needles(page, gauge)


def counter(page, gauge, text):
    expect(meter(page, gauge).locator("[data-counter]")).to_have_attribute("data-counter", text)


def neutral(page, gauge, quality):
    shows(page, gauge, "unknown", quality)
    expect(card(page, gauge)).to_have_attribute("data-quality", quality)
    expect(needles(page, gauge)).to_have_count(0)
    assert meter(page, gauge).get_attribute("aria-valuenow") is None


def js(number) -> str:
    return str(int(number)) if number == int(number) else str(number)


@pytest.mark.parametrize("name", ["healthy", "under_using_busy_scanner", "projected_red_low_weekly"])
def test_lamp_shows_the_status_colour(site, page, name):
    snapshot = fixture(name)
    site.serve(snapshot)
    page.goto(site.url)
    for gauge in IDS:
        status = snapshot["gauges"][SOURCE_OF.get(gauge, gauge)]["status"]
        shows(page, gauge, status)
        expect(meter(page, gauge).locator("image[data-lamp]")).to_have_attribute("data-lamp", LAMP.get(status, status))
        expect(meter(page, gauge).locator("[data-glow]")).to_have_count(1)


def test_unknown_lamp_is_greyed(site, page):
    page.goto(site.url)  # nothing served: every gauge is unknown
    neutral(page, "agents", "unavailable")
    style = meter(page, "agents").locator("image[data-lamp='unknown']").get_attribute("style", timeout=1000)
    assert "grayscale" in style
    counter(page, "agents", "---")
    counter(page, "session", "--:--")


def life(page, gauge="weekly"):
    """The needle and lamp animation attributes over a few animation frames."""
    seen = []
    for _ in range(6):
        page.clock.run_for(100)
        seen.append(meter(page, gauge).evaluate("""g => [
            g.querySelector('[data-tremble]').getAttribute('transform'),
            g.querySelector('[data-glow]')?.getAttribute('opacity') ?? null]"""))
    return seen


@pytest.mark.parametrize("motion,moves", [("no-preference", True), ("reduce", False)])
def test_needle_trembles_unless_reduced_motion(site, page, motion, moves):
    page.emulate_media(reduced_motion=motion)
    site.serve(fixture("projected_red_low_weekly"))
    page.goto(site.url)
    shows(page, "weekly", "red")
    seen = life(page)
    needle, glow = ({frame[i] for frame in seen} for i in (0, 1))
    if moves:
        assert len(needle) > 1 and len(glow) > 1
        assert all(re.fullmatch(r"rotate\(-?\d+\.\d{3}\)", t) for t in needle)
    else:
        assert needle == {None} and len(glow) == 1


def test_packaged_live_updates(export, site, page, record_property):
    for name in ("index.html", "app.js", "src/scene.json"):
        record_property(f"sha256:{name}", digest(export / name))
    site.serve(fixture("healthy"))
    page.goto(site.url)
    expect(page.locator("main")).to_have_attribute("data-mode", "live")
    shows(page, "session", "green", "62.3% left")
    shows(page, "weekly", "green", "48% left")
    shows(page, "tokens", "green", "0.88x sustainable pace")
    shows(page, "controller", "green", "3 active builds, 0.50x in-session tokens")
    shows(page, "agents", "green", "brainpower 40 of 100, 2 agents running")
    minutes = int(fixture("healthy")["gauges"]["daily"]["resets_at"] - NOW) // 60
    for gauge, text in (("session", f"{minutes // 60:02d}:{minutes % 60:02d}"), ("weekly", "03D 00H"), ("tokens", "SAFE"),
                        ("controller", "003"), ("agents", "002")):
        counter(page, gauge, text)
    assert len(site.requests) == 1
    assert "no-cache" in site.requests[0].get("cache-control", "")
    expect(card(page, "tokens")).to_contain_text("pace over the last few working hours; 42.0M tokens in the last hour")
    expect(card(page, "tokens")).to_contain_text("lasts until reset")
    expect(card(page, "weekly")).to_contain_text("Resets in 3 d 0 h")
    expect(card(page, "weekly")).to_contain_text("by reset (estimate)")
    expect(card(page, "controller")).to_contain_text("Source age: 0 s")
    angle = lambda g: turned(page, g).get_attribute("style")
    before = {g: angle(g) for g in IDS}

    site.serve(at(fixture("projected_red_low_weekly"), 60))
    page.clock.run_for(60_000)
    shows(page, "weekly", "red", "58% left")
    shows(page, "tokens", "red", "8.69x sustainable pace")
    expect(card(page, "weekly")).to_contain_text("Projected 294% used by reset (estimate)")
    expect(card(page, "tokens")).to_contain_text("Weekly limit reached in")
    assert len(site.requests) == 2
    for gauge in ("weekly", "tokens"):
        assert angle(gauge) != before[gauge], gauge
    expect(meter(page, "weekly").locator("image[data-lamp='red']")).to_have_attribute("href", re.compile(r"^assets/lamp_weekly_red-\w+\.webp$"))
    assert meter(page, "weekly").get_attribute("aria-valuetext") == "58% left"

    # One request in flight: a held response is not joined by another on later periods.
    site.release.clear()
    with page.expect_request("**/telemetry.json"):
        page.clock.run_for(60_000)
    page.clock.run_for(360_000)
    page.wait_for_timeout(300)
    assert len(site.requests) == 3
    site.release.set()
    # Leaving live mode unmounts it: its timers stop asking.
    page.get_by_role("button", name="demo").click()
    page.clock.run_for(720_000)
    page.wait_for_timeout(300)
    assert len(site.requests) == 3


def test_packaged_stale_and_missing(site, page):
    page.goto(site.url)  # nothing served yet: 404
    for gauge in IDS:
        neutral(page, gauge, "unavailable")
    expect(page.locator(".refresh")).to_contain_text("HTTP 404")

    def refresh(body, status=200):
        site.serve(body, status)
        count = len(site.requests)
        with page.expect_response("**/telemetry.json"):
            page.clock.run_for(60_000)
        assert len(site.requests) == count + 1

    elapsed = lambda: page.evaluate("Date.now() / 1000") - NOW + 60
    healthy = fixture("healthy")
    refresh({"schema_version": 2, "gauges": {}})
    expect(page.locator(".refresh")).to_contain_text("not a version 1 snapshot")
    neutral(page, "agents", "unavailable")
    refresh("{ torn")
    neutral(page, "agents", "unavailable")

    broken = at(healthy, elapsed())
    del broken["gauges"]["controller"]
    broken["gauges"]["agents"]["value"] = 12345.5
    refresh(json.dumps(broken).replace("12345.5", "1e999"))  # parses as Infinity
    neutral(page, "controller", "unavailable")
    neutral(page, "agents", "unavailable")
    shows(page, "tokens", "green", "0.88x sustainable pace")

    refresh(at(healthy, elapsed()))
    shows(page, "agents", "green", "brainpower 40 of 100, 2 agents running")

    # Failing fetches: the last reading stays, then ages out past 900 s.
    for _ in range(14):
        refresh("", 500)
    shows(page, "agents", "green", "brainpower 40 of 100, 2 agents running")
    expect(page.locator(".refresh")).to_contain_text("HTTP 500")
    refresh("", 500)
    page.clock.run_for(10_000)
    for gauge in IDS:
        neutral(page, gauge, "stale")

    # A freshly written file cannot renew an old source observation.
    rewritten = at(healthy, elapsed() - 2000)
    rewritten["generated_at"] = NOW + elapsed()
    refresh(rewritten)
    neutral(page, "agents", "stale")
    neutral(page, "weekly", "stale")

    # Past its reset a quota is invalid; agent counts stay.
    expired = at(healthy, elapsed())
    for gauge in ("daily", "weekly", "tokens"):
        expired["gauges"][gauge]["resets_at"] = NOW + elapsed() - 1
    refresh(expired)
    for gauge in ("session", "weekly", "tokens"):
        neutral(page, gauge, "unavailable")
    shows(page, "agents", "green", "brainpower 40 of 100, 2 agents running")

    refresh(at(fixture("unavailable"), elapsed()))
    expect(card(page, "controller")).to_contain_text("no reading from this source")
    neutral(page, "controller", "unavailable")
    refresh(at(fixture("stale"), elapsed()))
    for gauge in IDS:
        neutral(page, gauge, "stale")


def test_packaged_demo_layout_and_overflow(export, site, page):
    site.serve(fixture("projected_red_low_weekly"))
    page.goto(site.url)
    shows(page, "tokens", "red", "8.69x sustainable pace")
    tokens = meter(page, "tokens")
    assert tokens.get_attribute("aria-valuetext") == "8.69x sustainable pace"
    assert tokens.get_attribute("aria-valuenow") == "2"  # the dial ends at 2; the text does not
    scene = json.loads((export / "src/scene.json").read_text())
    end = next(g for g in scene["gauges"] if g["id"] == "tokens")["anchors"][-1][1]
    style = turned(page, "tokens").get_attribute("style")
    assert float(re.search(r"rotate\((-?[\d.]+)deg\)", style).group(1)) == pytest.approx(end)
    expect(page.locator("input, select")).to_have_count(0)  # nothing in live mode sets a value or lamp
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

    page.get_by_role("button", name="demo").click()
    expect(page.locator(".demo")).to_contain_text("DEMO")
    for select in page.locator("select").all():
        select.select_option("red")
    for gauge in IDS:
        expect(meter(page, gauge)).to_have_attribute("data-status", "red")
    page.locator("input[type=range]").first.fill("10")
    expect(page.locator("output").first).to_have_text("10%")
    page.get_by_role("button", name="live").click()

    idle = fixture("measured_zero")
    idle["gauges"]["agents"].update(value=0, count=0)
    site.serve(at(idle, 60))
    page.clock.run_for(60_000)
    shows(page, "agents", "green", "brainpower 0 of 100, 0 agents running")
    expect(needles(page, "agents")).to_have_count(1)
    assert meter(page, "agents").get_attribute("aria-valuenow") == "0"


def test_offline_package_completeness(export, site, page, tmp_path, record_property):
    react = {p.name for p in (ROOT / "scripts/gauge_cluster/react").iterdir() if p.suffix in (".ts", ".tsx")}
    assert {"live.ts", "snapshot.ts"} <= react
    for name in react:
        assert digest(export / "src" / name) == digest(ROOT / "scripts/gauge_cluster/react" / name), name
    shipped = tree(export / "assets")
    for name, value in shipped.items():
        assert value == digest(SOURCE / "assets" / name), name  # the existing artwork, byte for byte
        record_property(f"sha256:assets/{name}", value)

    served = {}
    page.on("response", lambda r: served.__setitem__(r.url.rsplit("/", 1)[1], r.status))
    site.serve(fixture("projected_red_low_weekly"))
    page.goto(site.url, wait_until="networkidle")
    shows(page, "weekly", "red")
    referenced = page.locator("svg image").evaluate_all("all => all.map(i => i.getAttribute('href'))")
    scene = json.loads((export / "src/scene.json").read_text())
    every = {scene["face"]}
    every |= {art for toggle in scene["toggles"] for art in toggle["art"].values()}
    for gauge in scene["gauges"]:
        every |= {gauge["hub"]["art"], *gauge["lamp"]["art"].values()}
    assert set(shipped) == every
    assert {r.removeprefix("assets/") for r in referenced} <= every
    decoded = page.evaluate("""names => Promise.all(names.map(async n => {
        const image = new Image(); image.src = 'assets/' + n; await image.decode(); return image.width > 0; }))""",
                            sorted(every))
    assert all(decoded)
    assert set(served.values()) == {200}, served

    broken = tmp_path / "broken"
    shutil.copytree(export / "assets", broken / "assets")
    shutil.copytree(export / "src", broken / "src")
    (broken / "assets" / scene["face"]).unlink()
    for existing, message in ((broken, "missing assets, nothing was generated"), (tmp_path / "absent", "cannot read")):
        out = tmp_path / f"out-{existing.name}"
        done = rebundle(existing, out)
        assert done.returncode != 0 and message in done.stderr, done.stderr
        assert not out.exists()
    assert rebundle(export, export / "inside").returncode != 0

    # The offline path never reaches the picture build or any process but the bundler.
    probe = """
import subprocess, sys, socket
from pathlib import Path
from scripts.gauge_cluster import build
def refuse(*a, **k): raise SystemExit("forbidden call")
build.build = socket.socket.connect = refuse
real = subprocess.run
def run(cmd, **kw):
    assert Path(cmd[0]).name == "esbuild", cmd
    return real(cmd, **kw)
subprocess.run = run
build.rebundle(Path(sys.argv[1]), Path(sys.argv[2]))
"""
    done = subprocess.run([sys.executable, "-c", probe, str(export), str(tmp_path / "probed")], cwd=ROOT,
                          capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    assert tree(tmp_path / "probed" / "assets") == shipped


def test_lower_row_shows_what_is_left_and_the_switch_that_is_on(site, page):
    snapshot = fixture("healthy")
    site.serve(dict(snapshot, mode="boost"))
    page.goto(site.url)
    for gauge, left in (("fable", "99% left"), ("astra", "69% left")):
        expect(meter(page, gauge)).to_have_attribute("aria-valuetext", left)
        counter(page, gauge, "03D 00H")
    expect(page.locator("[data-toggle='boost']")).to_have_attribute("aria-checked", "true")
    expect(page.locator("[data-toggle='eco']")).to_have_attribute("aria-checked", "false")
    # No percentage is lettered on the dashboard itself.
    assert "%" not in page.locator("svg").text_content()

    site.serve(at(dict(snapshot, mode="eco"), 1))
    page.evaluate("window.dispatchEvent(new Event('gauge-refresh'))")
    expect(page.locator("[data-toggle='eco']")).to_have_attribute("aria-checked", "true")
