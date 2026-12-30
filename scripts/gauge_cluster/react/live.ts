// Reads the collector's telemetry.json. Statuses come from the file; this module can only
// downgrade them to "unknown" when a reading is invalid, too old or past its reset.
import { useEffect, useState } from "react";
import type { Snapshot, SnapshotGauge, SnapshotGaugeId, SnapshotQuality, SnapshotStatus } from "./snapshot";

export const URL_PATH = "telemetry.json";
export const PERIOD_MS = 60_000;
export const STALE_SECONDS = 900;
const HUNG_MS = 600_000; // a request this old is abandoned so polling can resume
const TICK_MS = 5_000;

export const IDS: SnapshotGaugeId[] = ["session", "weekly", "tokens", "controller", "agents", "fable", "astra"];
/** The first dial keeps its id but shows today's share, the file's "daily" gauge. */
const FILED: Partial<Record<SnapshotGaugeId, SnapshotGaugeId>> = { session: "daily" };
const STATUSES: SnapshotStatus[] = ["blue", "green", "yellow", "red", "unknown"];
const QUALITIES: SnapshotQuality[] = ["ok", "warming", "stale", "unavailable", "partial"];

export interface Telemetry {
  generatedAt: number;
  /** A gauge missing here was absent or invalid in the file. */
  gauges: Partial<Record<SnapshotGaugeId, SnapshotGauge>>;
  mode: "eco" | "boost" | null;
}

const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const optional = (v: unknown) => v === null || v === undefined || finite(v);
const record = (v: unknown): v is Record<string, unknown> => typeof v === "object" && v !== null && !Array.isArray(v);

function validGauge(id: SnapshotGaugeId, g: unknown): g is SnapshotGauge {
  if (!record(g) || !record(g.thresholds)) return false;
  const { yellow, red } = g.thresholds;
  if (!finite(yellow) || !finite(red) || yellow >= red) return false;
  if (typeof g.unit !== "string" || typeof g.source !== "string") return false;
  if (!STATUSES.includes(g.status as SnapshotStatus) || !QUALITIES.includes(g.quality as SnapshotQuality)) return false;
  if (![g.observed_at, g.resets_at, g.projected_percent, g.window_seconds, g.coverage_seconds, g.limit_at, g.count].every(optional)) return false;
  if (g.value === null) return true;
  // The burn rate is a ratio and agents can exceed capacity, so neither stops at 100.
  const max = id === "weekly" ? 100 : Infinity;
  return finite(g.value) && g.value >= 0 && g.value <= max;
}

/** Throws when the file as a whole is not a snapshot; a single bad gauge is only left out. */
export function parseSnapshot(data: unknown): Telemetry {
  if (!record(data) || data.schema_version !== 1 || !finite(data.generated_at) || !record(data.gauges))
    throw new Error("not a version 1 snapshot");
  const file = data as unknown as Snapshot;
  const gauges: Telemetry["gauges"] = {};
  for (const id of IDS) {
    const found = file.gauges[FILED[id] ?? id];
    if (validGauge(id, found)) gauges[id] = found;
  }
  const mode = file.mode === "eco" || file.mode === "boost" ? file.mode : null;
  return { generatedAt: file.generated_at, gauges, mode };
}

export interface Reading {
  value: number | null;
  status: SnapshotStatus;
  quality: SnapshotQuality;
  reason: string | null;
  /** Seconds since the source was measured. */
  age: number | null;
  gauge: SnapshotGauge | null;
}

const blank = (quality: SnapshotQuality, reason: string, gauge: SnapshotGauge | null, age: number | null): Reading =>
  ({ value: null, status: "unknown", quality, reason, age, gauge });

/** What one gauge may show at `now` (Unix seconds). */
export function read(data: Telemetry | null, id: SnapshotGaugeId, now: number, error: string | null): Reading {
  if (!data) return blank("unavailable", error ? `${URL_PATH}: ${error}` : `waiting for ${URL_PATH}`, null, null);
  const gauge = data.gauges[id];
  if (!gauge) return blank("unavailable", `${URL_PATH} has no valid ${id} reading`, null, null);
  const seen = gauge.observed_at ?? null;
  const age = seen === null ? null : Math.max(0, now - seen);
  const fileAge = now - data.generatedAt;
  if (gauge.quality !== "ok" || gauge.value === null)
    return blank(gauge.quality === "ok" ? "unavailable" : gauge.quality, gauge.reason ?? "no reading", gauge, age);
  if (seen === null || seen - now > STALE_SECONDS || data.generatedAt - now > STALE_SECONDS)
    return blank("unavailable", "reading has no usable timestamp", gauge, age);
  const reset = gauge.resets_at;
  if (finite(reset) && now >= reset) return blank("unavailable", "the weekly window has reset; waiting for a new reading", gauge, age);
  if (now - seen > STALE_SECONDS || fileAge > STALE_SECONDS)
    return blank("stale", `no update for over ${STALE_SECONDS / 60} minutes`, gauge, age);
  return { value: gauge.value, status: gauge.status, quality: "ok", reason: gauge.reason, age, gauge };
}

/** Fetches at once and then every three minutes, one request at a time, until unmounted. */
export function useTelemetry() {
  const [data, setData] = useState<Telemetry | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now() / 1000);
  useEffect(() => {
    let alive = true;
    let flight: AbortController | null = null;
    let hung = 0;
    const poll = async () => {
      if (flight) return;
      const request = (flight = new AbortController());
      hung = window.setTimeout(() => request.abort(), HUNG_MS);
      try {
        const response = await fetch(URL_PATH, { cache: "no-store", credentials: "same-origin", signal: request.signal });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const next = parseSnapshot(await response.json());
        if (alive) {
          setData(next);
          setError(null);
        }
      } catch (problem) {
        if (alive) setError(problem instanceof Error ? problem.message : String(problem));
      } finally {
        window.clearTimeout(hung);
        flight = null;
        if (alive) setNow(Date.now() / 1000);
      }
    };
    void poll();
    // The desktop widget says when it has flipped a switch.
    const asked = () => void poll();
    window.addEventListener("gauge-refresh", asked);
    const every = window.setInterval(() => void poll(), PERIOD_MS);
    const tick = window.setInterval(() => setNow(Date.now() / 1000), TICK_MS);
    return () => {
      alive = false;
      window.removeEventListener("gauge-refresh", asked);
      window.clearInterval(every);
      window.clearInterval(tick);
      window.clearTimeout(hung);
      flight?.abort();
    };
  }, []);
  return { data, error, now };
}
