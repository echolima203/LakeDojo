import { Maximize, Minus, Plus } from "lucide-react";
import { memo, type PointerEvent, useEffect, useMemo, useRef, useState } from "react";
import { COLORS, formatCell, formatTick, formatValue, giveColors, type Picked, shadeLimits, shadeOf } from "./chart-data";
import { Legend, Tip, useWidth } from "./charts";
import { ShadeLegend } from "./more-charts";
import type { Result } from "./results";
import countries from "./world.json";

type Country = { name: string; codes: string[]; names: string[]; box: number[]; path: string };
const WORLD = countries as Country[];
/** About the shape of the world, so that a narrow map has no empty space above and below. */
const heightFor = (width: number) => Math.round(Math.min(320, Math.max(180, width * 0.52)));

const plain = (text: string) =>
  text
    .normalize("NFD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .replace(/^the /, "")
    .replace(/\bst\b/g, "saint");

const NAMES = new Map<string, number>();
for (const words of [(c: Country) => [...c.codes, c.name], (c: Country) => c.names])
  WORLD.forEach((country, i) => {
    for (const word of words(country)) if (!NAMES.has(plain(word))) NAMES.set(plain(word), i);
  });

/** Finds a country by its name in a few languages, or its ISO code with letters or numbers. */
const findCountry = (text: string) => NAMES.get(/^\d{1,3}$/.test(text) ? text.padStart(3, "0") : plain(text));

/** The Equal Earth projection, as in maps/make_world.py. */
function place(lon: number, lat: number): [number, number] {
  const t = Math.asin((Math.sqrt(3) / 2) * Math.sin((lat * Math.PI) / 180));
  const [a, b, c, d] = [1.340264, -0.081106, 0.000893, 0.003796];
  const x =
    (2 * Math.sqrt(3) * ((lon * Math.PI) / 180) * Math.cos(t)) /
    (3 * (9 * d * t ** 8 + 7 * c * t ** 6 + 3 * b * t ** 2 + a));
  return [500 + x * 184.7, 245 - t * (d * t ** 8 + c * t ** 6 + b * t ** 2 + a) * 184.7];
}

type Box = [left: number, top: number, right: number, bottom: number];
const around = (boxes: number[][]): Box => [
  Math.min(...boxes.map((b) => b[0])),
  Math.min(...boxes.map((b) => b[1])),
  Math.max(...boxes.map((b) => b[2])),
  Math.max(...boxes.map((b) => b[3])),
];
const ALL = around(WORLD.map((country) => country.box));

/** Where the map looks: its middle, and how many units are side to side. */
type View = { x: number; y: number; width: number };
function lookAt(boxes: number[][], shape: number): View {
  let [left, top, right, bottom] = boxes.length ? around(boxes) : ALL;
  // Most of the world is easier to recognize as the whole world.
  if (right - left > 550) [left, top, right, bottom] = ALL;
  const width = Math.max((right - left) * 1.12, (bottom - top) * 1.12 * shape, 25);
  return { x: (left + right) / 2, y: (top + bottom) / 2, width: Math.min(width, Math.max(1000, 480 * shape)) };
}

/** All countries, with a shade for those that have a number. */
const Land = memo(function Land({ shades }: { shades: Map<number, number> }) {
  return (
    <g transform="scale(0.01)">
      {WORLD.map((country, i) => (
        <path
          key={i}
          data-country={i}
          className={shades.has(i) ? `land shade q${shades.get(i)}` : "land"}
          d={country.path}
        />
      ))}
    </g>
  );
});

/** The middle of the largest part of a country, where its value goes. */
const middles = new Map<number, [number, number]>();
function middleOf(country: number): [number, number] {
  const known = middles.get(country);
  if (known) return known;
  let [most, middle] = [0, [0, 0] as [number, number]];
  for (const part of WORLD[country].path.split("M").slice(1)) {
    const numbers = part.match(/-?\d+/g)!.map(Number);
    let [x, y] = numbers;
    const [startX, startY] = [x, y];
    let [size, sumX, sumY] = [0, 0, 0];
    for (let i = 2; i <= numbers.length; i += 2) {
      // The last line goes back to the start.
      const [nextX, nextY] = i < numbers.length ? [x + numbers[i], y + numbers[i + 1]] : [startX, startY];
      const cross = x * nextY - nextX * y;
      size += cross;
      sumX += (x + nextX) * cross;
      sumY += (y + nextY) * cross;
      [x, y] = [nextX, nextY];
    }
    if (Math.abs(size) > most) [most, middle] = [Math.abs(size), [sumX / size / 300, sumY / size / 300]];
  }
  middles.set(country, middle);
  return middle;
}

type Label = { x: number; y: number; text: string; value: number };
const LETTER = 7;
const LINE = 15;

/** The labels that fit beside each other, the highest values first. Measured in pixels. */
function fitting(all: Label[]): Label[] {
  const kept: Label[] = [];
  for (const label of all.toSorted((a, b) => b.value - a.value)) {
    const clear = kept.every(
      (other) =>
        Math.abs(other.y - label.y) >= LINE ||
        Math.abs(other.x - label.x) >= ((other.text.length + label.text.length) / 2) * LETTER + 4,
    );
    if (clear) kept.push(label);
  }
  return kept;
}

const EMPTY = new Map<number, number>();

export default function WorldMap({
  data: { columns, rows },
  picked,
  slots,
  title,
  labels,
}: {
  data: Pick<Result, "columns" | "rows">;
  picked: Picked;
  slots: Map<string, number>;
  title: string;
  /** Writes the values on the map. */
  labels: boolean;
}) {
  const { box, width } = useWidth();
  const at = (name?: string) => columns.findIndex((column) => column.name === name);
  const { x, lat, lon, split } = picked;
  const value = picked.y[0];
  const [nameAt, valueAt, latAt, lonAt, splitAt] = [x, value, lat, lon, split].map((column) => at(column?.name));
  const byPoint = latAt >= 0 && lonAt >= 0;

  const found = useMemo(() => {
    const totals = new Map<number, number>();
    const unknown = new Set<string>();
    let [twice, empty] = [false, 0];
    if (!byPoint)
      for (const row of rows) {
        const name = row[nameAt];
        if (name === null || !name.trim()) {
          empty++;
          continue;
        }
        const country = findCountry(name);
        if (country === undefined) {
          unknown.add(name);
          continue;
        }
        const number = valueAt < 0 ? 1 : row[valueAt] === null ? NaN : Number(row[valueAt]);
        if (!Number.isFinite(number)) continue;
        if (totals.has(country)) twice = true;
        totals.set(country, (totals.get(country) ?? 0) + number);
      }
    const values = [...totals.values()];
    const limits = shadeLimits(values);
    const shades = new Map([...totals].map(([country, number]) => [country, shadeOf(number, limits)]));
    return { totals, unknown: [...unknown], twice, empty, values, limits, shades };
  }, [rows, byPoint, nameAt, valueAt]);

  const { points, wrong } = useMemo(() => {
    const read = (row: (string | null)[], i: number) => (row[i] === null ? NaN : Number(row[i]));
    const made = byPoint
      ? rows.map((row) => {
          const [y, x] = [read(row, latAt), read(row, lonAt)];
          const right = Math.abs(y) <= 90 && Math.abs(x) <= 180;
          return {
            row,
            right,
            at: right ? place(x, y) : [0, 0],
            size: valueAt < 0 ? 1 : Math.max(0, read(row, valueAt) || 0),
          };
        })
      : [];
    const good = made.filter((point) => point.right).sort((a, b) => b.size - a.size);
    return { points: good, wrong: made.length - good.length };
  }, [rows, byPoint, latAt, lonAt, valueAt]);

  const height = heightFor(width);
  const shape = Math.max(width, 1) / height;
  const whole = useMemo(
    () =>
      lookAt(
        byPoint ? points.map(({ at: [x, y] }) => [x, y, x, y]) : [...found.totals.keys()].map((i) => WORLD[i].box),
        shape,
      ),
    [points, found, byPoint, shape],
  );
  const [moved, setMoved] = useState<View>();
  const [on, setOn] = useState<{ x: number; y: number; country?: number; point?: number }>();
  const dragged = useRef<{ x: number; y: number; view: View }>(undefined);
  useEffect(() => setMoved(undefined), [whole]);
  const view = moved ?? whole;
  const unit = view.width / Math.max(width, 1);
  const zoom = (by: number) =>
    setMoved({ ...view, width: Math.min(Math.max(view.width * by, 8), 1000 * Math.max(1, shape / 2)) });

  function move(event: PointerEvent) {
    const start = dragged.current;
    if (start) {
      setOn(undefined);
      return setMoved({
        ...start.view,
        x: start.view.x - (event.clientX - start.x) * unit,
        y: start.view.y - (event.clientY - start.y) * unit,
      });
    }
    const from = box.current!.getBoundingClientRect();
    const { country, point } = (event.target as SVGElement).dataset ?? {};
    setOn(
      country === undefined && point === undefined
        ? undefined
        : {
            x: event.clientX - from.left,
            y: event.clientY - from.top,
            country: country ? Number(country) : undefined,
            point: point ? Number(point) : undefined,
          },
    );
  }

  const groups = splitAt < 0 ? [] : [...new Set(points.map((point) => point.row[splitAt] ?? "(empty)"))];
  giveColors(groups, slots);
  const slotOf = (row: (string | null)[]) => (splitAt < 0 ? 0 : (slots.get(row[splitAt] ?? "(empty)") ?? COLORS));
  const listed = groups.filter((name) => slots.has(name)).map((name) => ({ name, slot: slots.get(name)! }));
  if (listed.length < groups.length) listed.push({ name: `Other (${groups.length - listed.length})`, slot: COLORS });
  const largest = Math.max(...points.map((point) => point.size), 0) || 1;
  const crowded = points.length > 200;
  const radius = (size: number) => (valueAt < 0 ? (crowded ? 3 : 5) : 2.5 + 12 * Math.sqrt(size / largest));

  const written: Label[] =
    !labels || valueAt < 0
      ? []
      : byPoint
        ? points
            .filter((point) => point.row[valueAt] !== null)
            .map((point) => {
              const value = Number(point.row[valueAt]);
              return { x: point.at[0] / unit, y: point.at[1] / unit, text: formatTick(value), value };
            })
        : [...found.totals].map(([i, value]) => {
            const [x, y] = middleOf(i);
            return { x: x / unit, y: y / unit, text: formatTick(value), value };
          });
  const readable = fitting(written);

  const country = on?.country !== undefined ? WORLD[on.country] : undefined;
  const point = on?.point !== undefined ? points[on.point] : undefined;
  const few = found.unknown.slice(0, 8);
  return (
    <div className="plot">
      {byPoint
        ? groups.length > 0 && <Legend series={listed} />
        : found.values.length > 0 &&
          valueAt >= 0 && <ShadeLegend values={found.values} limits={found.limits} name={value!.name} />}
      <div
        ref={box}
        className="plot-area map"
        style={{ height }}
        onPointerDown={(event) => {
          if ((event.target as Element).closest("button")) return;
          dragged.current = { x: event.clientX, y: event.clientY, view };
          // A finger that moves the map keeps moving it outside.
          if (event.pointerType !== "touch") event.currentTarget.setPointerCapture(event.pointerId);
          else move(event);
        }}
        onPointerUp={(event) => {
          dragged.current = undefined;
          if (event.currentTarget.hasPointerCapture(event.pointerId))
            event.currentTarget.releasePointerCapture(event.pointerId);
        }}
        onPointerCancel={() => (dragged.current = undefined)}
        onPointerMove={move}
        onPointerLeave={() => setOn(undefined)}
      >
        {width > 0 && (
          <svg
            width={width}
            height={height}
            viewBox={`${view.x - view.width / 2} ${view.y - (height * unit) / 2} ${view.width} ${height * unit}`}
            role="img"
            aria-label={`Map: ${title}. Show it as a table to read the values.`}
          >
            <Land shades={byPoint ? EMPTY : found.shades} />
            {points.map((p, i) => (
              <circle
                key={i}
                data-point={i}
                className={`place see-through s${slotOf(p.row)}`}
                cx={p.at[0]}
                cy={p.at[1]}
                r={radius(p.size) * unit}
              />
            ))}
            {readable.map(({ x, y, text }) => (
              <text key={`${x} ${y}`} className="map-value" x={x * unit} y={y * unit} style={{ fontSize: 12 * unit }}>
                {text}
              </text>
            ))}
          </svg>
        )}
        <div className="map-tools">
          <button type="button" className="icon" title="Closer" aria-label="Closer" onClick={() => zoom(0.6)}>
            <Plus size={16} />
          </button>
          <button
            type="button"
            className="icon"
            title="Further away"
            aria-label="Further away"
            onClick={() => zoom(1 / 0.6)}
          >
            <Minus size={16} />
          </button>
          <button
            type="button"
            className="icon"
            title={moved ? "Back to the data" : "The whole world"}
            aria-label={moved ? "Back to the data" : "The whole world"}
            onClick={() => setMoved(moved ? undefined : lookAt([], shape))}
          >
            <Maximize size={16} />
          </button>
        </div>
        {on && (country || point) && (
          <Tip x={on.x} y={Math.min(on.y + 14, height - 70)} width={width}>
            {country && (
              <>
                <b>{country.name}</b>
                {!byPoint && (
                  <span>
                    {found.totals.has(on.country!)
                      ? valueAt < 0
                        ? `${formatValue(found.totals.get(on.country!)!)} rows`
                        : `${value!.name}: ${formatValue(found.totals.get(on.country!)!)}`
                      : "No data"}
                  </span>
                )}
              </>
            )}
            {point && (
              <>
                {x && <b>{formatCell(point.row[nameAt], x)}</b>}
                {split && <span>{formatCell(point.row[splitAt], split)}</span>}
                {value && (
                  <span>
                    {value.name}: {formatCell(point.row[valueAt], value)}
                  </span>
                )}
              </>
            )}
          </Tip>
        )}
      </div>
      {readable.length < written.length && (
        <p className="muted">
          {(written.length - readable.length).toLocaleString()} values don't fit. Come closer with + to see them.
        </p>
      )}
      {few.length > 0 && (
        <p className="muted">
          Not found on the map: {few.join(", ")}
          {found.unknown.length > few.length && ` and ${(found.unknown.length - few.length).toLocaleString()} more`}.
        </p>
      )}
      {found.empty > 0 && <p className="muted">{found.empty.toLocaleString()} rows have no country.</p>}
      {found.twice && valueAt >= 0 && (
        <p className="muted">Some countries have more than one row. Their values are added up.</p>
      )}
      {wrong > 0 && <p className="muted">{wrong.toLocaleString()} rows have no valid latitude and longitude.</p>}
    </div>
  );
}
