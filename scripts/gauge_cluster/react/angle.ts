export type Status = "green" | "amber" | "red";
/** "unknown" is the dark lamp of a reading that cannot be trusted. */
export type Lamp = Status | "unknown";

/** Needle angle for a value, following the printed ticks; values past either end stop there. */
export function angleFor(anchors: [number, number][], value: number): number {
  const v = Number.isFinite(value) ? value : anchors[0][0];
  if (v <= anchors[0][0]) return anchors[0][1];
  for (let i = 1; i < anchors.length; i++) {
    const [v1, a1] = anchors[i];
    const [v0, a0] = anchors[i - 1];
    if (v <= v1) return a0 + ((a1 - a0) * (v - v0)) / (v1 - v0);
  }
  return anchors[anchors.length - 1][1];
}
