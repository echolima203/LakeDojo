import type { Column } from "./data";
import type { Result } from "./results";

export type Series = { name: string; slot: number; values: (number | null)[] };
export type ChartData = {
  /** One for each place on the horizontal axis. */
  points: { label: string; full: string; at: number | null }[];
  series: Series[];
  /** "at" says how far along the axis a point is, such as a time. */
  scaled: boolean;
  notes: string[];
};

/** How many series have a color of their own. The rest become one gray "Other". */
export const COLORS = 8;
const MAX_BARS = 60;

export const isNumber = (column?: Column) => !!column?.type.endsWith("number");
export const isDay = (column?: Column) => column?.type === "date";
export const isTime = (column?: Column) => !!column?.type.startsWith("date and time");

export type ChartType =
  | "bar"
  | "stacked"
  | "hbar"
  | "line"
  | "area"
  | "combo"
  | "pie"
  | "donut"
  | "scatter"
  | "histogram"
  | "heatmap"
  | "pivot"
  | "map";

/** How a result is drawn, with names of columns. Those that are empty are chosen by pickColumns. */
export type ChartSettings = {
  type: ChartType;
  x: string;
  y: string[];
  split: string;
  lat: string;
  lon: string;
  /** Writes the values on a map. */
  labels?: boolean;
};
export const chartOf = (type: ChartType): ChartSettings => ({ type, x: "", y: [], split: "", lat: "", lon: "" });

/** Whether two charts are the same. The database can give the parts of one in another order. */
export const sameChart = (a: ChartSettings, b?: ChartSettings) =>
  !!b &&
  a.type === b.type &&
  (["x", "split", "lat", "lon"] as const).every((name) => (a[name] ?? "") === (b[name] ?? "")) &&
  (a.y ?? []).join("\n") === (b.y ?? []).join("\n") &&
  !!a.labels === !!b.labels;

const COUNTRY = /country|countries|nation|pays|land|pa[ií]s|paese|iso_?(a?[23]|code)/i;
const LATITUDE = /^(lat|latitude|breitengrad|latitud)(_?deg)?$/i;
const LONGITUDE = /^(lon|lng|long|longitude|längengrad|longitud)(_?deg)?$/i;

/** The columns a chart uses: the chosen ones, or else the ones that look right. */
export function pickColumns(columns: Column[], chosen: ChartSettings) {
  const { type } = chosen;
  const find = (name: string) => columns.find((column) => column.name === name);
  const numbers = columns.filter(isNumber);
  let split = find(chosen.split);
  let x = find(chosen.x);
  let lat = find(chosen.lat);
  let lon = find(chosen.lon);
  const free = (column: Column) => column !== split && column !== x && column !== lat && column !== lon;

  if (type === "map") {
    // A chosen country column means that the person wants to see countries.
    if (!x && (!lat || !lon)) {
      const named = [numbers.find((c) => LATITUDE.test(c.name)), numbers.find((c) => LONGITUDE.test(c.name))];
      if (named[0] && named[1]) [lat, lon] = named;
    }
    if (!lat || !lon) lat = lon = undefined;
    if (!lat) split = undefined;
    x ??=
      columns.find((c) => !isNumber(c) && COUNTRY.test(c.name) && !lat) ?? columns.find((c) => !isNumber(c) && free(c));
  } else if (type === "scatter" || type === "histogram") {
    // Another chart may have used a text here before.
    if (!isNumber(x)) x = undefined;
    x ??= numbers.find((c) => free(c) && !chosen.y.includes(c.name));
  }
  x ??=
    columns.find((column) => free(column) && (isDay(column) || isTime(column))) ??
    columns.find((column) => free(column) && !isNumber(column)) ??
    columns.find(free);
  if (type === "heatmap") split ??= columns.find((c) => free(c) && !isNumber(c));

  let y = chosen.y.map(find).filter((column) => column !== undefined);
  if (type === "scatter") y = y.filter((column) => column !== x);
  // Every point has the same size, unless the person chooses a number for it.
  if (!y.length && !lat) y = numbers.filter(free).slice(0, type === "combo" ? 2 : 1);
  const many = !split && ["bar", "stacked", "hbar", "line", "area", "combo"].includes(type);
  return { x, y: many ? y : y.slice(0, 1), split, lat, lon };
}
export type Picked = ReturnType<typeof pickColumns>;

