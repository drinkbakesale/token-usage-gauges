// Types of telemetry.json. Keys are documented in ../telemetry.py, which computes every status.

export type SnapshotGaugeId = "weekly" | "daily" | "tokens" | "gpu" | "cpu" | "session" | "controller" | "agents" | "fable" | "astra";
export type SnapshotStatus = "blue" | "green" | "yellow" | "red" | "unknown";
export type SnapshotQuality = "ok" | "warming" | "stale" | "unavailable" | "partial";

export interface SnapshotGauge {
  value: number | null;
  unit: string;
  status: SnapshotStatus;
  source: string;
  observed_at: number | null;
  reason: string | null;
  quality: SnapshotQuality;
  thresholds: { low?: number; yellow: number; red: number };
  label: string | null;
  window_seconds: number | null;
  coverage_seconds: number | null;
  resets_at: number | null;
  projected_percent: number | null;
  basis: "projected" | "observed" | null;
  /** Stretches of the dial, in the value's own unit, that mean too little or too much. */
  zones?: [number, number][] | null;
  limit_at?: number | null;
  count?: number | null;
}

export interface Snapshot {
  schema_version: 1;
  generated_at: number;
  gauges: Record<SnapshotGaugeId, SnapshotGauge>;
  diagnostics: Record<string, number>;
  /** The ECO or BOOST switch that is on. */
  mode?: "eco" | "boost" | null;
}
