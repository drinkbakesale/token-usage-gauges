import { useEffect, useRef } from "react";
import scene from "./scene.json";
import { angleFor, type Lamp, type Status } from "./angle";

export type { Lamp, Status };
export type GaugeId = "session" | "weekly" | "tokens" | "controller" | "agents";
/** The two bar gauges below the dials; their needle is the percentage left. */
export type BarId = "fable" | "astra";

export interface GaugeClusterProps {
  /** Percent left for session and weekly; burn rate (0-3) for tokens; percent of agent capacity (0-150) for the rest. */
  values: Record<GaugeId | BarId, number | null>;
  status: Record<GaugeId, Lamp>;
  /** What each odometer window reads. */
  counters: Record<GaugeId | BarId, string>;
  /** Accessible reading of each value; it keeps numbers that run past the printed scale. */
  texts?: Partial<Record<GaugeId | BarId, string>>;
  /** The switch that is up. */
  mode: "eco" | "boost" | null;
  assetBase?: string;
}

const EASE = "cubic-bezier(.3,1.35,.5,1)";
const GLOW: Record<Status, string> = { green: "#4dff5a", amber: "#ffb02e", red: "#ff4a32" };
// Digit height as a share of the font size. Placed by baseline: "central" sits these condensed faces high.
const CAP = 0.71;
const FONT = "'DIN Condensed', 'Roboto Condensed', 'Arial Narrow', sans-serif";

/**
 * Life in the instruments: each needle trembles like a lightly damped spring knocked about at
 * random, and each lit lamp glimmers. Still for readers who ask for reduced motion.
 */
