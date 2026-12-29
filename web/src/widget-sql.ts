import type { ChartSettings, ChartType } from "./chart-data";
import { inSql } from "./connected";

/** What someone chose for a widget without writing SQL. The server has the same shape in dashboard_content.py. */
export type Choice = {
  /** Schema and name, with the connection before them when it is connected. */
  table: string[];
  group: string;
  /** How far apart the times in "group" are. Empty for each time as it is. */
  step: "" | "day" | "week" | "month" | "quarter" | "year";
  values: Value[];
  split: string;
  lat: string;
  lon: string;
  /** Of a table without groups. Empty for all of them. */
  columns: string[];
  /** Only this many groups, those with the highest value. 0 for all. */
  most: number;
  filters: { name: string; type: FilterType; column: string }[];
};
export type Value = { how: How; column: string };
export type How = "sum" | "avg" | "count" | "different" | "min" | "max";
export type FilterType = "choice" | "text" | "dates";
export type WidgetType = ChartType | "table" | "counter";
export type Field = { name: string; kind: "number" | "time" | "other" };

export const newChoice = (table: string[]): Choice => ({
  table,
  group: "",
  step: "",
  values: [{ how: "count", column: "" }],
  split: "",
  lat: "",
  lon: "",
  columns: [],
  most: 0,
  filters: [],
});

export const HOW: Record<How, string> = {
  sum: "Sum of",
  avg: "Average of",
  count: "Number of rows",
  different: "Number of different",
  min: "Lowest",
  max: "Highest",
};
const FUNCTIONS: Record<How, (column: string) => string> = {
  sum: (column) => `sum(${column})`,
  avg: (column) => `avg(${column})`,
  count: () => "count(*)",
  different: (column) => `count(DISTINCT ${column})`,
  min: (column) => `min(${column})`,
  max: (column) => `max(${column})`,
};

/** The name that a value has in the result, and so in the chart. */
export const nameOf = ({ how, column }: Value) => (how === "count" ? HOW.count : `${HOW[how]} ${column}`).slice(0, 200);

const MANY_VALUES = ["bar", "stacked", "hbar", "line", "area", "combo", "table"];
const NO_SPLIT = ["pie", "donut", "histogram", "map", "combo", "table", "counter"];

/** Whether each row of the table is a point or a row, so that nothing is counted together. */
export const takesRows = (type: WidgetType, choice: Choice) =>
  type === "scatter" || type === "histogram" || (type === "table" && !choice.group) || (type === "map" && !!choice.lat);
export const canSplit = (type: WidgetType) => !NO_SPLIT.includes(type);
/** A color for each and several values don't go together. */
export const mostValues = (type: WidgetType, choice: Choice) =>
  MANY_VALUES.includes(type) && !(canSplit(type) && choice.split) ? 8 : 1;

/** The values that this kind of widget uses, without the same one twice. */
export function valuesIn(type: WidgetType, choice: Choice) {
  const found = new Map(choice.values.filter((v) => v.how === "count" || v.column).map((v) => [nameOf(v), v]));
  return [...found.values()].slice(0, mostValues(type, choice));
}

/** What is still missing, as a sentence. */
export function missing(type: WidgetType, choice?: Choice): string | undefined {
  if (!choice) return "Choose a table or view.";
  if (type === "scatter" && !(choice.lat && choice.lon)) return "Choose two columns with numbers.";
  if (type === "histogram" && !choice.lat) return "Choose a column with numbers.";
  if (type === "map" && !!choice.lat !== !!choice.lon) return "Choose the latitude and the longitude.";
  if (takesRows(type, choice)) return;
  if (type !== "counter" && !choice.group) return "Choose what the values are for, such as a month or a city.";
  if ((type === "heatmap" || type === "pivot") && !choice.split) return "Choose what stands on the other side.";
  if (!valuesIn(type, choice).length) return "Choose a value.";
  if (type === "combo" && valuesIn(type, choice).length < 2) return "This chart needs two values: the last one becomes the line.";
}