/** Why these columns don't fit a chart. */
export function chartProblem(type: ChartType, { x, y, split }: Picked): string | undefined {
  if (type === "scatter" && (!isNumber(x) || !y.length)) return "This chart needs two columns with numbers.";
  if (type === "histogram" && !isNumber(x)) return "This chart needs a column with numbers.";
  if (!x || (!y.length && type !== "map" && type !== "histogram")) return "This chart needs a column with numbers.";
  if (type === "heatmap" && !split) return "A heatmap needs two columns to group by, and a number.";
  if (type === "combo" && y.length < 2) return "This chart needs two numbers: the last one becomes the line.";
}

/** The charts that fit a result, the best one first. */
export function fittingCharts(columns: Column[]): ChartType[] {
  const texts = columns.filter((column) => !isNumber(column));
  if (!columns.some(isNumber)) return [];
  if (texts.some((column) => COUNTRY.test(column.name))) return ["map", "bar"];
  if (texts.some((column) => isDay(column) || isTime(column))) return ["line", "bar"];
  return ["bar"];
}

export const parseTime = (value: string) =>
  new Date(value.length <= 10 ? `${value}T00:00` : value.replace(" ", "T").replace(/([+-]\d\d)$/, "$1:00")).getTime();

export function timeLabels(times: number[], days: boolean) {
  const dates = times.map((time) => new Date(time));
  const midnight = days || dates.every((d) => d.getHours() + d.getMinutes() + d.getSeconds() === 0);
  const monthly = midnight && dates.length > 1 && dates.every((d) => d.getDate() === 1);
  const years = new Set(dates.map((d) => d.getFullYear())).size > 1;
  const year = years ? ({ year: "numeric" } as const) : {};
  const short: Intl.DateTimeFormatOptions = monthly
    ? { month: "short", ...year }
    : midnight
      ? { day: "numeric", month: "short", ...year }
      : { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  const full: Intl.DateTimeFormatOptions = monthly
    ? { month: "long", year: "numeric" }
    : midnight
      ? { weekday: "short", day: "numeric", month: "long", year: "numeric" }
      : { dateStyle: "medium", timeStyle: "short" };
  return dates.map((d) => ({ label: d.toLocaleString(undefined, short), full: d.toLocaleString(undefined, full) }));
}

/** Colors of names that are gone can be used again, but only when there are no others left. */
export function giveColors(names: Iterable<string>, slots: Map<string, number>, most = COLORS) {
  const now = new Set(names);
  const free = () => [...Array(most).keys()].find((slot) => ![...slots.values()].includes(slot));
  for (const name of now) {
    if (slots.has(name)) continue;
    if (free() === undefined) for (const old of [...slots.keys()]) if (!now.has(old)) slots.delete(old);
    const slot = free();
    if (slot !== undefined) slots.set(name, slot);
  }
}

/**
 * Turns the rows of a result into series.
 * "slots" remembers the color of each series, so that a filter never changes it.
 */
export function chartData(
  { columns, rows, more }: Pick<Result, "columns" | "rows" | "more">,
  picked: Picked,
  type: ChartType,
  slots: Map<string, number>,
): ChartData {
  const { x, y, split } = picked;
  const notes = more ? ["Made from the first 1,000 rows."] : [];
  if (!x || !y.length) return { points: [], series: [], scaled: false, notes };
  const at = (column: Column) => columns.indexOf(column);
  const xAt = at(x);
  const temporal = isDay(x) || isTime(x);

  let keys = [...new Set(rows.map((row) => row[xAt]))];
  if (temporal || ((type === "line" || type === "area") && isNumber(x))) {
    const place = temporal ? parseTime : Number;
    keys = keys.filter((key) => key !== null && Number.isFinite(place(key))).sort((a, b) => place(a!) - place(b!));
  }
  if (type !== "line" && type !== "area" && keys.length > MAX_BARS) {
    notes.push(
      `Shows ${MAX_BARS} of ${keys.length.toLocaleString()} ${type === "pie" || type === "donut" ? "slices" : "bars"}. Group them in the SQL to see all.`,
    );
    keys = temporal ? keys.slice(-MAX_BARS) : keys.slice(0, MAX_BARS);
  }
  const place = new Map(keys.map((key, i) => [key, i]));

  const found = new Map<string, (number | null)[]>();
  let added = false;
  for (const row of rows) {
    const i = place.get(row[xAt]);
    if (i === undefined) continue;
    for (const column of y) {
      const name = split ? (row[at(split)] ?? "(empty)") : column.name;
      if (!found.has(name)) found.set(name, Array(keys.length).fill(null));
      const values = found.get(name)!;
      const raw = row[at(column)];
      const value = raw === null ? null : Number(raw);
      if (value === null || !Number.isFinite(value)) continue;
      if (values[i] !== null) added = true;
      values[i] = (values[i] ?? 0) + value;
    }
  }
  if (added) notes.push(`Some rows have the same ${x.name}. Their values are added up.`);

  giveColors(found.keys(), slots);
  const series: Series[] = [];
  const other: (number | null)[][] = [];
  for (const [name, values] of found) {
    const slot = slots.get(name);
    if (slot === undefined) other.push(values);
    else series.push({ name, slot, values });
  }
  series.sort((a, b) => a.slot - b.slot);
  if (other.length) {
    const sum = keys.map((_, i) =>
      other.reduce<number | null>((total, values) => (values[i] === null ? total : (total ?? 0) + values[i]), null),
    );
    series.push({ name: `Other (${other.length}, added up)`, slot: COLORS, values: sum });
  }

  const times = temporal ? keys.map((key) => parseTime(key!)) : [];
  const names = temporal ? timeLabels(times, isDay(x)) : [];
  return {
    points: keys.map((key, i) =>
      temporal
        ? { ...names[i], at: times[i] }
        : {
            label: key ?? "(empty)",
            full: key ?? "(empty)",
            at: isNumber(x) && key !== null ? Number(key) : null,
          },
    ),
    series,
    scaled: temporal || isNumber(x),
    notes,
  };
}

/** A round number that is not smaller than this one. */
function roundUp(rough: number): number {
  const size = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 2.5, 5, 10].map((n) => n * size).find((n) => n >= rough * (1 - 1e-9))!;
}

