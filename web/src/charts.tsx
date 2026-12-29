import { type KeyboardEvent, type PointerEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { type ChartData, formatTick, formatValue, type Series, ticks } from "./chart-data";

export const HEIGHT = 230;
const TOP = 10;
const BOTTOM = 26;
const RIGHT = 14;
const BAR = 24;
const GAP = 2;

/** A bar with rounded corners only at the end away from the baseline. */
function barPath(x: number, width: number, base: number, end: number, round = true): string {
  const r = round ? Math.min(4, width / 2, Math.abs(end - base)) : 0;
  const to = end < base ? r : -r;
  return `M${x},${base}V${end + to}Q${x},${end} ${x + r},${end}H${x + width - r}Q${x + width},${end} ${x + width},${end + to}V${base}Z`;
}

/** The width of an element, also when it changes. */
export function useWidth() {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    const watcher = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    watcher.observe(box.current!);
    return () => watcher.disconnect();
  }, []);
  return { box, width };
}

export function Legend({ series }: { series: Pick<Series, "name" | "slot">[] }) {
  return (
    <ul className="legend">
      {series.map((s) => (
        <li key={s.name}>
          <span className={`key s${s.slot}`} /> {s.name}
        </li>
      ))}
    </ul>
  );
}

/** What is under the pointer, on the side with the most room. */
export function Tip({ x, y = 8, width, children }: { x: number; y?: number; width: number; children: ReactNode }) {
  return (
    <div
      className="plot-tip"
      role="status"
      style={{ top: y, ...(x > width / 2 ? { right: width - x + 12 } : { left: x + 12 }) }}
    >
      {children}
    </div>
  );
}

type Kind = "bar" | "stacked" | "line" | "area" | "combo";
const NAMES: Record<Kind, string> = {
  bar: "Bar chart",
  stacked: "Stacked bar chart",
  line: "Line chart",
  area: "Area chart",
  combo: "Bar and line chart",
};

/** Where each value begins and ends when the series stand on each other. Values under 0 go down. */
function stack(series: Series[], count: number): [number, number][][] {
  const up = Array(count).fill(0);
  const down = Array(count).fill(0);
  return series.map((s) =>
    s.values.map((value, i) => {
      const side = (value ?? 0) < 0 ? down : up;
      const from = side[i];
      side[i] += value ?? 0;
      return [from, side[i]];
    }),
  );
}

