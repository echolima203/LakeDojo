import {
  ChartArea,
  ChartBarBig,
  ChartColumn,
  ChartColumnStacked,
  ChartLine,
  ChartNoAxesCombined,
  ChartPie,
  ChartScatter,
  Download,
  Earth,
  Grid3x3,
  Table2,
  TableProperties,
} from "lucide-react";
import { type ComponentType, lazy, Suspense, useRef, useState } from "react";
import { DataTable } from "./catalog";
import {
  chartData,
  chartOf,
  chartProblem,
  type ChartSettings,
  type ChartType,
  fittingCharts,
  histogram,
  isNumber,
  pickColumns,
} from "./chart-data";
import { Chart } from "./charts";
import type { Column } from "./data";
import { Donut, Heatmap, LyingBars, Pivot, Scatter } from "./more-charts";
import { download, type Result } from "./results";

const WorldMap = lazy(() => import("./world-map"));

export const CHARTS: Record<ChartType, { name: string; icon: ComponentType<{ size?: number }> }> = {
  bar: { name: "Bars", icon: ChartColumn },
  stacked: { name: "Stacked bars", icon: ChartColumnStacked },
  hbar: { name: "Horizontal bars", icon: ChartBarBig },
  line: { name: "Line", icon: ChartLine },
  area: { name: "Area", icon: ChartArea },
  combo: { name: "Bars and a line", icon: ChartNoAxesCombined },
  donut: { name: "Donut", icon: ChartPie },
  pie: { name: "Pie", icon: ChartPie },
  map: { name: "Map", icon: Earth },
  scatter: { name: "Scatter", icon: ChartScatter },
  histogram: { name: "Histogram", icon: ChartColumn },
  heatmap: { name: "Heatmap", icon: Grid3x3 },
  pivot: { name: "Pivot table", icon: TableProperties },
};

export const isChart = (type: string): type is ChartType => type in CHARTS;

type Data = Pick<Result, "columns" | "rows" | "more">;

export function ChartView({
  chart,
  result,
  title,
  onType,
}: {
  chart: ChartSettings;
  result: Data;
  title: string;
  /** Offers the charts that do fit, when this one doesn't. */
  onType?: (type: ChartType) => void;
}) {
  const slots = useRef(new Map<string, number>()).current;
  const { type } = chart;
  const { columns, rows, more } = result;
  if (!rows.length) return <p className="muted">There are no rows for this.</p>;
  const picked = pickColumns(columns, chart);
  const problem = chartProblem(type, picked);
  if (problem)
    return (
      <div className="repair">
        <p className="muted">{problem}</p>
        {onType &&
          fittingCharts(columns)
            .filter((other) => other !== type)
            .map((other) => {
              const { name, icon: Icon } = CHARTS[other];
              return (
                <button key={other} onClick={() => onType(other)}>
                  <Icon size={16} /> Show as {name.toLowerCase()}
                </button>
              );
            })}
      </div>
    );
  const x = picked.x!;
  const first = more && <p className="muted">Made from the first {rows.length.toLocaleString()} rows.</p>;

  switch (type) {
    case "scatter":
      return (
        <>
          <Scatter data={result} picked={picked} slots={slots} title={title} />
          {first}
        </>
      );
    case "heatmap":
    case "pivot":
      return (
        <>
          {type === "heatmap" ? <Heatmap data={result} picked={picked} /> : <Pivot data={result} picked={picked} />}
          {first}
        </>
      );
    case "map":
      return (
        <>
          <Suspense fallback={<p className="muted">Loading the map…</p>}>
            <WorldMap data={result} picked={picked} slots={slots} title={title} labels={!!chart.labels} />
          </Suspense>
          {first}
        </>
      );
  }
  const data =
    type === "histogram"
      ? histogram(result, columns.indexOf(x), x.type === "whole number")
      : chartData(result, picked, type, slots);
  if (!data.points.length) return <p className="muted">There are no numbers to show.</p>;
  return (
    <>
      {type === "donut" || type === "pie" ? (
        <Donut data={data} hole={type === "donut"} slots={(slots.clear(), slots)} title={title} />
      ) : type === "hbar" ? (
        <LyingBars data={data} />
      ) : (
        <Chart data={data} type={type === "histogram" ? "bar" : type} title={title} tight={type === "histogram"} />
      )}
      {data.notes.map((note) => (
        <p key={note} className="muted">
          {note}
        </p>
      ))}
    </>
  );
}