function condition({ name, type, column }: Choice["filters"][number]) {
  const it = inSql(column);
  if (type === "dates") return `${it}::DATE BETWEEN $${name}_from AND $${name}_to`;
  if (type === "choice") return `($${name} IS NULL OR ${it}::VARCHAR = $${name})`;
  return `($${name} IS NULL OR ${it}::VARCHAR ILIKE '%' || $${name} || '%')`;
}

const quoted = (name: string) => `"${name.replaceAll('"', '""')}"`;

/** The query for a choice where nothing is missing. */
export function sqlOf(type: WidgetType, choice: Choice): string {
  const from = [`FROM ${choice.table.map(inSql).join(".")}`];
  const conditions = choice.filters.filter((filter) => filter.column).map(condition);
  const plain = (columns: string[]) => [...new Set(columns.filter(Boolean))].map(inSql).join(", ");
  const where = (more: string[] = []) => {
    const all = [...conditions, ...more];
    return all.length ? [`WHERE ${all.join("\n  AND ")}`] : [];
  };
  if (takesRows(type, choice)) {
    const { lat, lon, group, split, columns } = choice;
    if (type === "table") return [`SELECT ${plain(columns) || "*"}`, ...from, ...where()].join("\n");
    const used = type === "histogram" ? [lat] : type === "scatter" ? [lat, lon, split] : [group, lat, lon];
    const present = (type === "histogram" ? [lat] : [lat, lon]).map((name) => `${inSql(name)} IS NOT NULL`);
    return [`SELECT ${plain(used)}`, ...from, ...where(present)].join("\n");
  }
  const values = valuesIn(type, choice).map((v) => `${FUNCTIONS[v.how](inSql(v.column))} AS ${quoted(nameOf(v))}`);
  if (type === "counter") return [`SELECT ${values.join(", ")}`, ...from, ...where()].join("\n");
  const it = inSql(choice.group);
  const group =
    choice.step === "year"
      ? `year(${it}) AS ${it}`
      : choice.step
        ? `date_trunc('${choice.step}', ${it})::DATE AS ${it}`
        : it;
  const split = canSplit(type) && choice.split && choice.split !== choice.group ? [inSql(choice.split)] : [];
  // A map has room for all countries.
  const most = type === "map" || choice.step || split.length ? 0 : choice.most;
  const order = most ? "ORDER BY 2 DESC" : `ORDER BY ${split.length ? "1, 2" : "1"}`;
  return [
    `SELECT ${[group, ...split, ...values].join(", ")}`,
    ...from,
    ...where(),
    "GROUP BY ALL",
    order,
    ...(most ? [`LIMIT ${most}`] : []),
  ].join("\n");
}

/** Which column of the result does what. */
export function settingsOf(type: WidgetType, choice: Choice): Omit<ChartSettings, "type"> {
  const { group, lat, lon, split } = choice;
  const nothing = { x: "", y: [], split: "", lat: "", lon: "" };
  if (type === "scatter") return { ...nothing, x: lat, y: [lon], split };
  if (type === "histogram") return { ...nothing, x: lat };
  if (type === "map" && lat) return { ...nothing, x: group, lat, lon };
  const y = valuesIn(type, choice).map(nameOf);
  return { ...nothing, x: group, y, split: canSplit(type) && split !== group ? split : "" };
}

/** A title for who doesn't write one. */
export function titleOf(type: WidgetType, choice?: Choice): string {
  if (missing(type, choice) || !choice) return "";
  const table = choice.table[choice.table.length - 1];
  if (type === "scatter") return `${choice.lon} by ${choice.lat}`;
  if (type === "histogram") return choice.lat;
  if (takesRows(type, choice)) return table;
  const values = valuesIn(type, choice).map(nameOf).join(", ");
  const per = type === "counter" ? "" : ` by ${choice.step || choice.group}`;
  return `${values === HOW.count ? `${values} in ${table}` : values}${per}`.slice(0, 200);
}
