import { type PointerEvent, useState } from "react";
import {
  type ChartData,
  COLORS,
  formatCell,
  formatTick,
  formatValue,
  giveColors,
  isDay,
  isTime,
  parseTime,
  type Picked,
  shadeLimits,
  shadeNames,
  shadeOf,
  ticks,
  timeLabels,
} from "./chart-data";
import { HEIGHT, Legend, Tip, useWidth } from "./charts";
import type { Result } from "./results";

type Data = Pick<Result, "columns" | "rows">;

/** Bars that lie down, so there is room for long names. The numbers are written beside them. */
export function LyingBars({ data: { points, series } }: { data: ChartData }) {
  const values = series.flatMap((s) => s.values.filter((value) => value !== null));
  const low = Math.min(0, ...values);
  const span = Math.max(0, ...values) - low || 1;
  const percent = (value: number) => `${((value - low) / span) * 100}%`;
  return (
    <div className="plot">
      {series.length > 1 && <Legend series={series} />}
      <ul className="lying">
        {points.map((point, i) => (
          <li key={i}>
            <span title={point.full}>{point.full}</span>
            <span>
              {series.map((s) => {
                const value = s.values[i];
                return (
                  <span key={s.name} className="lying-row" title={series.length > 1 ? s.name : undefined}>
                    <span className="lying-track">
                      {value !== null && (
                        <span
                          className={`lying-bar s${s.slot}`}
                          style={{ left: percent(Math.min(value, 0)), width: `${(Math.abs(value) / span) * 100}%` }}
                        />
                      )}
                    </span>
                    <span className="lying-value">{value === null ? "–" : formatTick(value)}</span>
                  </span>
                );
              })}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Parts of a whole. The largest ones get a color of their own, and the rest is one gray part. */
export function Donut({
  data,
  hole,
  slots,
  title,
}: {
  data: ChartData;
  hole: boolean;
  slots: Map<string, number>;
  title: string;
}) {
  const [active, setActive] = useState<string>();
  const all = data.points.map((point, i) => ({ name: point.full, value: data.series[0]?.values[i] ?? 0 }));
  if (all.some((part) => part.value < 0))
    return <p className="muted">Parts of a whole can't be negative. Choose another chart for these numbers.</p>;
  const sorted = all.filter((part) => part.value > 0).sort((a, b) => b.value - a.value);
  const total = sorted.reduce((sum, part) => sum + part.value, 0);
  if (!total) return <p className="muted">All numbers are 0.</p>;
  const most = sorted.length > COLORS ? COLORS - 1 : COLORS;
  const rest = sorted.slice(most);
  giveColors(
    sorted.slice(0, most).map((part) => part.name),
    slots,
  );
  const parts = sorted.slice(0, most).map((part) => ({ ...part, slot: slots.get(part.name) ?? COLORS }));
  if (rest.length)
    parts.push({
      name: `Other (${rest.length})`,
      value: rest.reduce((sum, part) => sum + part.value, 0),
      slot: COLORS,
    });

  const share = (value: number) =>
    (value / total).toLocaleString(undefined, { style: "percent", maximumFractionDigits: 1 });
  const at = (turn: number, r: number) =>
    `${100 + r * Math.sin(turn * 2 * Math.PI)},${100 - r * Math.cos(turn * 2 * Math.PI)}`;
  const inner = hole ? 58 : 0;
  let turn = 0;
  const on = parts.find((part) => part.name === active);
  return (
    <div className="plot donut" onPointerLeave={() => setActive(undefined)}>
      <svg
        viewBox="0 0 200 200"
        role="img"
        aria-label={`${hole ? "Donut" : "Pie"} chart: ${title}. The list has the values.`}
      >
        {parts.map((part) => {
          const from = turn;
          const size = Math.min(part.value / total, 0.99999);
          turn += part.value / total;
          const large = size > 0.5 ? 1 : 0;
          return (
            <path
              key={part.name}
              className={`fill s${part.slot}${on && on !== part ? " faded" : ""}`}
              d={`M${at(from, 96)}A96,96 0 ${large} 1 ${at(from + size, 96)}L${at(from + size, inner)}${
                hole ? `A${inner},${inner} 0 ${large} 0 ${at(from, inner)}` : ""
              }Z`}
              onPointerEnter={() => setActive(part.name)}
            />
          );
        })}
        {hole && (
          <text x={100} y={100} dy="0.35em" textAnchor="middle">
            {formatTick(on?.value ?? total)}
          </text>
        )}
      </svg>
      <ul className="parts">
        {parts.map((part) => (
          <li
            key={part.name}
            className={on && on !== part ? "faded" : undefined}
            onPointerEnter={() => setActive(part.name)}
          >
            <span className={`key s${part.slot}`} /> <span className="grow">{part.name}</span>{" "}
            <b>{share(part.value)}</b>
            <span className="muted">{formatValue(part.value)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** One dot for each row, placed by two numbers. */
export function Scatter({
  data: { columns, rows },
  picked,
  slots,
  title,
}: {
  data: Data;
  picked: Picked;
  slots: Map<string, number>;
  title: string;
}) {
  const { box, width } = useWidth();
  const [active, setActive] = useState<number>();
  const [across, up, split] = [picked.x!, picked.y[0], picked.split];
  const at = (column: (typeof columns)[number]) => columns.indexOf(column);
  const label = columns.find((c) => c !== split && !c.type.endsWith("number"));
  const dots = rows
    .filter((row) => row[at(across)] !== null && row[at(up)] !== null)
    .map((row) => ({
      row,
      x: Number(row[at(across)]),
      y: Number(row[at(up)]),
      name: split ? (row[at(split)] ?? "(empty)") : up.name,
    }))
    .filter((dot) => Number.isFinite(dot.x) && Number.isFinite(dot.y));
  if (!dots.length) return <p className="muted">There are no rows with both numbers.</p>;
  const names = [...new Set(dots.map((dot) => dot.name))];
  giveColors(names, slots);
  const slot = (name: string) => slots.get(name) ?? COLORS;

  const [xs, ys] = [
    ticks(
      dots.map((dot) => dot.x),
      false,
    ),
    ticks(
      dots.map((dot) => dot.y),
      false,
    ),
  ];
  const left = Math.max(...ys.map((n) => formatTick(n).length)) * 7 + 12;
  const [high, bottom] = [HEIGHT + 70, 44];
  const px = (n: number) => left + ((n - xs[0]) / (xs[xs.length - 1] - xs[0])) * Math.max(width - left - 20, 1);
  const top = 30;
  const py = (n: number) => top + (1 - (n - ys[0]) / (ys[ys.length - 1] - ys[0])) * (high - top - bottom);
  const letters = Math.max(Math.floor((width - left - 20) / 7.5), 8);
  const short = (name: string) => (name.length > letters ? `${name.slice(0, letters - 1)}…` : name);
  function point(event: PointerEvent) {
    const place = box.current!.getBoundingClientRect();
    const [mx, my] = [event.clientX - place.left, event.clientY - place.top];
    let [nearest, distance] = [-1, 24 ** 2];
    dots.forEach((dot, i) => {
      const away = (px(dot.x) - mx) ** 2 + (py(dot.y) - my) ** 2;
      if (away < distance) [nearest, distance] = [i, away];
    });
    setActive(nearest < 0 ? undefined : nearest);
  }
  const on = active === undefined ? undefined : dots[active];
  const listed = names.filter((name) => slots.has(name)).map((name) => ({ name, slot: slot(name) }));
  if (listed.length < names.length) listed.push({ name: `Other (${names.length - listed.length})`, slot: COLORS });
  return (
    <div className="plot">
      {split && <Legend series={listed} />}
      <div
        ref={box}
        className="plot-area"
        style={{ height: high }}
        role="img"
        aria-label={`Scatter chart: ${title}. Show it as a table to read the values.`}
        onPointerMove={point}
        onPointerDown={point}
        onPointerLeave={() => setActive(undefined)}
      >
        {width > 0 && (
          <svg width={width} height={high} aria-hidden>
            {ys.map((n) => (
              <g key={n}>
                <line x1={left} x2={width - 20} y1={py(n)} y2={py(n)} />
                <text x={left - 8} y={py(n)} dy="0.32em" textAnchor="end">
                  {formatTick(n)}
                </text>
              </g>
            ))}
            {xs.map((n) => (
              <text key={n} x={px(n)} y={high - bottom + 18} textAnchor="middle">
                {formatTick(n)}
              </text>
            ))}
            <text x={width - 20} y={high - 6} textAnchor="end">
              {short(across.name)} →
            </text>
            <text x={left} y={14}>
              ↑ {short(up.name)}
            </text>
            {dots.map((dot, i) => (
              <circle
                key={i}
                className={`dot see-through s${slot(dot.name)}`}
                cx={px(dot.x)}
                cy={py(dot.y)}
                r={i === active ? 6 : 4.5}
              />
            ))}
          </svg>
        )}
        {on && (
          <Tip x={px(on.x)} y={Math.min(py(on.y), high - 90)} width={width}>
            {label && <span className="muted">{formatCell(on.row[at(label)], label)}</span>}
            {split && (
              <span className="tip-row">
                <span className={`key s${slot(on.name)}`} /> {on.name}
              </span>
            )}
            <span>
              <b>{formatValue(on.x)}</b> {across.name}
            </span>
            <span>
              <b>{formatValue(on.y)}</b> {up.name}
            </span>
          </Tip>
        )}
      </div>
    </div>
  );
}

const MOST = 60;

/** Adds up a number for each pair of two columns. */
function crossed({ columns, rows }: Data, down: string | undefined, over: string | undefined, value: string) {
  const at = (name?: string) => columns.findIndex((column) => column.name === name);
  const [d, o, v] = [at(down), at(over), at(value)];
  // Dates are put in order, and are as short as they can be. The rest stays in the order of the SQL.
  const naming = (i: number) => {
    const raw = i < 0 ? [] : [...new Set(rows.map((row) => row[i]))];
    const column = columns[i];
    if (column && (isDay(column) || isTime(column))) {
      raw.sort((a, b) => (a ?? "").localeCompare(b ?? ""));
      const days = raw.filter((value) => value !== null);
      const labels = timeLabels(days.map(parseTime), isDay(column)).map((l) => l.label);
      // Two moments can have the same short name.
      if (new Set(labels).size === labels.length)
        return new Map(raw.map((v) => [v, v === null ? "(empty)" : labels[days.indexOf(v)]]));
    }
    return new Map(raw.map((v) => [v, v === null ? "(empty)" : formatCell(v, column)]));
  };
  const [dNames, oNames] = [naming(d), naming(o)];
  const name = (row: (string | null)[], i: number) => (i < 0 ? value : (i === d ? dNames : oNames).get(row[i])!);
  const cells = new Map<string, number>();
  const key = (a: string, b: string) => JSON.stringify([a, b]);
  for (const row of rows) {
    const number = row[v] === null ? NaN : Number(row[v]);
    if (!Number.isFinite(number)) continue;
    const place = key(name(row, d), name(row, o));
    cells.set(place, (cells.get(place) ?? 0) + number);
  }
  const downs = [...new Set(dNames.values())];
  const overs = o < 0 ? [value] : [...new Set(oNames.values())];
  return {
    downs: downs.slice(0, MOST * 5),
    overs: overs.slice(0, MOST),
    left: Math.max(0, overs.length - MOST) || Math.max(0, downs.length - MOST * 5),
    get: (a: string, b: string) => cells.get(key(a, b)),
  };
}

const LEFT_OUT = (count: number) => count > 0 && <p className="muted">{count.toLocaleString()} more don't fit here.</p>;

/** A darker color for a larger number. */
export function Heatmap({ data, picked }: { data: Data; picked: Picked }) {
  const [active, setActive] = useState<[string, string]>();
  const { downs, overs, left, get } = crossed(data, picked.split?.name, picked.x!.name, picked.y[0].name);
  const values = downs.flatMap((d) => overs.map((o) => get(d, o)).filter((n) => n !== undefined));
  const limits = shadeLimits(values);
  const roomy = overs.length <= 12;
  return (
    <div className="plot">
      <ShadeLegend values={values} limits={limits} name={picked.y[0].name} />
      <div className="heat-box">
        <table className="heat">
          <thead>
            <tr>
              <td />
              {overs.map((o) => (
                <th key={o} title={o}>
                  <span>{o}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody onPointerLeave={() => setActive(undefined)}>
            {downs.map((d) => (
              <tr key={d}>
                <th title={d}>{d}</th>
                {overs.map((o) => {
                  const value = get(d, o);
                  return (
                    <td
                      key={o}
                      className={value === undefined ? undefined : `shade q${shadeOf(value, limits)}`}
                      title={`${d}, ${o}: ${value === undefined ? "nothing" : formatValue(value)}`}
                      aria-label={value === undefined ? "nothing" : formatValue(value)}
                      onPointerEnter={() => setActive([d, o])}
                    >
                      {roomy && value !== undefined && formatTick(value)}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!roomy && (
        <p className="muted">
          {active
            ? `${active[0]}, ${active[1]}: ${formatValue(get(...active) ?? 0)}`
            : "Point at a square to read its number."}
        </p>
      )}
      {LEFT_OUT(left)}
    </div>
  );
}

export function ShadeLegend({ values, limits, name }: { values: number[]; limits: number[]; name: string }) {
  return (
    <ul className="legend">
      <li>
        <b>{name}</b>
      </li>
      {shadeNames(values, limits).map(({ shade, text }) => (
        <li key={shade}>
          <span className={`key shade q${shade}`} /> {text}
        </li>
      ))}
    </ul>
  );
}

/** Numbers added up for each row and column, with totals. */
export function Pivot({ data, picked }: { data: Data; picked: Picked }) {
  const { downs, overs, left, get } = crossed(data, picked.x!.name, picked.split?.name, picked.y[0].name);
  const sum = (numbers: (number | undefined)[]) => numbers.reduce<number>((total, n) => total + (n ?? 0), 0);
  const totals = overs.length > 1;
  return (
    <>
      <div className="card table data">
        <table>
          <thead>
            <tr>
              <th>{picked.x!.name}</th>
              {overs.map((o) => (
                <th key={o} className="number">
                  {o}
                </th>
              ))}
              {totals && <th className="number">Total</th>}
            </tr>
          </thead>
          <tbody>
            {downs.map((d) => (
              <tr key={d}>
                <td>{d}</td>
                {overs.map((o) => (
                  <td key={o} className="number">
                    {get(d, o) === undefined ? "–" : formatValue(get(d, o)!)}
                  </td>
                ))}
                {totals && <td className="number sum">{formatValue(sum(overs.map((o) => get(d, o))))}</td>}
              </tr>
            ))}
            <tr className="sum">
              <td>Total</td>
              {overs.map((o) => (
                <td key={o} className="number">
                  {formatValue(sum(downs.map((d) => get(d, o))))}
                </td>
              ))}
              {totals && (
                <td className="number">{formatValue(sum(downs.flatMap((d) => overs.map((o) => get(d, o)))))}</td>
              )}
            </tr>
          </tbody>
        </table>
      </div>
      {LEFT_OUT(left)}
    </>
  );
}
