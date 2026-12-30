import { useState } from "react";
import { createRoot } from "react-dom/client";
import { GaugeCluster, type BarId, type GaugeId, type Lamp, type Status } from "./GaugeCluster";
import { PERIOD_MS, read, useTelemetry, type Reading } from "./live";
import scene from "./scene.json";

const NAMES: Record<GaugeId, string> = {
  session: "Today's share of the week",
  weekly: "Weekly allowance",
  tokens: "Burn rate",
  controller: "Builder / Session",
  agents: "Brainpower",
};
const ORDER = scene.gauges.map((g) => g.id as GaugeId);
const each = <T,>(make: (id: GaugeId) => T) => Object.fromEntries(ORDER.map((id) => [id, make(id)])) as Record<GaugeId, T>;
const BARS = scene.bars.map((b) => b.id as BarId);
const ALL = <T,>(make: (id: GaugeId | BarId) => T) => Object.fromEntries([...ORDER, ...BARS].map((id) => [id, make(id)])) as Record<GaugeId | BarId, T>;
const fuel = (id: GaugeId | BarId) => id === "session" || id === "weekly" || id === "fable" || id === "astra";
const LAMPS: Record<Reading["status"], Lamp> = { green: "green", yellow: "amber", blue: "amber", red: "red", unknown: "unknown" };

const num = (v: number) => v.toLocaleString("en-US", { maximumFractionDigits: 1 });
const two = (v: number) => String(v).padStart(2, "0");

/** A countdown: hours and minutes, or days and hours from a day out. */
function clock(seconds: number): string {
  const minutes = Math.max(0, Math.floor(seconds / 60));
  return minutes < 1440 ? `${two(Math.floor(minutes / 60))}:${two(minutes % 60)}` : `${two(Math.floor(minutes / 1440))}D ${two(Math.floor((minutes % 1440) / 60))}H`;
}

function counter(id: GaugeId | BarId, r: Reading, now: number): string {
  if (id === "controller" || id === "agents") return r.value === null || r.gauge?.count == null ? "---" : String(Math.min(r.gauge.count, 999)).padStart(3, "0");
  const until = id === "tokens" ? r.gauge?.limit_at : r.gauge?.resets_at;
  if (r.value === null) return "--:--";
  // No limit time with a reading means this pace never reaches the limit before it resets.
  if (until == null) return id === "tokens" ? "SAFE" : "--:--";
  return clock(until - now);
}

/** What the needle shows: the two fuel gauges read what is left, not what is used. */
const needle = (id: GaugeId | BarId, v: number | null) => (v !== null && fuel(id) ? Math.max(0, 100 - v) : v);

function reading(id: GaugeId | BarId, r: Reading): string {
  if (r.value === null) return r.quality;
  if (fuel(id)) return r.value > 100 ? `${num(r.value - 100)}% over` : `${num(100 - r.value)}% left`;
  if (id === "tokens") return `${r.value.toFixed(2)}x sustainable pace`;
  if (id === "controller") return `${r.gauge?.count} active builds, ${r.value.toFixed(2)}x in-session tokens`;
  return `brainpower ${Math.round(r.value)} of 100, ${r.gauge?.count} agents running`;
}