const X_LABELS: Partial<Record<ChartType, string>> = {
  line: "Along the bottom",
  area: "Along the bottom",
  scatter: "Along the bottom",
  histogram: "Number",
  pie: "Slices for each",
  donut: "Slices for each",
  heatmap: "Columns",
  pivot: "Rows",
};
const Y_LABELS: Partial<Record<ChartType, string>> = {
  hbar: "Length",
  pie: "Size",
  donut: "Size",
  scatter: "Upwards",
  heatmap: "Color",
  pivot: "Number",
};

/** Which column does what in a chart. */
export function ChartPickers({
  chart,
  columns,
  onChange,
}: {
  chart: ChartSettings;
  columns: Column[];
  onChange: (part: Partial<ChartSettings>) => void;
}) {
  const picked = pickColumns(columns, chart);
  const { type } = chart;
  const numbers = columns.filter(isNumber);
  const points = type === "map" && !!picked.lat;
  const names = (some: Column[]) => some.map((column) => column.name);
  const many =
    !picked.split && numbers.length > 1 && ["bar", "stacked", "hbar", "line", "area", "combo"].includes(type);
  const xLabel = type === "map" ? (points ? "Name" : "Country") : (X_LABELS[type] ?? "Bars for each");
  const yLabel = type === "map" ? (points ? "Size" : "Color") : (Y_LABELS[type] ?? "Height");
  const splitLabel = { heatmap: "Rows", pivot: "Columns" }[type as string] ?? "A color for each";
  const hasSplit = points || !["pie", "donut", "histogram", "map", "combo"].includes(type);
  return (
    <div className="pickers">
      {type === "map" && numbers.length > 1 && (
        <label className="field">
          <b>Show</b>
          <select
            value={points ? "points" : "countries"}
            onChange={(event) =>
              onChange(
                event.target.value === "points"
                  ? { lat: numbers[0].name, lon: numbers[1].name, x: "", y: [], split: "", ...latAndLon(columns) }
                  : {
                      lat: "",
                      lon: "",
                      x: columns.find((c) => !isNumber(c))?.name ?? columns[0].name,
                      y: [],
                      split: "",
                    },
              )
            }
          >
            <option value="countries">Countries</option>
            <option value="points">Points</option>
          </select>
        </label>
      )}
      {points && (
        <>
          <ColumnPicker
            label="Latitude"
            value={picked.lat!.name}
            names={names(numbers)}
            onChange={(lat) => onChange({ lat, lon: picked.lon!.name })}
          />
          <ColumnPicker
            label="Longitude"
            value={picked.lon!.name}
            names={names(numbers)}
            onChange={(lon) => onChange({ lon, lat: picked.lat!.name })}
          />
        </>
      )}
      <ColumnPicker
        label={xLabel}
        value={picked.x?.name ?? ""}
        names={names(type === "scatter" || type === "histogram" ? numbers : columns)}
        onChange={(x) => onChange(points ? { x, lat: picked.lat!.name, lon: picked.lon!.name } : { x })}
      />
      {type !== "histogram" && !many && (
        <ColumnPicker
          label={yLabel}
          value={picked.y[0]?.name ?? ""}
          names={names(numbers)}
          empty={points ? "All the same" : undefined}
          onChange={(name) => onChange({ y: name ? [name] : [] })}
        />
      )}
      {many && (
        <fieldset>
          <legend>{type === "combo" ? "Height (the last one is the line)" : yLabel}</legend>
          {numbers.map((column) => (
            <label key={column.name} className="choice">
              <input
                type="checkbox"
                checked={picked.y.includes(column)}
                onChange={(event) => {
                  const y = names(picked.y.filter((c) => c !== column));
                  onChange({ y: event.target.checked ? [...y, column.name].slice(0, 8) : y });
                }}
              />
              {column.name}
            </label>
          ))}
        </fieldset>
      )}
      {hasSplit && (
        <ColumnPicker
          label={splitLabel}
          value={picked.split?.name ?? ""}
          names={names(columns.filter((c) => c !== picked.x))}
          empty={type === "heatmap" ? undefined : "No split"}
          onChange={(split) => onChange(points ? { split, lat: picked.lat!.name, lon: picked.lon!.name } : { split })}
        />
      )}
      {type === "map" && picked.y.length > 0 && (
        <label className="choice">
          <input
            type="checkbox"
            checked={!!chart.labels}
            onChange={(event) => onChange({ labels: event.target.checked })}
          />
          Write the values on the map
        </label>
      )}
    </div>
  );
}