/** Round numbers from under the lowest value to over the highest one, always with 0 unless it is left out. */
export function ticks(values: number[], zero = true): number[] {
  let low = Math.min(...(zero ? [0] : []), ...values);
  let high = Math.max(...(zero ? [0] : []), ...values);
  if (!Number.isFinite(low)) return [0, 1];
  if (low === high) {
    if (low === 0) return [0, 1];
    [low, high] = [low - Math.abs(low) / 10, high + Math.abs(high) / 10];
  }
  const step = roundUp((high - low) / 4);
  const from = Math.floor(low / step + 1e-9);
  const to = Math.ceil(high / step - 1e-9);
  return Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12)));
}

/** How many rows have a number in each range. */
export function histogram({ rows, more }: Pick<Result, "rows" | "more">, at: number, whole: boolean): ChartData {
  const values = rows.map((row) => (row[at] === null ? NaN : Number(row[at]))).filter(Number.isFinite);
  const notes = more ? ["Made from the first 1,000 rows."] : [];
  if (!values.length) return { points: [], series: [], scaled: false, notes };
  const [low, high] = [Math.min(...values), Math.max(...values)];
  const step = Math.max(whole ? 1 : 0, low === high ? Math.abs(low) / 10 || 1 : roundUp((high - low) / 14));
  const first = Math.floor(low / step + 1e-9);
  const counts: number[] = Array(Math.floor(high / step + 1e-9) - first + 1).fill(0);
  for (const value of values)
    counts[Math.min(counts.length - 1, Math.max(0, Math.floor(value / step + 1e-9) - first))]++;
  const edge = (i: number) => Number(((first + i) * step).toPrecision(12));
  if (values.length < rows.length) notes.push(`${formatValue(rows.length - values.length)} rows have no number.`);
  return {
    points: counts.map((_, i) =>
      whole && step === 1
        ? { label: formatTick(edge(i)), full: formatValue(edge(i)), at: edge(i) }
        : {
            label: formatTick(edge(i)),
            full: `${formatValue(edge(i))} to under ${formatValue(edge(i + 1))}`,
            at: edge(i),
          },
    ),
    series: [{ name: "Rows", slot: 0, values: counts }],
    scaled: false,
    notes,
  };
}