function span(seconds: number): string {
  const s = Math.floor(seconds);
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} d ${Math.floor((s % 86400) / 3600)} h`;
}

function Card({ id, r, now }: { id: GaugeId; r: Reading; now: number }) {
  const g = r.gauge;
  return (
    <article data-card={id} data-quality={r.quality} data-status={LAMPS[r.status]}>
      <h2>{NAMES[id]}</h2>
      <p className="value">{reading(id, r)}</p>
      {r.reason && <p className="reason">{r.reason}</p>}
      {g?.label && <p>{g.label}</p>}
      {r.value !== null && g?.resets_at != null && <p>Resets in {span(g.resets_at - now)}</p>}
      {r.value !== null && id === "tokens" && <p>{g?.limit_at != null ? `Weekly limit reached in ${span(g.limit_at - now)} at this pace` : "At this pace the allowance lasts until reset"}</p>}
      {r.value !== null && id === "weekly" && g?.projected_percent != null && <p>Projected {num(g.projected_percent)}% used by reset (estimate)</p>}
      <p className="age">{r.age === null ? "Source age: never measured" : `Source age: ${span(r.age)}`}</p>
      {g && <p className="source">{g.source}</p>}
    </article>
  );
}

/** `?widget`: the dashboard alone on a see-through page, for the desktop overlay. */
const BARE = new URLSearchParams(location.search).has("widget");
if (BARE) document.documentElement.dataset.widget = "";

function Live() {
  const { data, error, now } = useTelemetry();
  const readings = ALL((id) => read(data, id, now, error));
  return (
    <>
      <GaugeCluster mode={data?.mode ?? null} values={ALL((id) => needle(id, readings[id].value))} status={each((id) => LAMPS[readings[id].status])}
        counters={ALL((id) => counter(id, readings[id], now))}
        texts={ALL((id) => `${reading(id, readings[id])}${readings[id].value === null && readings[id].reason ? `: ${readings[id].reason}` : ""}`)} />
      {!BARE && <>
      <p className="refresh" role="status">
        {error ? `Last refresh failed (${error}); older readings expire on their own.` : `Live readings, refreshed every ${PERIOD_MS / 1000} seconds.`}
      </p>
      <section className="cards">
        {ORDER.map((id) => <Card key={id} id={id} r={readings[id]} now={now} />)}
      </section>
      </>}
    </>
  );
}

const START = Object.fromEntries(scene.gauges.map((g) => [g.id, g.rest])) as Record<GaugeId, number>;
const DRAWN: Record<GaugeId, Lamp> = { session: "green", weekly: "amber", tokens: "amber", controller: "green", agents: "green" };
const COUNTS: Record<GaugeId, string> = { session: "02:43", weekly: "03D 14H", tokens: "01:47", controller: "002", agents: "002" };

function Demo() {
  const [values, setValues] = useState(START);
  const [lamps, setLamps] = useState(DRAWN);
  return (
    <>
      <p className="demo" role="status">DEMO: made-up values set by hand, not measurements.</p>
      <GaugeCluster mode="eco" values={{ ...values, fable: 75, astra: 25 }} status={lamps} counters={{ ...COUNTS, fable: "02:43", astra: "04:18" }} />
      <nav>
        <button onClick={() => { setValues(START); setLamps(DRAWN); }}>as drawn</button>
      </nav>
      <section>
        {scene.gauges.map((g) => {
          const id = g.id as GaugeId;
          return (
            <fieldset key={id}>
              <legend>{g.label}</legend>
              <input type="range" aria-label={`${g.label} value`} min={0} max={g.max} step={g.max / 100} value={values[id]}
                onChange={(e) => setValues({ ...values, [id]: Number(e.target.value) })} />
              <output>{id === "tokens" ? `${values[id].toFixed(2)}x` : `${Math.round(values[id])}%`}</output>
              <select aria-label={`${g.label} lamp`} value={lamps[id]} onChange={(e) => setLamps({ ...lamps, [id]: e.target.value as Status })}>
                {["green", "amber", "red", "unknown"].map((m) => <option key={m}>{m}</option>)}
              </select>
            </fieldset>
          );
        })}
      </section>
    </>
  );
}

function App() {
  const [demo, setDemo] = useState(false); // never remembered: a reload is always live
  return (
    <main data-mode={demo ? "demo" : "live"}>
      <nav>
        <button aria-pressed={!demo} onClick={() => setDemo(false)}>live</button>
        <button aria-pressed={demo} onClick={() => setDemo(true)}>demo</button>
      </nav>
      {demo ? <Demo /> : <Live />}
    </main>
  );
}

createRoot(document.getElementById("root")!).render(BARE ? <Live /> : <App />);
