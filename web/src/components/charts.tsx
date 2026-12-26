/**
 * Chart primitives drawn by hand in HTML and SVG: thin marks, one hue for magnitude, grey
 * for context, a hover and focus tooltip on every mark, and a table view behind every chart.
 * Nothing here knows about PeopleOS data; the dashboard passes rows in.
 */
import { useId, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { cn } from "../lib/cn";

export type Cell = string | number;
export interface LegendItem { label: string; swatch: "bar" | "soft" | "dot" | "ring" | "tick" | "muted" }

const SWATCH_STYLE: Record<LegendItem["swatch"], { className: string; style?: React.CSSProperties }> = {
  bar: { className: "h-2.5 w-4 rounded-[2px]", style: { background: "var(--viz-1)" } },
  soft: { className: "h-2.5 w-4 rounded-[2px]", style: { background: "var(--viz-1-soft)" } },
  muted: { className: "h-2.5 w-4 rounded-[2px]", style: { background: "var(--viz-muted)" } },
  dot: { className: "size-2.5 rounded-full", style: { background: "var(--viz-1-strong)" } },
  ring: { className: "size-2.5 rounded-full border-2", style: { borderColor: "var(--viz-muted-strong)", background: "var(--color-surface)" } },
  tick: { className: "h-3 w-0.5", style: { background: "var(--viz-muted-strong)" } },
};

export function Legend({ items }: { items: LegendItem[] }) {
  if (items.length < 2) return null;
  return (
    <ul className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-ink-2" aria-label="Legend">
      {items.map((it) => (
        <li key={it.label} className="flex items-center gap-1.5">
          <span aria-hidden className={cn("inline-block shrink-0", SWATCH_STYLE[it.swatch].className)} style={SWATCH_STYLE[it.swatch].style} />
          {it.label}
        </li>
      ))}
    </ul>
  );
}

export function TableView({ columns, rows, caption }: { columns: string[]; rows: Cell[][]; caption: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse text-sm">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr className="text-left text-xs uppercase tracking-wider text-ink-3">
            {columns.map((c, i) => <th key={c} scope="col" className={cn("border-b border-line px-2 py-1.5 font-semibold", i > 0 && "text-right")}>{c}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-line last:border-b-0">
              {r.map((v, j) => <td key={j} className={cn("px-2 py-1.5", j > 0 && "num text-right")}>{v}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export interface ChartFrameProps {
  title: string;
  subtitle?: ReactNode;
  legend?: LegendItem[];
  table: { columns: string[]; rows: Cell[][] };
  note?: ReactNode;
  badge?: ReactNode;
  children: ReactNode;
  className?: string;
  faded?: boolean;
}

/** A figure with a title, a legend when there are two or more series, and a table view twin. */
export function ChartFrame({ title, subtitle, legend, table, note, badge, children, className, faded }: ChartFrameProps) {
  const [view, setView] = useState<"chart" | "table">("chart");
  const id = useId();
  return (
    <figure className={cn("surface flex flex-col gap-3 p-5 transition-opacity", faded && "opacity-60", className)} aria-labelledby={id}>
      <figcaption className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h3 id={id} className="text-base font-semibold leading-tight">{title}</h3>
            {badge}
          </div>
          {subtitle && <p className="mt-0.5 text-xs text-ink-3">{subtitle}</p>}
        </div>
        <div role="group" aria-label="Chart or table" className="flex shrink-0 overflow-hidden rounded-md border border-line text-xs">
          {(["chart", "table"] as const).map((v) => (
            <button key={v} type="button" onClick={() => setView(v)} aria-pressed={view === v} className={cn("px-2 py-1 capitalize transition-colors", view === v ? "bg-surface-2 font-semibold text-ink" : "text-ink-3 hover:text-ink")}>
              {v}
            </button>
          ))}
        </div>
      </figcaption>
      {view === "chart" && legend && <Legend items={legend} />}
      {view === "chart" ? children : <TableView columns={table.columns} rows={table.rows} caption={title} />}
      {note && <p className="text-[11px] leading-snug text-ink-3">{note}</p>}
    </figure>
  );
}

/** The tooltip host: a relative box; `Tip` floats inside it at pointer coordinates. */
export function Tip({ x, y, width, children }: { x: number; y: number; width: number; children: ReactNode }) {
  const flip = x > width * 0.6;
  return (
    <div role="tooltip" className="pointer-events-none absolute z-10 min-w-[8rem] rounded-md border border-line bg-surface px-2.5 py-2 text-xs shadow-[var(--shadow-pop)]" style={{ left: flip ? x - 12 : x + 12, top: Math.max(0, y - 8), transform: flip ? "translateX(-100%)" : undefined }}>
      {children}
    </div>
  );
}

export function TipRow({ label, value, swatch }: { label: string; value: string; swatch?: LegendItem["swatch"] }) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="flex items-center gap-1.5 text-ink-3">
        {swatch && <span aria-hidden className={cn("inline-block shrink-0", SWATCH_STYLE[swatch].className)} style={SWATCH_STYLE[swatch].style} />}
        {label}
      </span>
      <strong className="num text-ink">{value}</strong>
    </div>
  );
}

function useHover<T>() {
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ item: T; x: number; y: number } | null>(null);
  const at = (item: T) => (e: PointerEvent<HTMLElement>) => {
    const r = ref.current?.getBoundingClientRect();
    if (!r) return;
    setHover({ item, x: e.clientX - r.left, y: e.clientY - r.top });
  };
  const focus = (item: T) => (e: { currentTarget: HTMLElement }) => {
    const r = ref.current?.getBoundingClientRect();
    const t = e.currentTarget.getBoundingClientRect();
    if (!r) return;
    setHover({ item, x: t.left - r.left + t.width / 2, y: t.top - r.top });
  };
  return { ref, hover, at, focus, clear: () => setHover(null), width: ref.current?.clientWidth ?? 600 };
}

export interface BarRow { label: string; value: number; hint?: string }

/** Ranked horizontal bars, one hue, value at the tip. Part-to-whole or magnitude. */
export function BarList({ rows, format, max }: { rows: BarRow[]; format: (v: number) => string; max?: number }) {
  const h = useHover<BarRow>();
  const top = max ?? Math.max(1e-9, ...rows.map((r) => r.value));
  return (
    <div ref={h.ref} className="relative flex flex-col gap-1.5" onPointerLeave={h.clear}>
      {rows.map((r) => (
        <div key={r.label} tabIndex={0} onPointerMove={h.at(r)} onFocus={h.focus(r)} onBlur={h.clear} className="grid grid-cols-[minmax(6rem,28%)_1fr_auto] items-center gap-3 rounded-sm py-0.5 outline-none focus-visible:ring-2 focus-visible:ring-focus">
          <span className="truncate text-sm text-ink-2" title={r.label}>{r.label}</span>
          <span className="relative h-4" aria-hidden>
            {r.value > 0 && <span className="absolute inset-y-0 left-0 rounded-r-[4px] transition-[width,opacity] duration-300" style={{ width: `${Math.max(0.5, (r.value / top) * 100)}%`, background: "var(--viz-1)", opacity: h.hover && h.hover.item !== r ? 0.55 : 1 }} />}
          </span>
          <span className="num text-sm text-ink">{format(r.value)}</span>
        </div>
      ))}
      {!rows.length && <p className="text-sm text-ink-3">No rows in this window.</p>}
      {h.hover && <Tip x={h.hover.x} y={h.hover.y} width={h.width}><div className="mb-1 font-semibold">{h.hover.item.label}</div><TipRow label="value" value={format(h.hover.item.value)} swatch="bar" />{h.hover.item.hint && <div className="mt-1 text-ink-3">{h.hover.item.hint}</div>}</Tip>}
    </div>
  );
}

export interface MeterRow { label: string; value: number; hint?: string }

/** A ratio per row against its own whole: name, bar on a same-ramp track, figure. */
export function MeterList({ rows, format = (v) => `${Math.round(v * 100)}%` }: { rows: MeterRow[]; format?: (v: number) => string }) {
  const h = useHover<MeterRow>();
  return (
    <div ref={h.ref} className="relative flex flex-col gap-1.5" onPointerLeave={h.clear}>
      {rows.map((r) => (
        <div key={r.label} tabIndex={0} onPointerMove={h.at(r)} onFocus={h.focus(r)} onBlur={h.clear} className="grid grid-cols-[minmax(6rem,28%)_1fr_auto] items-center gap-3 rounded-sm py-0.5 outline-none focus-visible:ring-2 focus-visible:ring-focus">
          <span className="truncate text-sm text-ink-2">{r.label}</span>
          <span className="relative h-2.5 overflow-hidden rounded-full" style={{ background: "var(--viz-track)" }} aria-hidden>
            <span className="absolute inset-y-0 left-0 rounded-full transition-[width] duration-300" style={{ width: `${Math.min(100, Math.max(0, r.value * 100))}%`, background: "var(--viz-1)" }} />
          </span>
          <span className="num text-sm text-ink">{format(r.value)}</span>
        </div>
      ))}
      {!rows.length && <p className="text-sm text-ink-3">No completed runs in this window.</p>}
      {h.hover && <Tip x={h.hover.x} y={h.hover.y} width={h.width}><div className="mb-1 font-semibold">{h.hover.item.label}</div><TipRow label="share" value={format(h.hover.item.value)} swatch="bar" />{h.hover.item.hint && <div className="mt-1 text-ink-3">{h.hover.item.hint}</div>}</Tip>}
    </div>
  );
}

export interface RangeRow { label: string; median: number; mean: number; p95: number; n: number }

/** Median, mean and p95 per row on one scale: the p95 as a soft bar, the mean a tick, the median a dot. */
export function RangeBars({ rows, format }: { rows: RangeRow[]; format: (v: number) => string }) {
  const h = useHover<RangeRow>();
  const top = Math.max(1e-9, ...rows.map((r) => r.p95));
  const pct = (v: number) => `${Math.min(100, (v / top) * 100)}%`;
  return (
    <div ref={h.ref} className="relative flex flex-col gap-1.5" onPointerLeave={h.clear}>
      {rows.map((r) => (
        <div key={r.label} tabIndex={0} onPointerMove={h.at(r)} onFocus={h.focus(r)} onBlur={h.clear} className="grid grid-cols-[minmax(6rem,28%)_1fr_auto] items-center gap-3 rounded-sm py-0.5 outline-none focus-visible:ring-2 focus-visible:ring-focus">
          <span className="truncate text-sm text-ink-2">{r.label}</span>
          <span className="relative h-5" aria-hidden>
            {r.p95 > 0 && <span className="absolute left-0 top-1/2 h-2.5 -translate-y-1/2 rounded-r-[4px]" style={{ width: pct(r.p95), background: "var(--viz-1-soft)" }} />}
            <span className="absolute top-1/2 h-4 w-0.5 -translate-y-1/2" style={{ left: pct(r.mean), background: "var(--viz-muted-strong)" }} />
            <span className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-surface" style={{ left: pct(r.median), background: "var(--viz-1-strong)" }} />
          </span>
          <span className="num text-sm text-ink">{r.n ? format(r.median) : "–"}</span>
        </div>
      ))}
      {!rows.length && <p className="text-sm text-ink-3">No completed runs in this window.</p>}
      {h.hover && (
        <Tip x={h.hover.x} y={h.hover.y} width={h.width}>
          <div className="mb-1 font-semibold">{h.hover.item.label}</div>
          <TipRow label="median" value={format(h.hover.item.median)} swatch="dot" />
          <TipRow label="mean" value={format(h.hover.item.mean)} swatch="tick" />
          <TipRow label="p95" value={format(h.hover.item.p95)} swatch="soft" />
          <div className="mt-1 text-ink-3">{h.hover.item.n} completed runs</div>
        </Tip>
      )}
    </div>
  );
}

export interface DumbbellRow { label: string; measured: number; modelled: number; n: number }

/** Modelled against measured per row: a grey connector, a hollow ring for the estimate, a filled dot for the measurement. */
export function Dumbbell({ rows, format }: { rows: DumbbellRow[]; format: (v: number) => string }) {
  const h = useHover<DumbbellRow>();
  const top = Math.max(1e-9, ...rows.flatMap((r) => [r.measured, r.modelled]));
  const pct = (v: number) => Math.min(100, (v / top) * 100);
  return (
    <div ref={h.ref} className="relative flex flex-col gap-1.5" onPointerLeave={h.clear}>
      {rows.map((r) => (
        <div key={r.label} tabIndex={0} onPointerMove={h.at(r)} onFocus={h.focus(r)} onBlur={h.clear} className="grid grid-cols-[minmax(6rem,28%)_1fr_auto] items-center gap-3 rounded-sm py-0.5 outline-none focus-visible:ring-2 focus-visible:ring-focus">
          <span className="truncate text-sm text-ink-2">{r.label}</span>
          <span className="relative h-5" aria-hidden>
            <span className="absolute top-1/2 h-0.5 -translate-y-1/2" style={{ left: `${Math.min(pct(r.measured), pct(r.modelled))}%`, width: `${Math.abs(pct(r.measured) - pct(r.modelled))}%`, background: "var(--viz-muted)" }} />
            <span className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2" style={{ left: `${pct(r.modelled)}%`, borderColor: "var(--viz-muted-strong)", background: "var(--color-surface)" }} />
            <span className="absolute top-1/2 size-3 -translate-x-1/2 -translate-y-1/2 rounded-full ring-2 ring-surface" style={{ left: `${pct(r.measured)}%`, background: "var(--viz-1)" }} />
          </span>
          <span className="num text-sm text-ink">{r.n ? format(r.measured) : "–"}</span>
        </div>
      ))}
      {h.hover && (
        <Tip x={h.hover.x} y={h.hover.y} width={h.width}>
          <div className="mb-1 font-semibold">{h.hover.item.label}</div>
          <TipRow label="measured" value={h.hover.item.n ? format(h.hover.item.measured) : "no runs"} swatch="dot" />
          <TipRow label="modelled" value={format(h.hover.item.modelled)} swatch="ring" />
          {h.hover.item.n > 0 && <div className="mt-1 text-ink-3">{h.hover.item.measured <= h.hover.item.modelled ? "measured at or under the estimate" : "measured above the estimate"}</div>}
        </Tip>
      )}
    </div>
  );
}

export interface ColumnPoint { x: string; total: number; completed: number }

const W = 640;
const H = 200;
const PAD = { l: 36, r: 8, t: 10, b: 24 };

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const m = v / p;
  const n = m <= 1 ? 1 : m <= 2 ? 2 : m <= 5 ? 5 : 10;
  return n * p;
}

/** Thin columns over time: completed runs in the hue, the rest in grey above a 2px gap. A crosshair finds the day. */
export function Columns({ points, format = (v) => String(v) }: { points: ColumnPoint[]; format?: (v: number) => string }) {
  const ref = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState<{ i: number; px: number; py: number } | null>(null);
  const n = points.length;
  const plotW = W - PAD.l - PAD.r;
  const plotH = H - PAD.t - PAD.b;
  const yMax = niceMax(Math.max(1, ...points.map((p) => p.total)));
  const slot = n ? plotW / n : plotW;
  const bw = Math.min(24, Math.max(3, slot * 0.7));
  const y = (v: number) => PAD.t + plotH - (v / yMax) * plotH;
  const ticks = [0, yMax / 2, yMax];
  const labelEvery = Math.max(1, Math.ceil(n / 6));
  const onMove = (e: PointerEvent<SVGRectElement>) => {
    const r = ref.current?.getBoundingClientRect();
    if (!r || !n) return;
    const sx = ((e.clientX - r.left) / r.width) * W;
    const i = Math.min(n - 1, Math.max(0, Math.floor((sx - PAD.l) / slot)));
    setHover({ i, px: e.clientX - r.left, py: e.clientY - r.top });
  };
  const onKey = (e: KeyboardEvent<SVGSVGElement>) => {
    if (!n) return;
    const cur = hover?.i ?? -1;
    const next = e.key === "ArrowRight" ? Math.min(n - 1, cur + 1) : e.key === "ArrowLeft" ? Math.max(0, cur - 1) : null;
    if (next === null) return;
    e.preventDefault();
    const r = ref.current?.getBoundingClientRect();
    const scale = r ? r.width / W : 1;
    setHover({ i: next, px: (PAD.l + next * slot + slot / 2) * scale, py: PAD.t * scale });
  };
  return (
    <div ref={ref} className="relative" onPointerLeave={() => setHover(null)}>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label="Runs per day" tabIndex={0} onKeyDown={onKey} onBlur={() => setHover(null)} className="block select-none outline-none focus-visible:ring-2 focus-visible:ring-focus">
        {ticks.map((t) => (
          <g key={t}>
            <line x1={PAD.l} x2={W - PAD.r} y1={y(t)} y2={y(t)} stroke={t === 0 ? "var(--viz-axis)" : "var(--viz-grid)"} strokeWidth={1} shapeRendering="crispEdges" />
            <text x={PAD.l - 6} y={y(t)} textAnchor="end" dominantBaseline="middle" fontSize={10} fill="var(--color-ink-3)" fontFamily="var(--font-mono)">{format(t)}</text>
          </g>
        ))}
        {points.map((p, i) => {
          const x = PAD.l + i * slot + (slot - bw) / 2;
          const dim = hover && hover.i !== i ? 0.55 : 1;
          const rest = Math.max(0, p.total - p.completed);
          const yc = y(p.completed);
          const hc = y(0) - yc;
          const yr = y(p.total);
          const hr = Math.max(0, yc - yr - (p.completed > 0 ? 2 : 0));
          return (
            <g key={p.x} opacity={dim}>
              {p.completed > 0 && <path d={roundedTop(x, yc, bw, hc, Math.min(4, hc))} fill="var(--viz-1)" />}
              {rest > 0 && hr > 0 && <path d={roundedTop(x, yr, bw, hr, Math.min(4, hr))} fill="var(--viz-muted)" />}
            </g>
          );
        })}
        {points.map((p, i) => (i % labelEvery === 0 || i === n - 1) && (
          <text key={`l${p.x}`} x={PAD.l + i * slot + slot / 2} y={H - 6} textAnchor="middle" fontSize={10} fill="var(--color-ink-3)" fontFamily="var(--font-mono)">{p.x.slice(5)}</text>
        ))}
        {hover && <line x1={PAD.l + hover.i * slot + slot / 2} x2={PAD.l + hover.i * slot + slot / 2} y1={PAD.t} y2={y(0)} stroke="var(--color-ink-3)" strokeWidth={1} shapeRendering="crispEdges" />}
        <rect x={PAD.l} y={PAD.t} width={plotW} height={plotH} fill="transparent" onPointerMove={onMove} />
      </svg>
      {!n && <p className="absolute inset-0 grid place-items-center text-sm text-ink-3">No runs in this window.</p>}
      {hover && points[hover.i] && (
        <Tip x={hover.px} y={hover.py} width={ref.current?.clientWidth ?? 600}>
          <div className="mb-1 font-semibold">{points[hover.i].x}</div>
          <TipRow label="completed" value={format(points[hover.i].completed)} swatch="bar" />
          <TipRow label="still open or failed" value={format(Math.max(0, points[hover.i].total - points[hover.i].completed))} swatch="muted" />
        </Tip>
      )}
    </div>
  );
}

function roundedTop(x: number, y: number, w: number, h: number, r: number): string {
  if (h <= 0) return "";
  const rr = Math.min(r, w / 2, h);
  return `M${x},${y + h} V${y + rr} Q${x},${y} ${x + rr},${y} H${x + w - rr} Q${x + w},${y} ${x + w},${y + rr} V${y + h} Z`;
}