/** The names of the columns that look like a latitude and a longitude. */
function latAndLon(columns: Column[]) {
  const { lat, lon } = pickColumns(columns, chartOf("map"));
  return lat && lon ? { lat: lat.name, lon: lon.name } : {};
}

export function ColumnPicker({
  label,
  value,
  names,
  empty,
  onChange,
}: {
  label: string;
  value: string;
  names: string[];
  empty?: string;
  onChange: (name: string) => void;
}) {
  return (
    <label className="field">
      <b>{label}</b>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {empty && <option value="">{empty}</option>}
        {!empty && !value && <option value="" />}
        {names.map((name) => (
          <option key={name}>{name}</option>
        ))}
      </select>
    </label>
  );
}

/** The rows of a query as a table, which the person can turn into a chart. */
export function ResultRows({
  result,
  name,
  count,
  chart: given,
  onChart,
}: {
  result: Data;
  /** For the file with the rows. */
  name: string;
  count?: string;
  chart?: ChartSettings;
  /** Left out where the choice isn't kept. */
  onChart?: (chart?: ChartSettings) => void;
}) {
  const [own, setOwn] = useState(given);
  const chart = onChart ? given : own;
  const change = onChart ?? setOwn;
  if (!result.columns.length) return count ? <p className="muted">{count}</p> : null;
  const possible = result.rows.length > 0 && result.columns.length > 0;
  return (
    <>
      {chart && possible ? (
        <div className="result-chart">
          <details>
            <summary className="muted">Choose columns</summary>{" "}
            <ChartPickers chart={chart} columns={result.columns} onChange={(part) => change({ ...chart, ...part })} />
          </details>
          <ChartView key={`${chart.type}${chart.split}${chart.lat}`} chart={chart} result={result} title={name} onType={(type) => change(chartOf(type))} />
        </div>
      ) : (
        <DataTable columns={result.columns} rows={result.rows} />
      )}
      {(count || possible) && (
        <div className="output-foot">
          <span className="muted">{count}</span>
          {possible && (
            <>
              <button
                className="icon"
                title="Download these rows"
                aria-label="Download these rows"
                onClick={() => download(result, name)}
              >
                <Download size={16} />
              </button>
              <label className="show-as">
                {chart ? <ChartColumn size={16} /> : <Table2 size={16} />}
                <select
                  aria-label="Show as"
                  value={chart?.type ?? "table"}
                  onChange={({ target: { value } }) =>
                    change(isChart(value) ? { ...(chart ?? chartOf(value)), type: value } : undefined)
                  }
                >
                  <option value="table">Table</option>
                  {Object.entries(CHARTS).map(([type, { name }]) => (
                    <option key={type} value={type}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
        </div>
      )}
    </>
  );
}