export function Chart({ data, type, title, tight }: { data: ChartData; type: Kind; title: string; tight?: boolean }) {
  const { points, series } = data;
  const { box, width } = useWidth();
  const [active, setActive] = useState<number>();

  // The last number of a combined chart is the line.
  const lines = type === "line" ? series : type === "combo" ? series.slice(1).slice(-1) : [];
  const bars = type === "line" || type === "area" ? [] : series.filter((s) => !lines.includes(s));
  const stacked = type === "stacked" || type === "area" ? stack(series, points.length) : undefined;
  const banded = type !== "line" && type !== "area";

  const steps = ticks((stacked?.flat(2) ?? series.flatMap((s) => s.values)).filter((value) => value !== null));
  const labels = steps.map(formatTick);
  const left = Math.max(...labels.map((label) => label.length)) * 7 + 12;
  const inner = Math.max(width - left - RIGHT, 1);
  const [low, high] = [steps[0], steps[steps.length - 1]];
  const y = (value: number) => TOP + (1 - (value - low) / (high - low)) * (HEIGHT - TOP - BOTTOM);

  const band = inner / points.length;
  const first = points[0]?.at ?? 0;
  const span = (points[points.length - 1]?.at ?? 0) - first;
  const x = (i: number) =>
    !banded && data.scaled && span > 0 ? left + ((points[i].at! - first) / span) * inner : left + band * (i + 0.5);

  // Only as many labels as fit, and the text that doesn't fit is cut.
  const longest = Math.max(...points.map((point) => point.label.length), 1);
  const room = data.scaled || tight ? longest * 7 + 16 : Math.min(Math.max(band, 56), longest * 7 + 16);
  const shown: number[] = [];
  for (let i = 0; i < points.length; i++)
    if (shown.length === 0 || x(i) - x(shown[shown.length - 1]) >= room) shown.push(i);
  const cut = (text: string) => {
    const fits = Math.max(3, Math.floor((room - 6) / 6.6));
    return text.length > fits ? `${text.slice(0, fits - 1)}…` : text;
  };
  const anchor = (i: number) => {
    const half = (cut(points[i].label).length * 6.6) / 2;
    return x(i) - half < 0 ? "start" : x(i) + half > width ? "end" : "middle";
  };

  const beside = stacked ? 1 : bars.length;
  const gap = band > beside * 5 ? GAP : 0;
  const barWidth = Math.max(1, tight ? band - gap : Math.min(BAR, (band * 0.8 - gap * (beside - 1)) / beside));
  const group = barWidth * beside + gap * (beside - 1);

  function point(event: PointerEvent) {
    const at = event.clientX - box.current!.getBoundingClientRect().left;
    let nearest = 0;
    for (let i = 1; i < points.length; i++) if (Math.abs(x(i) - at) < Math.abs(x(nearest) - at)) nearest = i;
    setActive(points.length ? nearest : undefined);
  }
  function press(event: KeyboardEvent) {
    const last = points.length - 1;
    const now = active ?? -1;
    const next = { ArrowRight: Math.min(now + 1, last), ArrowLeft: Math.max(now - 1, 0), Home: 0, End: last }[
      event.key
    ];
    if (event.key === "Escape") setActive(undefined);
    if (next === undefined) return;
    event.preventDefault();
    setActive(next);
  }
  const on = active !== undefined && active < points.length ? active : undefined;

  const line = (s: Series) => {
    let path = "";
    let pen = false;
    s.values.forEach((value, i) => {
      if (value !== null) path += `${pen ? "L" : "M"}${x(i)},${y(value)}`;
      pen = value !== null;
    });
    return (
      <g key={s.name}>
        <path className={`stroke s${s.slot}`} d={path} />
        {s.values.map(
          (value, i) =>
            // A point without neighbors has no line, so it needs a dot.
            value !== null &&
            (s.values[i - 1] ?? null) === null &&
            (s.values[i + 1] ?? null) === null && (
              <circle key={i} className={`dot s${s.slot}`} cx={x(i)} cy={y(value)} r={4} />
            ),
        )}
      </g>
    );
  };
  const bar = (s: Series, j: number) =>
    s.values.map((value, i) => {
      if (!value) return null;
      const [from, to] = stacked?.[j][i] ?? [0, value];
      // The gap between two parts of a stack comes off the lower one.
      const space = stacked && from !== 0 && Math.abs(y(to) - y(from)) > 4 ? (value > 0 ? -GAP : GAP) : 0;
      const end = !stacked?.some(
        (other, k) => k > j && Math.sign(series[k].values[i] ?? 0) === Math.sign(value) && other[i],
      );
      const at = x(i) - group / 2 + (stacked ? 0 : j * (barWidth + gap));
      return (
        <path key={`${j}-${i}`} className={`fill s${s.slot}`} d={barPath(at, barWidth, y(from) + space, y(to), end)} />
      );
    });
  const area = (s: Series, j: number) => {
    const edge = (side: 0 | 1) => stacked![j].map((range, i) => `${x(i)},${y(range[side])}`);
    return (
      <g key={s.name}>
        <path className={`fill soft s${s.slot}`} d={`M${edge(1).join("L")}L${edge(0).reverse().join("L")}Z`} />
        <path className={`stroke s${s.slot}`} d={`M${edge(1).join("L")}`} />
      </g>
    );
  };
  const height = (s: Series) => {
    const value = s.values[on!];
    return value === null ? undefined : y(stacked ? stacked[series.indexOf(s)][on!][1] : value);
  };

  return (
    <div className="plot">
      {series.length > 1 && <Legend series={series} />}
      <div
        ref={box}
        className="plot-area"
        role="group"
        aria-label={`${NAMES[type]}: ${title}. Use the arrow keys to read the values.`}
        tabIndex={0}
        onPointerMove={point}
        onPointerDown={point}
        onPointerLeave={() => setActive(undefined)}
        onKeyDown={press}
        onBlur={() => setActive(undefined)}
      >
        {width > 0 && (
          <svg width={width} height={HEIGHT} aria-hidden>
            {on !== undefined && banded && (
              <rect className="here" x={left + band * on} y={TOP} width={band} height={HEIGHT - TOP - BOTTOM} />
            )}
            {steps.map((step, i) => (
              <g key={step}>
                <line className={step === 0 ? "base" : "grid"} x1={left} x2={width - RIGHT} y1={y(step)} y2={y(step)} />
                <text x={left - 8} y={y(step)} dy="0.32em" textAnchor="end">
                  {labels[i]}
                </text>
              </g>
            ))}
            {shown.map((i) => (
              <text key={i} x={anchor(i) === "end" ? width : x(i)} y={HEIGHT - 6} textAnchor={anchor(i)}>
                {cut(points[i].label)}
              </text>
            ))}
            {type === "area" ? series.map(area) : bars.map(bar)}
            {lines.map(line)}
            {on !== undefined && !banded && (
              <line className="cross" x1={x(on)} x2={x(on)} y1={TOP} y2={HEIGHT - BOTTOM} />
            )}
            {on !== undefined &&
              (type === "area" ? series : lines).map(
                (s) =>
                  height(s) !== undefined && (
                    <circle key={s.name} className={`dot s${s.slot}`} cx={x(on)} cy={height(s)} r={4.5} />
                  ),
              )}
          </svg>
        )}
        {on !== undefined && (
          <Tip x={x(on)} width={width}>
            <span className="muted">{points[on].full}</span>
            {series.map((s) => (
              <span key={s.name} className="tip-row">
                <span className={`key s${s.slot}`} />
                <b>{s.values[on] === null ? "–" : formatValue(s.values[on])}</b> {s.name}
              </span>
            ))}
          </Tip>
        )}
      </div>
    </div>
  );
}