export const SHADES = 5;

/** Splits numbers into groups of about the same size, for shades of one color. Gives where each next one starts. */
export function shadeLimits(values: number[]): number[] {
  const sorted = [...new Set(values)].sort((a, b) => a - b);
  const count = Math.min(SHADES, sorted.length);
  const limits: number[] = [];
  for (let i = 1; i < count; i++) {
    const at = Math.round((i * sorted.length) / count);
    // A short number between the two, so that the legend is easy to read.
    const [before, limit] = [sorted[at - 1], sorted[at]];
    let short = limit;
    for (let digits = 1; digits < 15; digits++) {
      const tried = Number(limit.toPrecision(digits));
      if (tried > before && tried <= limit) {
        short = tried;
        break;
      }
    }
    limits.push(short);
  }
  return limits;
}

/** 0 is the lightest shade. With few groups, they are spread over all the shades. */
export function shadeOf(value: number, limits: number[]): number {
  const group = limits.filter((limit) => value >= limit).length;
  return limits.length ? Math.round((group / limits.length) * (SHADES - 1)) : SHADES - 2;
}

/** What each shade means, from the lightest one. */
export function shadeNames(values: number[], limits: number[]): { shade: number; text: string }[] {
  if (!values.length) return [];
  const [low, high] = [Math.min(...values), Math.max(...values)];
  return [low, ...limits].map((from, i) => ({
    shade: shadeOf(from, limits),
    text:
      i < limits.length
        ? `${formatTick(from)} to under ${formatTick(limits[i])}`
        : from === high
          ? formatTick(from)
          : `${formatTick(from)} to ${formatTick(high)}`,
  }));
}

export const formatValue = (value: number) =>
  value.toLocaleString(undefined, { maximumFractionDigits: Math.abs(value) >= 100 || value === 0 ? 2 : 4 });

export function formatTick(value: number): string {
  if (Math.abs(value) >= 10_000)
    return value.toLocaleString(undefined, { notation: "compact", maximumFractionDigits: 2 });
  return value.toLocaleString(undefined, { maximumSignificantDigits: 6 });
}

// Nobody writes a year or an id as 1,950. The same rule is in statement.py.
const PLAIN = /(^|[^a-z])(year|yr|jahr|année|annee|año|anno|id|code|zip)$|[a-z](Year|Id|ID)$/;
const isPlain = (column: Column) => {
  const name = column.name.replace(/[ )"]+$/, "");
  return column.plain || PLAIN.test(name) || PLAIN.test(name.toLowerCase());
};

/** A value from the server as a person would write it. */
export function formatCell(value: string | null, column?: Column): string {
  if (value === null) return "–";
  if (column?.type === "whole number" && /^-?\d+$/.test(value))
    return isPlain(column) ? value : BigInt(value).toLocaleString();
  if (isNumber(column) && Number.isFinite(Number(value))) return formatValue(Number(value));
  if (isDay(column)) return new Date(`${value}T00:00`).toLocaleDateString(undefined, { dateStyle: "medium" });
  return value;
}