function useLife(root: React.RefObject<SVGSVGElement | null>) {
  useEffect(() => {
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const springs = scene.gauges.map(() => ({ angle: 0, speed: 0, flare: 0, phase: Math.random() * 100 }));
    let frame = 0;
    let last = performance.now();
    const step = (now: number) => {
      const dt = Math.max(0, Math.min((now - last) / 1000, 0.05)); // the first frame can predate `last`
      last = now;
      scene.gauges.forEach((gauge, i) => {
        const s = springs[i];
        // 2.4 Hz, lightly damped; the kicks give about a quarter of a degree of irregular travel.
        s.speed += (-227 * s.angle - 7 * s.speed) * dt + (Math.random() - 0.5) * 46 * Math.sqrt(dt);
        if (Math.random() < dt * 0.35) s.speed += (Math.random() - 0.5) * 7; // the odd bump in the road
        s.angle += s.speed * dt;
        const group = root.current?.querySelector(`[data-gauge="${gauge.id}"]`);
        group?.querySelectorAll("[data-tremble]").forEach((n) => n.setAttribute("transform", `rotate(${s.angle.toFixed(3)})`));
        s.flare = Math.max(0, s.flare - dt * 3) + (Math.random() < dt * 0.5 ? 0.1 : 0);
        const p = now / 1000 + s.phase;
        const glow = 0.42 + 0.053 * Math.sin(p * 1.7) + 0.027 * Math.sin(p * 4.3) + 0.02 * Math.sin(p * 11.1) + s.flare;
        group?.querySelector("[data-glow]")?.setAttribute("opacity", Math.min(1, glow).toFixed(3));
      });
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [root]);
}

/** Cream odometer drums, one per character. */
function Counter({ box, text }: { box: number[]; text: string }) {
  const [x0, y0, x1, y1] = box;
  const cell = (x1 - x0) / text.length;
  const height = y1 - y0;
  return (
    <g data-counter={text}>
      <rect x={x0 - 2} y={y0 - 2} width={x1 - x0 + 4} height={height + 4} rx={3} fill="#0d0c0a" />
      {Array.from(text, (char, i) => (
        <g key={i}>
          <rect x={x0 + i * cell + 0.5} y={y0} width={cell - 1} height={height} rx={1.5} fill="url(#drum)" />
          <text x={x0 + (i + 0.5) * cell} y={y0 + height / 2 + height * 1.05 * CAP / 2} textAnchor="middle" fontFamily={FONT} fontWeight={700} fontSize={height * 1.05} fill="#17130f">{char}</text>
        </g>
      ))}
    </g>
  );
}

export function GaugeCluster({ values, status, counters, texts, mode, assetBase = "assets/" }: GaugeClusterProps) {
  const [x, y, width, height] = scene.box;
  const root = useRef<SVGSVGElement>(null);
  useLife(root);
  return (
    <svg ref={root} viewBox={scene.box.join(" ")} style={{ width: "100%", display: "block" }} role="group" aria-label="Usage dashboard">
      <defs>
        <linearGradient id="drum" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#8d8069" />
          <stop offset="0.35" stopColor="#e8dcc0" />
          <stop offset="0.65" stopColor="#e3d6b8" />
          <stop offset="1" stopColor="#86785f" />
        </linearGradient>
        {(Object.keys(GLOW) as Status[]).map((colour) => (
          <radialGradient key={colour} id={`glow-${colour}`}>
            <stop offset="0" stopColor={GLOW[colour]} stopOpacity={0.9} />
            <stop offset="0.35" stopColor={GLOW[colour]} stopOpacity={0.45} />
            <stop offset="1" stopColor={GLOW[colour]} stopOpacity={0} />
          </radialGradient>
        ))}
      </defs>
      <image href={assetBase + scene.face} x={x} y={y} width={width} height={height} />
      {scene.gauges.map((gauge) => {
        const id = gauge.id as GaugeId;
        const value = values[id];
        const lit = status[id];
        const [px, py] = gauge.pivot;
        const angle = value === null ? 0 : angleFor(gauge.anchors as [number, number][], value);
        const long = gauge.length;
        const [hx, hy, hw, hh] = gauge.hub.box;
        const [lx, ly, lw, lh] = gauge.lamp.box;
        const needle = (dx: number, dy: number, shadow: boolean) => (
          <g data-needle={shadow ? "shadow" : "needle"} style={{ transform: `translate(${px + dx}px, ${py + dy}px) rotate(${angle}deg)`, transition: `transform .7s ${EASE}` }}>
            <g data-tremble>
              <path d={`M-5,8 L-1,${-long} L1,${-long} L5,8 Z`} fill={shadow ? "#000" : "#e3200f"} opacity={shadow ? 0.45 : 1} />
              {!shadow && <path d={`M-1.6,0 L-0.3,${-long + 6} L0.6,0 Z`} fill="#ff6a50" />}
            </g>
          </g>
        );
        return (
          <g key={id} data-gauge={id} data-status={lit} role="meter" aria-label={`${gauge.label}, ${lit}`} aria-valuemin={0} aria-valuemax={gauge.max} aria-valuenow={value === null ? undefined : Math.min(value, gauge.max)} aria-valuetext={texts?.[id] ?? (value === null ? "unavailable" : String(value))}>
            {/* No needle without a reading: one resting at zero would read as a measured zero. */}
            {value !== null && needle(3, 5, true)}
            {value !== null && needle(0, 0, false)}
            <image href={assetBase + gauge.hub.art} x={hx} y={hy} width={hw} height={hh} />
            <Counter box={gauge.counter} text={counters[id]} />
            <image data-lamp={lit} href={assetBase + gauge.lamp.art[lit === "unknown" ? "amber" : lit]} x={lx} y={ly} width={lw} height={lh} style={lit === "unknown" ? { filter: "grayscale(1) brightness(.55)" } : undefined} />
            {lit !== "unknown" && <circle data-glow cx={lx + lw / 2} cy={ly + lh / 2} r={lw * 0.7} fill={`url(#glow-${lit})`} opacity={0.45} style={{ mixBlendMode: "screen", pointerEvents: "none" }} />}
          </g>
        );
      })}
      {scene.bars.map((bar) => {
        const id = bar.id as BarId;
        const value = values[id];
        const [top, bottom] = bar.span;
        const at = value === null ? 0 : angleFor(bar.anchors as [number, number][], value);
        return (
          <g key={id} data-gauge={id} role="meter" aria-label={bar.label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={value === null ? undefined : value} aria-valuetext={texts?.[id] ?? (value === null ? "unavailable" : String(value))}>
            {value !== null && (
              <g data-needle="needle" style={{ transform: `translate(${at}px, ${top}px)`, transition: `transform .7s ${EASE}` }}>
                <rect x={0} y={3} width={5} height={bottom - top} rx={2} fill="#000" opacity={0.45} />
                <rect x={-3} y={0} width={6} height={bottom - top} rx={2} fill="#e3200f" />
                <rect x={-1.4} y={2} width={1.6} height={bottom - top - 4} fill="#ff6a50" />
              </g>
            )}
            <Counter box={bar.counter} text={counters[id]} />
          </g>
        );
      })}
      {scene.toggles.map((toggle) => {
        const [tx, ty, tw, th] = toggle.box;
        const on = mode === toggle.id;
        return (
          <image key={toggle.id} data-toggle={toggle.id} role="switch" aria-checked={on} aria-label={toggle.id} href={assetBase + toggle.art[on ? "up" : "down"]} x={tx} y={ty} width={tw} height={th} />
        );
      })}
    </svg>
  );
}
